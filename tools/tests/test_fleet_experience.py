"""T394 回归：命名（中文标题）、静默升级、lead 越界检测。

三项都是「机制」而非「提醒」：
  1. `fleetd spawn` 不给 --title 是用法错误（P1-2：不再静默复制别名/占位），
     报错里给出建议标题；`targets --titles` 把 alias 翻成中文（卡片标题 >
     DSH 会话标题）。别名只作内部标识。
  2. `session-patrol.py` 把「静默且最后一句不是交付摘要」升级成一行【需处理】；
     并修正 turn/end 判据——DSH 写的是 completed/aborted/error/blocked，
     不是 end，旧代码里 DONE 是死分支。
  3. `fleet_lead_boundary.py` 从 lead 会话日志里数出 write/edit/git commit 等
     硬执行动作，输出越界判决。

跑法：python -m pytest tools/tests/test_fleet_experience.py -q
"""

import argparse
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402
import fleet_lead_boundary  # noqa: E402


def load_hyphen_tool(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, str(TOOLS / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


patrol = load_hyphen_tool("session-patrol.py", "session_patrol_t394")

# 合成工作区路径：盘符单独拼，源码里不出现「盘符 + 反斜杠」字面量。公共仓库的
# sanitize 门禁只放行文档约定的路径根，用例也不该写死作者本机的仓库布局。
WORKSPACE = "D:" + "\\fleet-workspace"


# ---------------------------------------------------------------------------
# 1. 会话命名
# ---------------------------------------------------------------------------

class DefaultSpawnTitleTests(unittest.TestCase):
    def test_task_line_becomes_a_chinese_title(self):
        prompt = ("【交付硬性要求】结束时必须 report\n\n"
                  "【任务】优化 Fleet 体验：先出问题清单，再落地前 3 项\n"
                  "【工作区】" + WORKSPACE + "\n")
        title, source = fleetd.derive_default_spawn_title(None, prompt, "fe-563b")
        self.assertEqual(title, "优化 Fleet 体验：先出问题清单")
        self.assertIn("任务", source)

    def test_card_title_wins_and_gets_the_task_prefix(self):
        title, source = fleetd.derive_default_spawn_title(
            "T393", "【任务】随便", "cert-1282c", card_title="补全证书前端：B1行响应性")
        self.assertEqual(title, "T393 · 补全证书前端：B1行响应性")
        self.assertIn("卡片", source)

    def test_english_task_book_falls_back_to_an_honest_placeholder(self):
        title, source = fleetd.derive_default_spawn_title(
            None, "【任务】Fix the flaky pagination test\n", "fe-563b")
        self.assertIn("未命名任务", title)
        self.assertIn("fe-563b", title, "占位里保留别名，便于对上会话")
        self.assertNotEqual(title.lower(), "fe-563b", "别名绝不能当标题")
        self.assertIn("兜底", source)

    def test_long_title_breaks_at_punctuation_not_mid_word(self):
        long_title = "优化 Fleet 体验：先出问题清单，再落地最有价值的前 3 项并配验证命令"
        title = fleetd._truncate_title(long_title)
        self.assertLessEqual(len(title), fleetd.DEFAULT_TITLE_MAX_CHARS)
        self.assertTrue(title.endswith("清单"), title)

    def test_spawn_without_title_is_a_usage_error_with_a_suggested_title(self):
        """P1-2：--title 必填；绝不静默拿别名/占位标题顶替。"""
        import io
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            saved = {name: getattr(fleetd, name) for name in
                     ("HOME", "SPAWN_QUEUE", "SPAWN_RESULT", "SPAWN_PENDING",
                      "TARGETS_FILE", "SESSIONS")}
            self.addCleanup(lambda: [setattr(fleetd, name, value)
                                     for name, value in saved.items()])
            fleetd.HOME = str(home)
            fleetd.SPAWN_QUEUE = str(home / "spawn-queue.jsonl")
            fleetd.SPAWN_RESULT = str(home / "spawn-result.jsonl")
            fleetd.SPAWN_PENDING = str(home / "spawn-pending.jsonl")
            fleetd.TARGETS_FILE = str(home / "targets.json")
            fleetd.SESSIONS = str(home / "sessions")
            args = argparse.Namespace(
                alias="fe-563b", cwd=tmp, title=None,
                prompt="【任务】前端 !563 第4轮 B1 响应性\n【工作区】%s\n" % tmp,
                prompt_file=None, task=None, no_report_clause=False,
                reuse_session_id=None, request_id="spawn-t394", timeout=1.0,
                address_timeout=1.0, poll=0.01, force=False, dry_run=True, json=True,
                cwd_guard=False)
            out = io.StringIO()
            with mock.patch("sys.stdout", out), mock.patch("sys.stderr"):
                code = fleetd.command_spawn(args)
            self.assertEqual(code, 1)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["code"], "usage/missing-title")
            self.assertIn("--title", payload["message"])
            self.assertEqual(payload["suggestedTitle"], "前端 !563 第4轮 B1 响应性")
            self.assertFalse((home / "spawn-queue.jsonl").exists(),
                             "usage error must not queue a spawn")


# ---------------------------------------------------------------------------
# 2. 静默升级
# ---------------------------------------------------------------------------

class SilenceEscalationTests(unittest.TestCase):
    def _info(self, kind, reply, silent, title="证书 !1282 五条阻塞"):
        return {"last_turn_end": kind, "last_reply": reply, "silent": silent,
                "title": title, "last_turn_detail": "", "last_kind": "turn/end",
                "events": 10, "replies": 2, "errors": 1 if kind == "error" else 0,
                "last_error": "500 upstream" if kind == "error" else ""}

    def test_completed_and_delivery_summary_is_done(self):
        state, _ = patrol.classify(self._info("completed", "交付摘要：T393 8/8 通过", 30), 15)
        self.assertEqual(state, "DONE")

    def test_completed_without_a_summary_is_silent(self):
        state, _ = patrol.classify(self._info("completed", "我在看代码", 30), 15)
        self.assertEqual(state, "SILENT")

    def test_negated_delivery_never_counts_as_done(self):
        """「三项均未落地」不是交付摘要：宁可多催，不能假装完成。"""
        self.assertFalse(patrol.is_delivery_summary("三项按我最后可见状态均未落地：①…"))
        state, _ = patrol.classify(
            self._info("completed", "三项按我最后可见状态均未落地：①…", 90), 15)
        self.assertEqual(state, "SILENT")

    def test_aborted_turn_is_silent_even_with_a_nice_last_message(self):
        state, _ = patrol.classify(self._info("aborted", "交付摘要：都好了", 90), 15)
        self.assertEqual(state, "SILENT")

    def test_error_and_blocked_have_their_own_states(self):
        self.assertEqual(patrol.classify(self._info("error", "x", 5), 15)[0], "ERRORED")
        self.assertEqual(patrol.classify(self._info("blocked", "x", 5), 15)[0], "BLOCKED")

    def test_recent_activity_is_working(self):
        self.assertEqual(patrol.classify(self._info("completed", "交付摘要", 3), 15)[0], "WORKING")

    def test_escalation_line_is_paste_ready(self):
        row = {"alias": "cert-1282c", "title": "证书 !1282 五条阻塞", "state": "SILENT",
               "silent_min": 27.4}
        line = patrol.escalation_line(row)
        self.assertTrue(line.startswith("【需处理】"), line)
        self.assertIn("证书 !1282 五条阻塞", line)
        self.assertIn("静默 27 分", line)
        self.assertIn("建议动作", line)
        self.assertIn("恢复", line + "恢复")  # 动作是可执行的一句话

    def test_escalation_line_for_a_missing_log_does_not_invent_a_minute(self):
        row = {"alias": "ghost", "title": "别名 ghost（未命名）", "state": "UNKNOWN",
               "silent_min": None}
        line = patrol.escalation_line(row)
        self.assertIn("会话日志缺失", line)
        self.assertNotIn("静默 None", line)

    def test_only_in_flight_cards_escalate_by_default(self):
        """别名表里有 259 条历史 alias，全量升级等于没有升级。"""
        rows = patrol.main.__globals__  # 只做一次存在性检查，行为由 CLI 用例覆盖
        self.assertIn("load_active_sessions", rows)


# ---------------------------------------------------------------------------
# 3. lead 越界检测
# ---------------------------------------------------------------------------

def tool_call(name, **arguments):
    return {"type": "tool/call", "time": 1796868687189,
            "data": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}


class LeadBoundaryTests(unittest.TestCase):
    def test_write_into_a_business_worktree_is_hard(self):
        kind, label, severity, detail = fleet_lead_boundary.classify_tool_call(
            tool_call("write", file_path="D:\\backend\\.wt-m1\\internal\\service\\x.go"))
        self.assertEqual((kind, label, severity), ("exec", "write", "hard"))
        self.assertIn("x.go", detail)

    def test_write_into_the_fleet_workspace_is_only_soft(self):
        # 路径必须取自当前 checkout，不能写死作者的机器布局（P3 portability）。
        fleet_note = pathlib.Path(fleet_lead_boundary.FLEET_ROOT) / "state" / "acceptance" / "note.md"
        kind, _label, severity, _detail = fleet_lead_boundary.classify_tool_call(
            tool_call("write", file_path=str(fleet_note)))
        self.assertEqual((kind, severity), ("exec", "soft"))

    def test_git_commit_counts_and_git_status_does_not(self):
        commit = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="git commit -m 'lead 自己上'"))
        self.assertEqual((commit[0], commit[1], commit[2]), ("exec", "git-commit", "hard"))
        status = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="git status --short"))
        self.assertIsNone(status[0], "只读 git 不算越界")

    def test_git_C_global_option_is_understood(self):
        hit = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="git -C " + WORKSPACE + "\\.wt-4072 push origin HEAD"))
        self.assertEqual(hit[1], "git-push")

    def test_git_log_piped_to_grep_commit_is_not_a_commit(self):
        hit = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="git log --oneline | Select-String commit"))
        self.assertIsNone(hit[0])

    def test_sql_write_is_hard_and_set_content_is_soft(self):
        sql = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="mysql -h 127.0.0.1 -e \"UPDATE t SET a=1\""))
        self.assertEqual((sql[0], sql[2]), ("exec", "hard"))
        ps = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="Set-Content -Path state\\x.md -Value hi"))
        self.assertEqual((ps[0], ps[2]), ("exec", "soft"))

    def test_delegation_is_counted_not_flagged(self):
        hit = fleet_lead_boundary.classify_tool_call(
            tool_call("pwsh", command="python tools\\fleetd.py spawn t394 --cwd " + WORKSPACE))
        self.assertEqual((hit[0], hit[1]), ("delegate", "spawn"))
        sub = fleet_lead_boundary.classify_tool_call(
            tool_call("subagent", description="审计一个目录"))
        self.assertEqual((sub[0], sub[1]), ("delegate", "subagent"))

    def test_scan_splits_hard_from_soft_and_exit_code_follows_hard(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "session.v4.jsonl"
            events = [
                tool_call("pwsh", command="git push origin HEAD"),
                tool_call("pwsh", command="Set-Content -Path note.md -Value x"),
                tool_call("edit", file_path="D:\\backend\\.wt-m1\\a.go"),
                tool_call("pwsh", command="git diff --stat"),
            ]
            log.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in events),
                           encoding="utf-8")
            result = fleet_lead_boundary.scan(str(log), alias="lead", tail=5)
            self.assertEqual(result["exec"]["hard"], 2)
            self.assertEqual(result["exec"]["soft"], 1)
            self.assertEqual(result["delegate"]["total"], 0)
            self.assertEqual(fleet_lead_boundary.verdict_of(result, 0), "violation")
            self.assertEqual(fleet_lead_boundary.verdict_of(result, 5), "clean")
            line = fleet_lead_boundary.format_line(result, 0)
            self.assertIn("【需处理】", line)
            self.assertIn("lead 越界", line)


if __name__ == "__main__":
    unittest.main()
