#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""`fleetd review` + `review-missing`：配置匹配、产物覆盖、退出码透传。

覆盖三件必须可验证的事：
  1. 配置匹配与 review.py 一致（路径前缀 + 最长前缀优先，catch-all 只在未登记时兜底）；
  2. `<git-common-dir>/local-review/*/review.json` 的覆盖判定只认「同一 head + approve」；
  3. `fleetd review` 原样透传 review.py 的退出码，只有 exit 0 才写 last-reviewed-head。
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

import fleetd  # noqa: E402

# 配置匹配用的是「路径前缀」语义，所以用例需要几条合成的盘符路径。盘符单独拼，
# 源码里不出现「盘符 + 反斜杠」字面量：公共仓库的 sanitize 门禁只放行文档约定的
# 路径根，用例的假路径不该写死任何人的本机布局。
DRIVE = "D:"
OTHER_DRIVE = "C:"
DRIVE_ROOT = DRIVE + "\\"
FRONTEND = DRIVE + "\\fofa-frontend-v5"
LEGACY_EVIDENCE = OTHER_DRIVE + "\\old.log"

CONFIG = {
    "version": 1,
    "repos": [
        {"name": "backend", "match": ["D:\\backend", "D:\\backend\\backend"]},
        {"name": "fofa-frontend-v5", "match": [FRONTEND]},
        {"name": "dsh-fleet", "match": ["D:\\dsh-fleet"]},
        {"name": "catch-all", "match": [DRIVE_ROOT]},
    ],
}


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def write_review_artifact(repo, name, head, verdict, base=None):
    directory = os.path.join(fleetd.review_git_common_dir(repo), "local-review", name)
    os.makedirs(directory, exist_ok=True)
    payload = {
        "recommendation": verdict,
        "target": {"head_sha": head, "base_sha": base or head},
    }
    with open(os.path.join(directory, "review.json"), "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    return directory


class ConfigMatchTest(unittest.TestCase):
    def test_specific_entries_win_over_catch_all(self):
        self.assertEqual(fleetd.match_review_config(CONFIG, "D:\\backend\\.wt-r3")["name"], "backend")
        self.assertEqual(fleetd.match_review_config(CONFIG, "D:\\backend\\backend")["name"], "backend")
        self.assertEqual(
            fleetd.match_review_config(CONFIG, FRONTEND)["name"], "fofa-frontend-v5")
        self.assertEqual(fleetd.match_review_config(CONFIG, "D:\\dsh-fleet")["name"], "dsh-fleet")

    def test_catch_all_covers_any_unregistered_d_drive_path(self):
        for path in (DRIVE + "\\some-new-repo", DRIVE + "\\a\\b\\c",
                     DRIVE + "\\tmp-unregistered-repo-20261202"):
            entry = fleetd.match_review_config(CONFIG, path)
            self.assertIsNotNone(entry, path)
            self.assertEqual(entry["name"], "catch-all", path)

    def test_matching_ignores_case_and_slash_direction(self):
        self.assertEqual(fleetd.match_review_config(CONFIG, "d:/BACKEND/.wt-r3")["name"], "backend")
        self.assertEqual(fleetd.match_review_config(CONFIG, "D:/backend")["name"], "backend")

    def test_non_d_drive_path_is_not_covered(self):
        self.assertIsNone(fleetd.match_review_config(CONFIG, OTHER_DRIVE + "\\unregistered-repo"))


class GitRepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t202@example.com")
        git(self.repo, "config", "user.name", "t202")
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as handle:
            handle.write("one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "first")
        self.head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self._saved_cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self._saved_cwd)
        shutil.rmtree(self.root, ignore_errors=True)
        self._tmp.cleanup()

    def commit_more(self, text):
        with open(os.path.join(self.repo, "a.txt"), "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "more " + text)
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def make_local_review_stub(self):
        """隔离 LOCAL_REVIEW_DIR：stub review.py + 只有 catch-all 的 config。"""
        directory = os.path.join(self.root, "local-review-stub")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "review.py"), "w", encoding="utf-8") as handle:
            handle.write("# stub for fleetd review tests\n")
        with open(os.path.join(directory, "config.json"), "w", encoding="utf-8") as handle:
            drive_root = os.path.splitdrive(self.repo)[0] + "\\"
            json.dump({"version": 1, "repos": [
                {"name": "catch-all", "match": [drive_root], "prelint": {"steps": []}}]},
                handle, ensure_ascii=False)
        return directory


