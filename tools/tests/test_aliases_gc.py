"""P1-1 回归：别名表 GC 只删 alias、不删任务卡。

覆盖：
  * 保留规则：有日志 / 会话目录存在 / 卡片绑定（含归档卡） / 指挥官路由 / --keep-alias；
  * 删除规则：无日志且无卡片绑定（含中文别名）；
  * 默认 dry-run 不写 targets.json，exit 2；--apply 只写 targets.json，state.json 不变；
  * sessions 根读不了时整体拒绝（exit 3），绝不把「读不到」当「全是死链」。
"""

import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import aliases_gc  # noqa: E402


def make_session(sessions, key, with_log=True):
    directory = pathlib.Path(sessions) / "ws" / ("session-" + key)
    directory.mkdir(parents=True)
    if with_log:
        (directory / "session.v4.jsonl.zstd").write_bytes(b"")
    return directory


def write_json(path, payload):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        self.targets = self.root / "targets.json"
        self.state = self.root / "state.json"

        make_session(self.sessions, "alive", with_log=True)
        make_session(self.sessions, "dironly", with_log=False)
        make_session(self.sessions, "carded", with_log=False)
        make_session(self.sessions, "commander", with_log=False)
        make_session(self.sessions, "lead", with_log=False)

        write_json(self.targets, {
            "alive": "session-alive",
            "dir-only": "session-dironly",
            "carded": "session-carded",
            "archived": "session-archived",
            "lead": "session-lead",
            "commander": "session-commander",
            "dead-ascii": "session-dead",
            "死别名": "session-dead-cn",
        })
        write_json(self.state, {
            "version": 2,
            "commanderSessionId": "session-commander",
            "tasks": [
                {"id": "T100", "workerSessionId": "session-carded", "title": "在用卡"},
                {"id": "T101", "workerSessionId": "session-archived", "title": "归档卡",
                 "archivedAt": "2026-12-01T00:00:00.000Z"},
                {"id": "T102", "workerSessionId": "session-dead-cn", "title": "中文别名卡"},
            ],
        })

    def _main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = aliases_gc.main([
                "--targets", str(self.targets),
                "--sessions", str(self.sessions),
                "--state", str(self.state),
                *args,
            ])
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_lists_deletions_and_keep_reasons(self):
        code, out, _err = self._main()
        self.assertEqual(code, 2, "dry-run 有死链 -> drift 退出码 2")
        self.assertIn("将删除（1）", out)
        self.assertIn("dead-ascii", out)
        self.assertIn("无会话日志、无卡片绑定", out)
        self.assertIn("留（", out)
        for reason in ("有会话日志", "会话目录存在", "卡片 T100 绑定", "指挥官路由"):
            self.assertIn(reason, out, "每个保留项都要说明理由：%s" % reason)
        # 中文别名只要指向的 session 有卡片绑定就保留，理由里带卡号。
        self.assertIn("死别名", out)
        self.assertIn("卡片 T102 绑定", out)

    def test_dry_run_never_writes_targets(self):
        before = self.targets.read_text(encoding="utf-8")
        self._main()
        self.assertEqual(self.targets.read_text(encoding="utf-8"), before)

    def test_archived_card_still_keeps_the_alias(self):
        _code, out, _err = self._main()
        self.assertIn("卡片 T101 绑定（已归档；只删别名，不删卡）", out)

    def test_apply_deletes_only_the_dead_alias_and_leaves_state_alone(self):
        state_before = self.state.read_text(encoding="utf-8")
        code, out, _err = self._main("--apply")
        self.assertEqual(code, 0)
        table = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertNotIn("dead-ascii", table)
        self.assertEqual(table["alive"], "session-alive")
        self.assertEqual(table["carded"], "session-carded")
        self.assertEqual(table["lead"], "session-lead")
        self.assertEqual(table["commander"], "session-commander")
        self.assertEqual(table["死别名"], "session-dead-cn")
        self.assertEqual(self.state.read_text(encoding="utf-8"), state_before,
                         "只删别名，state.json/任务卡不能被碰")
        self.assertIn("已写 targets.json", out)

    def test_keep_alias_flag_protects_an_extra_alias(self):
        code, out, _err = self._main("--keep-alias", "dead-ascii")
        self.assertEqual(code, 0)
        self.assertIn("dead-ascii", out)
        self.assertIn("指挥官路由", out)  # 保留理由只剩内置的 lead/commander 那条措辞

    def test_unreadable_sessions_root_refuses_to_prune(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = aliases_gc.main([
                "--targets", str(self.targets),
                "--sessions", str(self.root / "missing"),
                "--state", str(self.state),
            ])
        self.assertEqual(code, 3)
        self.assertIn("refusing to prune", err.getvalue())

    def test_missing_targets_is_an_error(self):
        code, _out, err = self._main("--targets", str(self.root / "nope.json"))
        self.assertEqual(code, 3)
        self.assertIn("targets.json not found", err)

    def test_json_payload_is_machine_readable(self):
        code, out, _err = self._main("--json")
        self.assertEqual(code, 2)
        payload = json.loads(out)
        self.assertTrue(payload["dryRun"])
        self.assertEqual(payload["total"], 8)
        self.assertEqual([item["alias"] for item in payload["prune"]], ["dead-ascii"])
        keep = {item["alias"]: item["reason"] for item in payload["keep"]}
        self.assertIn("卡片 T100 绑定", keep["carded"])
        self.assertIn("有会话日志", keep["alive"])


class ApplyRaceTests(unittest.TestCase):
    def test_apply_only_removes_the_planned_session_id(self):
        """锁内有人把 alias 改绑到新 session 时，GC 不能顺手删掉新会话。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            targets = root / "targets.json"
            write_json(targets, {"x": "session-old", "y": "session-old2"})
            applied = aliases_gc.apply_plan(
                str(targets), [{"alias": "x", "sessionId": "session-old"},
                               {"alias": "y", "sessionId": "session-old2"}])
            self.assertEqual(applied, ["x", "y"])
            self.assertEqual(json.loads(targets.read_text(encoding="utf-8")), {})


if __name__ == "__main__":
    unittest.main()
