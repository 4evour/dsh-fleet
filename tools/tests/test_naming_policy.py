"""P1-2 回归：spawn / register 共用一条命名策略。

策略：**别名**只作内部标识，强制 `[a-z0-9][a-z0-9_-]{0,31}`；**标题**必须中文
人类可读。`spawn` 不给 `--title` 从「静默拿别名/占位顶替」改成**用法错误**，
报错里给出按卡片/任务书现算的建议标题；`register` 同样拒绝中文/非法别名。
"""

import argparse
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

# 合成 session id：写成非 UUID 形状，源码里不出现任何真实会话 UUID 字面量
# （公共仓库的 sanitize 门禁把 session-<uuid> 视为内部会话标识）。
SESSION = "session-synthetic-naming"


class NamingTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = pathlib.Path(self.tmp.name)
        saved = {name: getattr(fleetd, name) for name in
                 ("HOME", "SPAWN_QUEUE", "SPAWN_RESULT", "SPAWN_PENDING",
                  "TARGETS_FILE", "SESSIONS")}
        self.addCleanup(lambda: [setattr(fleetd, name, value)
                                 for name, value in saved.items()])
        fleetd.HOME = str(self.home)
        fleetd.SPAWN_QUEUE = str(self.home / "spawn-queue.jsonl")
        fleetd.SPAWN_RESULT = str(self.home / "spawn-result.jsonl")
        fleetd.SPAWN_PENDING = str(self.home / "spawn-pending.jsonl")
        fleetd.TARGETS_FILE = str(self.home / "targets.json")
        fleetd.SESSIONS = str(self.home / "sessions")
        (self.home / "targets.json").write_text("{}", encoding="utf-8")

    def add_session_log(self, session_id=SESSION):
        log = (pathlib.Path(fleetd.SESSIONS) / "ws" / session_id
               / "session.v4.jsonl.zstd")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
        return log

    def spawn_args(self, **overrides):
        values = dict(
            alias="fe-563b", cwd=str(self.home), title="前端 !563 第4轮 B1 响应性",
            prompt="【任务】前端 !563 第4轮 B1 响应性\n【工作区】%s\n" % self.home,
            prompt_file=None, task=None, no_report_clause=False,
            reuse_session_id=None, request_id="spawn-p12", timeout=1.0,
            address_timeout=1.0, poll=0.01, force=False, dry_run=True, json=False,
            cwd_guard=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_spawn(self, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(self.spawn_args(**overrides))
        return code, out.getvalue(), err.getvalue()

    def run_register(self, alias, session_id=SESSION):
        args = argparse.Namespace(alias=alias, session_id=session_id, force=False)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_register(args)
        return code, out.getvalue(), err.getvalue()


class AliasPolicyTests(unittest.TestCase):
    def test_ascii_handles_are_normalized_to_lowercase(self):
        self.assertEqual(fleetd.validate_alias("  T16 "), "t16")
        self.assertEqual(fleetd.validate_alias("FE-563b"), "fe-563b")

    def test_chinese_and_non_ascii_aliases_are_rejected_with_the_policy(self):
        for alias in ("中文别名", "dns垃圾桶与滥用", "a b", "-x", "x" * 33, ""):
            with self.assertRaises(SystemExit) as caught:
                fleetd.validate_alias(alias)
            self.assertIn("别名只作内部标识", str(caught.exception))
            self.assertIn("--title", str(caught.exception))


class RegisterPolicyTests(NamingTestBase):
    def test_ascii_alias_registers_normally(self):
        self.add_session_log()
        code, out, err = self.run_register(" T16 ")
        self.assertEqual(code, 0, err)
        self.assertIn("registered t16", out)
        table = json.loads(pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(table, {"t16": SESSION})

    def test_chinese_alias_is_refused_and_targets_stay_unchanged(self):
        self.add_session_log()
        before = pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8")
        code, _out, err = self.run_register("中文别名")
        self.assertEqual(code, 1)
        self.assertIn("register:", err)
        self.assertIn("中文请写进 --title", err)
        self.assertEqual(pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"), before)

    def test_register_alias_helper_also_rejects_chinese(self):
        with self.assertRaises(SystemExit):
            fleetd.register_alias("中文别名", SESSION)


class SpawnTitlePolicyTests(NamingTestBase):
    def test_missing_title_is_a_usage_error_with_a_suggested_chinese_title(self):
        code, _out, err = self.run_spawn(title=None)
        self.assertEqual(code, 1)
        self.assertIn("缺少 --title", err)
        self.assertIn("--title \"前端 !563 第4轮 B1 响应性\"", err)
        self.assertFalse((self.home / "spawn-queue.jsonl").exists())

    def test_alias_shaped_title_is_refused(self):
        code, _out, err = self.run_spawn(title="fe-563b")
        self.assertEqual(code, 1)
        self.assertIn("别名形状", err)
        self.assertIn("别名只作内部标识", err)

    def test_ascii_only_title_is_refused(self):
        code, _out, err = self.run_spawn(title="Fix the flaky pagination test")
        self.assertEqual(code, 1)
        self.assertIn("没有中文", err)

    def test_chinese_title_passes_and_alias_stays_the_internal_id(self):
        code, out, err = self.run_spawn(json=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["request"]["title"], "前端 !563 第4轮 B1 响应性")
        self.assertEqual(payload["request"]["alias"], "fe-563b")

    def test_json_error_shape_is_machine_readable(self):
        code, out, _err = self.run_spawn(title=None, json=True)
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "usage/missing-title")
        self.assertTrue(payload["suggestedTitle"])


if __name__ == "__main__":
    unittest.main()