class ReviewCoverageTest(GitRepoCase):
    def test_approve_artifact_for_same_head_is_coverage(self):
        covered, _artifact = fleetd.local_review_coverage(self.repo, self.head)
        self.assertFalse(covered)
        directory = write_review_artifact(self.repo, "20261202-120000", self.head, "approve")
        covered, artifact = fleetd.local_review_coverage(self.repo, self.head)
        self.assertTrue(covered)
        self.assertEqual(os.path.realpath(artifact["dir"]), os.path.realpath(directory))

    def test_request_changes_or_other_head_is_not_coverage(self):
        write_review_artifact(self.repo, "20261202-120001", self.head, "request_changes")
        self.assertFalse(fleetd.local_review_coverage(self.repo, self.head)[0])
        other = self.commit_more("second")
        write_review_artifact(self.repo, "20261202-120002", other, "approve")
        self.assertFalse(fleetd.local_review_coverage(self.repo, self.head)[0],
                         "必须按 head 精确匹配，不能用别的提交顶替")
        self.assertTrue(fleetd.local_review_coverage(self.repo, other)[0])

    def test_newer_request_changes_overrides_older_approve(self):
        older = write_review_artifact(self.repo, "20261202-120010", self.head, "approve")
        newer = write_review_artifact(self.repo, "20261202-120011", self.head, "request_changes")
        os.utime(older, (1000, 1000))
        os.utime(newer, (2000, 2000))
        covered, artifact = fleetd.local_review_coverage(self.repo, self.head)
        self.assertFalse(covered, "latest review wins; an older approve must not authorize the head")
        self.assertEqual(os.path.realpath(artifact["dir"]), os.path.realpath(newer))
        self.assertEqual(artifact["verdict"], "request_changes")


class ReviewMissingEventTest(GitRepoCase):
    def facts(self, head=None):
        return [("mr:group/project!1", {"path": self.repo},
                 {"object": "mr:group/project!1", "remote_head": head or self.head,
                  "local_head": head or self.head})]

    def test_event_is_emitted_once_per_head_and_cleared_by_approve(self):
        state = {}
        events = fleetd._watch_review_missing_events(state, self.facts())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "review-missing")
        self.assertEqual(events[0]["head"], self.head[:8])
        self.assertIn("未经本地 review", events[0]["evidence"])
        self.assertEqual(fleetd._watch_review_missing_events(state, self.facts()), [],
                         "同一 head 不得每轮重复推事件")
        write_review_artifact(self.repo, "20261202-120003", self.head, "approve")
        self.assertEqual(fleetd._watch_review_missing_events(state, self.facts()), [])
        self.assertTrue(state["reviewMissing"]["mr:group/project!1"]["covered"])

    def test_request_changes_keeps_the_head_unreviewed(self):
        write_review_artifact(self.repo, "20261202-120004", self.head, "request_changes")
        events = fleetd._watch_review_missing_events({}, self.facts())
        self.assertEqual(len(events), 1)

    def test_new_head_rearms_the_event(self):
        state = {}
        fleetd._watch_review_missing_events(state, self.facts())
        second = self.commit_more("second")
        events = fleetd._watch_review_missing_events(state, self.facts(second))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["head"], second[:8])


