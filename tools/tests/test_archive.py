"""Unit tests for `fleetd archive` / `--restore` (visibility without deletion).

Run:  python -m pytest tools/tests/test_archive.py -q

Contract:
  * `archive` writes `archivedAt` and leaves `updatedAt`/round alone;
  * `restore` clears it and bumps `updatedAt` (so the host's 24h sweep does not
    immediately re-archive the card) and re-anchors report-authority so a
    report-owned card keeps its "parser must not overwrite" proof;
  * both writes go through the sidecar's state.lock + atomic tmp+rename;
  * an old state.json without the field reads and archives fine;
  * repeating either command is idempotent (`changed: false`), and an unknown
    task is invalid input (exit code 1), not a state failure.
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


class ArchiveTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._saved = {
            name: getattr(fleetd, name)
            for name in ("HOME", "SESSIONS", "TARGETS_FILE", "SPAWN_PENDING")
        }
        fleetd.HOME = str(self.root / "fleetcord")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SPAWN_PENDING = str(self.root / "spawn-pending.jsonl")
        self.addCleanup(self._restore)
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    def seed_state(self, tasks, commander="session-commander"):
        state = {
            "version": 2,
            "commanderSessionId": commander,
            "briefings": {},
            "tasks": tasks,
            "hiddenSessions": [],
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }
        with open(fleetd.state_path(), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        return state

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def state_bytes(self):
        with open(fleetd.state_path(), "rb") as handle:
            return handle.read()

    def task_of(self, task_id="T01"):
        for task in self.read_state().get("tasks", []):
            if isinstance(task, dict) and task.get("id") == task_id:
                return task
        return None

    @staticmethod
    def card(**overrides):
        task = {
            "id": "T01",
            "title": "归档测试卡",
            "workspace": "D:/w",
            "workerSessionId": "session-w1",
            "reporterSessionId": "session-commander",
            "status": "passed",
            "round": 2,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 2, "failed": 0},
        }
        task.update(overrides)
        return task


class ArchiveTests(ArchiveTestBase):
    def test_archive_sets_the_flag_without_touching_updated_at(self):
        self.seed_state([self.card()])
        before = self.task_of()["updatedAt"]
        result = fleetd.archive_task("t01")
        self.assertTrue(result["changed"])
        task = self.task_of()
        self.assertIsInstance(task["archivedAt"], str)
        self.assertEqual(task["updatedAt"], before, "archive must not reset the card's age")
        self.assertEqual(task["round"], 2)
        self.assertEqual(result["archivedAt"], task["archivedAt"])
        # Repeating the command is idempotent, not an error.
        again = fleetd.archive_task("T01")
        self.assertFalse(again["changed"])
        self.assertEqual(self.task_of()["archivedAt"], task["archivedAt"])

    def test_restore_clears_the_flag_and_bumps_updated_at(self):
        self.seed_state([self.card(archivedAt="2026-01-02T00:00:00.000Z")])
        result = fleetd.archive_task("T01", restore=True)
        self.assertTrue(result["changed"])
        task = self.task_of()
        self.assertNotIn("archivedAt", task)
        self.assertNotEqual(task["updatedAt"], "2026-01-01T00:00:00.000Z",
                            "restore must buy a fresh 24h window or the sweep refolds it")
        # Restoring a card that is not archived is a no-op, not an error.
        self.assertFalse(fleetd.archive_task("T01", restore=True)["changed"])

    def test_restore_reanchors_report_authority_for_a_report_owned_card(self):
        self.seed_state([self.card(source="fleetd-report")])
        fleetd.write_report_authority({
            "T01": {
                "reportedAt": "2026-01-01T00:00:00.000Z",
                "updatedAt": "2026-01-01T00:00:00.000Z",
                "note": "旧备注",
            },
        })
        fleetd.archive_task("T01")
        archived = self.task_of()
        archived_entry = fleetd.load_report_authority()["T01"]
        self.assertEqual(archived_entry.get("archivedAt"), archived["archivedAt"],
                         "archive mirrors the flag into the authority ledger")
        fleetd.archive_task("T01", restore=True)
        task = self.task_of()
        entry = fleetd.load_report_authority()["T01"]
        self.assertEqual(entry["reportedAt"], task["updatedAt"],
                         "restore moves updatedAt, so reportedAt must move with it")
        self.assertTrue(fleetd.report_authority_covers(entry, task),
                        "the parser's skip proof must survive a restore")
        self.assertEqual(entry.get("note"), "旧备注", "authority keeps the report-owned note")
        self.assertNotIn("archivedAt", entry)

    def test_archive_mirrors_the_flag_into_authority_for_report_cards(self):
        self.seed_state([self.card(source="fleetd-report")])
        fleetd.write_report_authority({
            "T01": {"reportedAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z"},
        })
        fleetd.archive_task("T01")
        entry = fleetd.load_report_authority()["T01"]
        self.assertEqual(entry["archivedAt"], self.task_of()["archivedAt"])
        self.assertEqual(entry["reportedAt"], "2026-01-01T00:00:00.000Z",
                         "archive keeps the authority anchor unchanged")

    def test_archive_of_a_chat_card_does_not_invent_authority(self):
        self.seed_state([self.card(source=None)])
        fleetd.archive_task("T01")
        self.assertFalse(os.path.exists(fleetd.report_authority_path()),
                         "a chat card has no report proof to update")

    def test_old_state_without_the_field_is_fine(self):
        self.seed_state([self.card()])
        self.assertNotIn("archivedAt", self.task_of())
        self.assertFalse(fleetd.archive_task("T01", restore=True)["changed"])
        self.assertNotIn("archivedAt", self.task_of())
        self.assertTrue(fleetd.archive_task("T01")["changed"])
        self.assertIn("archivedAt", self.task_of())

    def test_unknown_task_is_invalid_input_and_leaves_state_alone(self):
        self.seed_state([self.card()])
        before = self.state_bytes()
        with self.assertRaises(fleetd.ReportError):
            fleetd.archive_task("T99")
        self.assertEqual(self.state_bytes(), before)

    def test_command_exit_codes_and_output(self):
        self.seed_state([self.card()])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_archive(argparse.Namespace(task="T01", restore=False, json=False))
        self.assertEqual(code, 0)
        self.assertIn("archived T01", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(argparse.Namespace(task="T99", restore=False, json=False))
        self.assertEqual(code, 1, "unknown task is operator input, not a state failure")
        json_out = io.StringIO()
        with contextlib.redirect_stdout(json_out), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(argparse.Namespace(task="T01", restore=True, json=True))
        self.assertEqual(code, 0)
        payload = json.loads(json_out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["restored"])
        self.assertIsNone(payload["archivedAt"])


if __name__ == "__main__":
    unittest.main()
