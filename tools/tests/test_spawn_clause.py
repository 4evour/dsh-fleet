"""Tests for the mandatory `fleetd report` clause injected into spawn prompts.

Run:  python -m pytest tools/tests -q

The clause is the enforcement half of "a worker that only writes a text summary
is undelivered": it must be the first line of the delivered prompt, carry a task
id when one can be derived, and be switchable off for special sessions.
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


class SpawnClauseTestBase(unittest.TestCase):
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

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    def spawn_args(self, **overrides):
        values = dict(
            alias="t16",
            cwd=str(self.home),
            title="T16 新子对话",
            prompt="开始干活",
            prompt_file=None,
            reuse_session_id=None,
            request_id=None,
            task=None,
            no_report_clause=False,
            timeout=2.0,
            address_timeout=1.0,
            poll=0.01,
            force=False,
            dry_run=True,
            json=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_spawn(self, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(self.spawn_args(**overrides))
        return code, out.getvalue(), err.getvalue()


class DeriveTaskIdTests(unittest.TestCase):
    def test_alias_wins_over_title(self):
        self.assertEqual(fleetd.derive_spawn_task_id(None, "t132", "T16 标题"), ("T132", "alias"))
        self.assertEqual(fleetd.derive_spawn_task_id(None, "t-07", ""), ("T07", "alias"))

    def test_title_is_used_when_the_alias_has_no_number(self):
        self.assertEqual(fleetd.derive_spawn_task_id(None, "verify-ui", "T88 修复登录"), ("T88", "title"))
        self.assertEqual(fleetd.derive_spawn_task_id(None, "worker", "做 T-9 的验收"), ("T9", "title"))

    def test_explicit_task_wins(self):
        self.assertEqual(fleetd.derive_spawn_task_id("t5", "t132", "T16"), ("T5", "explicit"))

    def test_undrivable_returns_none(self):
        self.assertEqual(fleetd.derive_spawn_task_id(None, "worker1", "修一个面板"), (None, "none"))

    def test_bad_explicit_task_is_rejected(self):
        with self.assertRaises(fleetd.ReportError):
            fleetd.derive_spawn_task_id("not a task", "t1", "")


class ClauseInjectionTests(SpawnClauseTestBase):
    def test_dry_run_prepends_the_clause_and_prints_the_full_prompt(self):
        code, out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        self.assertIn("----- first prompt", out)
        self.assertIn("----- end of first prompt -----", out)
        # The clause is the first line of the delivered prompt.
        block = out.split("----- first prompt", 1)[1].split("----- end of first prompt -----", 1)[0]
        prompt = block.split("\n", 1)[1]
        first_line = prompt.splitlines()[0]
        self.assertTrue(first_line.startswith(fleetd.REPORT_CLAUSE_MARK), first_line)
        self.assertIn("report --task T16", first_line)
        self.assertIn(os.path.abspath(str(TOOLS / "fleetd.py")), first_line,
                      "spawn clause must use an absolute path so a cross-workspace worker can run it")
        self.assertIn("--status <...>", first_line)
        self.assertIn("--acceptance <N/M>", first_line)
        self.assertIn("--note <...>", first_line)
        self.assertIn("未交付", first_line)
        self.assertIn("不进验收队列", first_line)
        self.assertIn("开始干活", prompt)
        self.assertIn("report clause: task=T16 (from alias)", out)
        self.assertFalse(pathlib.Path(fleetd.SPAWN_QUEUE).exists(), "dry-run never queues")

    def test_clause_is_the_first_line_of_the_queued_prompt(self):
        code, out, err = self.run_spawn(json=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["reportClause"],
                         {"injected": True, "taskId": "T16", "source": "alias"})
        prompt = payload["request"]["prompt"]
        self.assertTrue(prompt.splitlines()[0].startswith(fleetd.REPORT_CLAUSE_MARK))
        self.assertTrue(prompt.splitlines()[0].endswith("不进验收队列。"))
        self.assertIn("\n\n开始干活", prompt)

    def test_no_report_clause_keeps_the_prompt_verbatim(self):
        code, out, err = self.run_spawn(no_report_clause=True, json=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["request"]["prompt"], "开始干活")
        self.assertEqual(payload["reportClause"],
                         {"injected": False, "taskId": None, "source": "off"})

    def test_title_derived_task_id_is_used_in_the_clause(self):
        code, out, err = self.run_spawn(alias="verify-ui", title="T88 修复登录")
        self.assertEqual(code, 0, err)
        self.assertIn("--task T88", out)
        self.assertIn("(from title)", out)

    def test_undrivable_task_id_uses_a_placeholder_and_hints(self):
        code, out, err = self.run_spawn(alias="worker1", title="修一个面板")
        self.assertEqual(code, 0, err)
        self.assertIn("--task <Txx>", out)
        self.assertIn("task id not derived", err)
        self.assertIn("--task Txx", err)

    def test_existing_clause_is_not_duplicated(self):
        original = fleetd.report_clause("T42") + "\n\n正文"
        code, out, err = self.run_spawn(prompt=original, json=True)
        self.assertEqual(code, 0, err)
        prompt = json.loads(out)["request"]["prompt"]
        self.assertEqual(prompt.count(fleetd.REPORT_CLAUSE_MARK), 1)
        self.assertTrue(prompt.endswith("正文"))

    def test_clause_injection_respects_the_prompt_size_limit(self):
        # The clause grows the prompt: the size check must see the final text.
        body = "x" * (fleetd.MAX_SPAWN_PROMPT - 10)
        with self.assertRaises(SystemExit):
            self.run_spawn(prompt=body)


if __name__ == "__main__":
    unittest.main()