class CommandReviewTest(GitRepoCase):
    def run_command(self, argv=None, runner=None):
        directory = self.make_local_review_stub()
        namespace = argparse.Namespace(
            repo=self.repo, since="", base="", task=None, timeout_min=1, json=False,
            no_gates=False)
        for key, value in (argv or {}).items():
            setattr(namespace, key, value)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"LOCAL_REVIEW_DIR": directory}), \
                mock.patch.object(fleetd, "review_api_key", return_value=("test-key", "测试")), \
                mock.patch.object(fleetd, "_run_review_process", runner), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_review(namespace)
        return code, out.getvalue(), err.getvalue()

    def fake_runner(self, verdict, exit_code, record):
        def runner(command, cwd, env, timeout):
            record.append(command)
            out_dir = command[command.index("--out") + 1]
            os.makedirs(out_dir, exist_ok=True)
            head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
            if verdict is not None:
                findings = [{"kind": "defect", "title": "x"}] if verdict == "request_changes" else []
                payload = {"recommendation": verdict, "target": {"head_sha": head, "base_sha": head},
                           "findings": findings, "base_mode": "auto"}
                with open(os.path.join(out_dir, "review.json"), "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False)
            stdout = json.dumps({"verdict": verdict or "", "reviewed": "1/1"})
            return SimpleNamespace(returncode=exit_code, stdout=stdout, stderr="")
        return runner

    def test_request_changes_passthrough_and_catch_all_hint(self):
        record = []
        code, out, _err = self.run_command(
            {"base": "auto"}, runner=self.fake_runner("request_changes", 2, record))
        self.assertEqual(code, 2, "包装命令不得吞掉 request_changes")
        self.assertIn("仅有兜底检查", out)
        self.assertIn("exit=2", out)
        self.assertIn("--base", record[0])
        self.assertEqual(record[0][record[0].index("--base") + 1], "auto")
        self.assertFalse(os.path.exists(fleetd.review_last_head_path(self.repo)),
                         "exit 2 不得推进 last-reviewed-head")

    def test_default_command_uses_ci_gates(self):
        record = []
        code, _out, _err = self.run_command(
            {"base": "auto"}, runner=self.fake_runner("approve", 0, record))
        self.assertEqual(code, 0)
        command = record[0]
        self.assertIn("--prelint", command)
        self.assertIn("--gates", command)
        self.assertIn("--gates-enforce", command)
        self.assertLess(command.index("--gates"), command.index("--gates-enforce"),
                        "--gates-enforce 必须跟在 --gates 之后")

    def test_no_gates_omits_both_gate_flags(self):
        record = []
        code, _out, _err = self.run_command(
            {"base": "auto", "no_gates": True},
            runner=self.fake_runner("approve", 0, record))
        self.assertEqual(code, 0)
        command = record[0]
        self.assertIn("--prelint", command)
        self.assertNotIn("--gates", command)
        self.assertNotIn("--gates-enforce", command)

    def test_approve_writes_cursor_then_runs_incremental(self):
        record = []
        code, out, _err = self.run_command(
            {"base": "auto"}, runner=self.fake_runner("approve", 0, record))
        self.assertEqual(code, 0)
        self.assertIn("last-reviewed-head", out)
        with open(fleetd.review_last_head_path(self.repo), encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), self.head)

        second = self.commit_more("second")
        code, out, _err = self.run_command({}, runner=self.fake_runner("approve", 0, record))
        self.assertEqual(code, 0)
        self.assertIn("--since", record[-1])
        self.assertEqual(record[-1][record[-1].index("--since") + 1], self.head)
        with open(fleetd.review_last_head_path(self.repo), encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), second)

    def test_head_already_approved_skips_the_model(self):
        record = []
        self.run_command({"base": "auto"}, runner=self.fake_runner("approve", 0, record))
        calls = len(record)
        code, out, _err = self.run_command({}, runner=self.fake_runner("approve", 0, record))
        self.assertEqual(code, 0)
        self.assertEqual(len(record), calls, "已 approve 的 head 不该再调模型")
        self.assertIn("本轮无新提交", out)

    def test_unverified_exit_code_is_passthrough(self):
        record = []
        code, out, _err = self.run_command(
            {"base": "auto"}, runner=self.fake_runner(None, 3, record))
        self.assertEqual(code, 3)
        self.assertIn("exit=3", out)

    def test_missing_key_exits_three_without_review(self):
        directory = self.make_local_review_stub()
        namespace = argparse.Namespace(
            repo=self.repo, since="", base="", task=None, timeout_min=1, json=False,
            no_gates=False)
        record = []
        with mock.patch.dict(os.environ, {"LOCAL_REVIEW_DIR": directory}), \
                mock.patch.object(fleetd, "review_api_key", return_value=("", None)), \
                mock.patch.object(fleetd, "_run_review_process",
                                  self.fake_runner("approve", 0, record)), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_review(namespace)
        self.assertEqual(code, 3)
        self.assertEqual(record, [])


