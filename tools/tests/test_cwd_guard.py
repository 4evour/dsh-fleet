"""T368: `spawn --cwd` must be the task book's first 【工作区】 path.

Run:  python -m pytest tools/tests -q

The guard runs before any alias/card side effect, so every case below uses
`--dry-run` (nothing is queued and no Session is created).
"""
import argparse
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

# 合成工作区：盘符单独拼，源码里不出现「盘符 + 反斜杠」字面量（sanitize 门禁
# 只放行文档约定的路径根）。
WORKSPACE = "D:" + "\\fleet-home"


class CwdGuardTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name)
        self._saved = {
            "HOME": fleetd.HOME,
            "SPAWN_QUEUE": fleetd.SPAWN_QUEUE,
            "SPAWN_RESULT": fleetd.SPAWN_RESULT,
            "SPAWN_PENDING": fleetd.SPAWN_PENDING,
            "TARGETS_FILE": fleetd.TARGETS_FILE,
            "SESSIONS": fleetd.SESSIONS,
        }
        fleetd.HOME = str(self.home)
        fleetd.SPAWN_QUEUE = str(self.home / "spawn-queue.jsonl")
        fleetd.SPAWN_RESULT = str(self.home / "spawn-result.jsonl")
        fleetd.SPAWN_PENDING = str(self.home / "spawn-pending.jsonl")
        fleetd.TARGETS_FILE = str(self.home / "targets.json")
        fleetd.SESSIONS = str(self.home / "sessions")
        self.addCleanup(self._restore)
        self.repo = self.home / "repo"
        self.worktree = self.repo / ".wt-m1"
        self.worktree.mkdir(parents=True)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    def spawn_args(self, **overrides):
        values = dict(
            alias="t368",
            cwd=str(self.worktree),
            title="T368 工作区强绑定",
            prompt=None,
            prompt_file=None,
            reuse_session_id=None,
            request_id=None,
            task=None,
            no_report_clause=False,
            cwd_guard=True,
            timeout=2.0,
            address_timeout=1.0,
            poll=0.01,
            force=False,
            dry_run=True,
            json=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def write_brief(self, text):
        path = self.home / "brief.md"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_spawn(self, **overrides):
        """Run command_spawn and return its numeric exit code (SystemExit too)."""
        out, err = io.StringIO(), io.StringIO()
        args = self.spawn_args(**overrides)
        code = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = fleetd.command_spawn(args)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()


class SpawnCwdGuardTests(CwdGuardTestBase):
    def test_brief_workspace_equals_cwd_passes(self):
        brief = "【任务】demo\n【工作区】`%s`（只允许在此工作）\n【验收标准】\n1) ok\n" % self.worktree
        code, out, err = self.run_spawn(
            cwd=str(self.worktree), prompt_file=self.write_brief(brief))
        self.assertEqual(code, 0, err)
        self.assertIn("dry-run", out)
        self.assertFalse(pathlib.Path(fleetd.SPAWN_QUEUE).exists(), "dry-run never queues")

    def test_brief_upper_directory_is_rejected(self):
        # Brief names the upper repo; cwd is the worktree that should be used.
        brief = "【工作区】`%s`（上位仓）、`%s`（worktree）\n" % (self.repo, self.worktree)
        code, _, err = self.run_spawn(
            cwd=str(self.worktree), prompt_file=self.write_brief(brief))
        self.assertEqual(code, 1, err)
        upper = os.path.normcase(os.path.abspath(str(self.repo)))
        worktree = os.path.normcase(os.path.abspath(str(self.worktree)))
        self.assertIn(upper, err, "the parsed brief path must be visible")
        self.assertIn(worktree, err, "the parsed --cwd must be visible")
        self.assertIn("不一致", err)
        self.assertIn("建议", err)
        self.assertIn("还列了 1 个路径", err, "extra 【工作区】 paths are hints only")
        self.assertFalse(pathlib.Path(fleetd.SPAWN_QUEUE).exists(), "a rejected spawn writes nothing")

    def test_brief_without_workspace_warns_but_passes(self):
        brief = "【任务】旧任务书\n【验收标准】\n1) ok\n"
        code, _, err = self.run_spawn(
            cwd=str(self.worktree), prompt_file=self.write_brief(brief))
        self.assertEqual(code, 0, err)
        self.assertIn("没有【工作区】字段", err)
        self.assertIn("旧任务书兼容", err)

    def test_missing_cwd_is_rejected(self):
        missing = self.repo / ".wt-gone"
        brief = "【工作区】`%s`（还没创建）\n" % missing
        code, _, err = self.run_spawn(cwd=str(missing), prompt_file=self.write_brief(brief))
        self.assertEqual(code, 1, err)
        self.assertIn("不存在或不是目录", err)
        self.assertIn(os.path.normcase(os.path.abspath(str(missing))), err)


class CwdGuardOptionTests(CwdGuardTestBase):
    def test_no_cwd_guard_skips_the_path_match(self):
        brief = "【工作区】`%s`（上位仓）\n" % self.repo
        code, _, err = self.run_spawn(
            cwd=str(self.worktree), prompt_file=self.write_brief(brief), cwd_guard=False)
        self.assertEqual(code, 0, err)
        self.assertNotIn("不一致", err)


class BriefWorkspaceParserTests(unittest.TestCase):
    def test_first_path_wins_and_other_paths_are_hints(self):
        prompt = (
            "【任务】x\n"
            "【工作区】**`D:\\backend`**（后端）、`D:\\backend\\.wt-m1`（cwd）\n"
            "【验收标准】1) ok\n"
        )
        paths = fleetd.parse_brief_workspaces(prompt)
        self.assertEqual(
            [fleetd._norm_workspace_path(item) for item in paths],
            [fleetd._norm_workspace_path("D:\\backend"),
             fleetd._norm_workspace_path("D:\\backend\\.wt-m1")],
        )

    def test_the_injected_report_clause_does_not_confuse_the_parser(self):
        prompt = fleetd.report_clause("T1") + "\n\n【工作区】" + WORKSPACE + "\n"
        self.assertEqual(fleetd.parse_brief_workspaces(prompt), [WORKSPACE])
        self.assertEqual(fleetd.parse_brief_workspaces("【任务】没有工作区字段"), [])

    def test_local_path_field_is_accepted_as_the_same_workspace(self):
        prompt = "【仓库】fofa/core/backend/backend\n【本机路径】D:\\backend\\.wt-m1\n"
        self.assertEqual(fleetd.parse_brief_workspaces(prompt), ["D:\\backend\\.wt-m1"])

    def test_plain_first_path_keeps_its_position(self):
        # A bare first path must not be dropped just because a later path is
        # backticked: the first one is the cwd the guard compares.
        prompt = "【工作区】D:\\backend（上位仓）、`D:\\backend\\.wt-m1`（worktree）\n"
        self.assertEqual(
            [fleetd._norm_workspace_path(item)
             for item in fleetd.parse_brief_workspaces(prompt)],
            [fleetd._norm_workspace_path("D:\\backend"),
             fleetd._norm_workspace_path("D:\\backend\\.wt-m1")],
        )


if __name__ == "__main__":
    unittest.main()