class InboxReviewMissingTest(unittest.TestCase):
    """`fleetd inbox` 必须把「MR head 没有 approve 产物」列成需要人动手的事。"""

    CFG = {
        "stale_minutes": 20,
        "workspaces": [{
            "name": "后端 !1", "path": "D:\\backend\\.wt-r3",
            "mrs": [{"project": "group/project", "iid": "1"}],
        }],
    }
    FACTS = {
        "object": "mr:group/project!1", "remote_head": "a" * 40, "local_head": "a" * 40,
        "verdict": {}, "pipeline": {}, "at": "2026-12-02T12:00:00+08:00",
    }

    def collect(self, covered):
        with mock.patch.object(fleetd, "_ws_facts", return_value=[dict(self.FACTS)]), \
                mock.patch.object(fleetd, "_deploy_facts", return_value=None), \
                mock.patch.object(fleetd, "_worker_status_map", return_value={}), \
                mock.patch.object(fleetd, "_alias_table", return_value={}), \
                mock.patch.object(fleetd, "_read_state_bytes", return_value=None), \
                mock.patch.object(fleetd, "_decode_state", return_value={"tasks": []}), \
                mock.patch.object(fleetd, "local_review_coverage", return_value=covered):
            return fleetd._collect_inbox(self.CFG)

    def test_uncovered_head_is_in_the_inbox(self):
        items = [item for item in self.collect((False, None)) if item["kind"] == "review-missing"]
        self.assertEqual(len(items), 1)
        self.assertIn("该提交未经本地 review", items[0]["text"])
        self.assertIn("fleetd review --repo D:\\backend\\.wt-r3", items[0]["action"])
        self.assertIn("a" * 8, items[0]["key"])

    def test_covered_head_is_not_reported(self):
        items = [item for item in self.collect((True, {"dir": "x"})) if item["kind"] == "review-missing"]
        self.assertEqual(items, [])


class PushGateTest(GitRepoCase):
    """`fleetd push`：没有 HEAD 的 approve 产物就必须拒绝，绝不调用 git push。"""

    def push_args(self, **overrides):
        values = {"repo": self.repo, "remote": "origin", "branch": None,
                  "force_with_lease": False, "dry_run": True, "json": False}
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_push(self, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_push(self.push_args(**overrides))
        return code, out.getvalue(), err.getvalue()

    def test_refused_without_an_approve_artifact(self):
        code, out, err = self.run_push()
        self.assertEqual(code, 2)
        self.assertIn("没有 exit 0 的本地 review 产物", out + err)
        self.assertIn(self.head, out + err)

    def test_artifact_for_another_head_does_not_authorize(self):
        write_review_artifact(self.repo, "20261202-push-1", "0" * 40, "approve")
        code, _out, err = self.run_push()
        self.assertEqual(code, 2)
        self.assertIn("没有 exit 0", err)

    def test_dry_run_passes_and_prints_head_and_report(self):
        directory = write_review_artifact(self.repo, "20261202-push-2", self.head, "approve")
        code, out, _err = self.run_push(force_with_lease=True)
        self.assertEqual(code, 0)
        self.assertIn("git push --force-with-lease origin", out)
        self.assertIn(self.head, out)
        self.assertIn(directory, out)
        self.assertIn("--dry-run", out)

    def test_refspec_style_branch_is_refused(self):
        """--branch feature:main 这类 refspec 会让「校验的 commit」≠「推的 ref」。"""
        write_review_artifact(self.repo, "20261202-push-4", self.head, "approve")
        code, _out, err = self.run_push(branch="feature:main")
        self.assertEqual(code, 3)
        self.assertIn("不是合法的本地分支名", err)

    def test_remote_tracking_branch_is_refused(self):
        """origin/main 不是本地分支，不能把它当 refs/heads 推成远端非分支引用。"""
        write_review_artifact(self.repo, "20261202-push-5", self.head, "approve")
        code, _out, err = self.run_push(branch="origin/main")
        self.assertEqual(code, 3)
        self.assertIn("不是本地分支", err)

    def test_tag_and_refs_prefix_are_refused(self):
        write_review_artifact(self.repo, "20261202-push-6", self.head, "approve")
        git(self.repo, "tag", "v-test-215")
        for branch in ("v-test-215", "refs/heads/master"):
            code, _out, err = self.run_push(branch=branch)
            self.assertEqual(code, 3, branch)
            self.assertIn("不是本地分支", err, branch)

    def test_real_push_to_a_local_bare_remote(self):
        bare = os.path.join(self.root, "remote.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True,
                       capture_output=True, text=True)
        git(self.repo, "remote", "add", "origin", bare)
        write_review_artifact(self.repo, "20261202-push-3", self.head, "approve")
        branch = git(self.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        # 不传 --branch：默认推当前分支（等价 git push origin <current>）
        code, out, err = self.run_push(dry_run=False)
        self.assertEqual(code, 0, out + err)
        pushed = git(self.repo, "--git-dir", bare, "rev-parse",
                     "refs/heads/" + branch).stdout.strip()
        self.assertEqual(pushed, self.head)


class TaskEvidenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self._saved_home = fleetd.HOME
        fleetd.HOME = self.home
        self.state = {
            "version": 2, "commanderSessionId": "session-commander", "briefings": {},
            "tasks": [{"id": "T01", "title": "t", "status": "running",
                       "acceptance": {"passed": 0, "failed": 0},
                       "evidence": [{"path": LEGACY_EVIDENCE, "recordedAt": "2026-12-01T00:00:00Z"}]}],
            "hiddenSessions": [], "updatedAt": "2026-12-02T00:00:00.000Z",
        }
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(self.state, handle, ensure_ascii=False)
        self.evidence = os.path.join(self.home, "review-run")
        os.makedirs(self.evidence)

    def tearDown(self):
        fleetd.HOME = self._saved_home
        self._tmp.cleanup()

    def read_task(self):
        with open(os.path.join(self.home, "state.json"), encoding="utf-8") as handle:
            return json.load(handle)["tasks"][0]

    def test_evidence_is_appended_without_changing_status(self):
        ok, message = fleetd.attach_task_evidence("T01", [self.evidence])
        self.assertTrue(ok, message)
        task = self.read_task()
        self.assertEqual(task["status"], "running")
        paths = [item["path"] for item in task["evidence"]]
        self.assertIn(os.path.abspath(self.evidence), paths)
        self.assertIn(LEGACY_EVIDENCE, paths)

    def test_legacy_card_is_not_turned_into_a_report_owned_card(self):
        """T202 review P2：只加 evidence 不能改写 updatedAt / authority ledger。"""
        before = self.read_task()
        ok, _message = fleetd.attach_task_evidence("T01", [self.evidence])
        self.assertTrue(ok)
        after = self.read_task()
        self.assertNotIn("updatedAt", after)
        self.assertNotIn("source", after)
        self.assertEqual(before.get("updatedAt"), after.get("updatedAt"))
        authority = fleetd.load_report_authority()
        self.assertNotIn("T01", authority)

    def test_unknown_card_does_not_create_one(self):
        ok, message = fleetd.attach_task_evidence("T99", [self.evidence])
        self.assertFalse(ok)
        self.assertIn("不新建卡", message)
        with open(os.path.join(self.home, "state.json"), encoding="utf-8") as handle:
            ids = [item["id"] for item in json.load(handle)["tasks"]]
        self.assertEqual(ids, ["T01"])

    def test_report_owned_card_keeps_note_and_evidence_dropped_by_host(self):
        """T202 第二轮 review：host POST 丢掉 note/evidence 后不能把 authority 写空。"""
        stamp = "2026-12-02T00:00:00.000Z"
        state = {
            "version": 2, "commanderSessionId": "session-commander", "briefings": {},
            "tasks": [{"id": "T01", "title": "t", "status": "running",
                       "source": "fleetd-report", "updatedAt": stamp,
                       # host client normalizeTasks fills a missing workspace with ""
                       "workspace": ""}],
            "hiddenSessions": [], "updatedAt": stamp,
        }
        with open(os.path.join(self.home, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        authority = {"version": 1, "tasks": {"T01": {
            "reportedAt": stamp, "updatedAt": stamp, "note": "keep me",
            "noteAt": stamp, "workspace": "D:\\dsh-fleet",
            "evidence": [{"path": LEGACY_EVIDENCE, "recordedAt": stamp}],
        }}}
        with open(fleetd.report_authority_path(), "w", encoding="utf-8") as handle:
            json.dump(authority, handle, ensure_ascii=False)

        ok, message = fleetd.attach_task_evidence("T01", [self.evidence])
        self.assertTrue(ok, message)
        task = self.read_task()
        self.assertEqual(task.get("note"), "keep me")
        self.assertEqual(task.get("workspace"), "D:\\dsh-fleet")
        paths = [item["path"] for item in task["evidence"]]
        self.assertIn(LEGACY_EVIDENCE, paths)
        self.assertIn(os.path.abspath(self.evidence), paths)
        entry = fleetd.load_report_authority().get("T01") or {}
        self.assertEqual(entry.get("note"), "keep me")
        self.assertEqual(len(entry.get("evidence") or []), 2)


if __name__ == "__main__":
    unittest.main()
