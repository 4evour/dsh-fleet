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
    task is invalid input (exit code 1), not a state failure;
  * T228 gate: archive refuses a card without `userConfirmedAt` (exit 1, no
    write), succeeds after `confirm`/`--user-confirmed`, and `--force` without
    `--reason` is refused while a forced archive is audited;
  * `--restore` is never gated (it is the recovery path).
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
import fleet_task_archive  # noqa: E402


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
            "workspace": "/work/w",
            "workerSessionId": "session-w1",
            "reporterSessionId": "session-commander",
            "status": "passed",
            "round": 2,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 2, "failed": 0},
            # Confirmed by default so the pre-T228 visibility tests keep testing
            # archive/restore itself; the gate tests below remove this stamp.
            "userConfirmedAt": "2026-01-01T00:00:00.000Z",
        }
        task.update(overrides)
        return task

    def unconfirmed_card(self, **overrides):
        task = self.card(**overrides)
        task.pop("userConfirmedAt", None)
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


class ArchiveConfirmationGateTests(ArchiveTestBase):
    """T228: no userConfirmedAt -> no archive; --force is an audited exception."""

    @staticmethod
    def archive_args(**overrides):
        values = dict(task="T01", restore=False, json=False,
                      user_confirmed=False, force=False, reason=None)
        values.update(overrides)
        return argparse.Namespace(**values)

    @staticmethod
    def confirm_args(**overrides):
        values = dict(task="T01", note=None, json=False)
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_archive_without_confirmation_is_refused_without_writing(self):
        self.seed_state([self.unconfirmed_card()])
        before = self.state_bytes()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = fleetd.command_archive(self.archive_args())
        self.assertEqual(code, 1)
        message = err.getvalue()
        self.assertIn("no userConfirmedAt", message)
        self.assertIn("fleetd confirm --task T01", message)
        self.assertIn("--force --reason", message)
        self.assertEqual(self.state_bytes(), before, "a refused archive must not touch state")
        self.assertNotIn("archivedAt", self.task_of())
        self.assertNotIn("userConfirmedAt", self.task_of())

    def test_confirm_then_archive_succeeds(self):
        self.seed_state([self.unconfirmed_card()])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_confirm(self.confirm_args(note="用户确认可以归档"))
        self.assertEqual(code, 0)
        self.assertIn("confirmed T01", out.getvalue())
        task = self.task_of()
        self.assertIsInstance(task["userConfirmedAt"], str)
        self.assertEqual(task["userConfirmedSource"], "fleetd confirm")
        self.assertEqual(task["userConfirmedNote"], "用户确认可以归档")

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(self.archive_args())
        self.assertEqual(code, 0)
        task = self.task_of()
        self.assertIn("archivedAt", task)
        self.assertEqual(task["userConfirmedAt"], self.read_state()["tasks"][0]["userConfirmedAt"])

        # Repeating confirm is idempotent and keeps the first timestamp.
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_confirm(self.confirm_args()), 0)
        self.assertEqual(self.task_of()["userConfirmedAt"], task["userConfirmedAt"])

    def test_archive_user_confirmed_stamps_and_folds_in_one_write(self):
        self.seed_state([self.unconfirmed_card()])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(self.archive_args(user_confirmed=True))
        self.assertEqual(code, 0)
        task = self.task_of()
        self.assertIn("archivedAt", task)
        self.assertIsInstance(task["userConfirmedAt"], str)
        self.assertEqual(task["userConfirmedSource"], "archive --user-confirmed")

    def test_force_without_reason_is_refused(self):
        self.seed_state([self.unconfirmed_card()])
        before = self.state_bytes()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = fleetd.command_archive(self.archive_args(force=True))
        self.assertEqual(code, 1)
        self.assertIn("--reason", err.getvalue())
        self.assertEqual(self.state_bytes(), before)
        self.assertFalse(os.path.exists(fleetd.archive_overrides_path()))

    def test_force_with_reason_archives_and_writes_the_audit_line(self):
        self.seed_state([self.unconfirmed_card(title="例外归档")])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(
                self.archive_args(force=True, reason="用户口头同意但来不及确认"))
        self.assertEqual(code, 0)
        task = self.task_of()
        self.assertIn("archivedAt", task)
        self.assertNotIn("userConfirmedAt", task, "--force is not a user confirmation")
        self.assertEqual(task["archiveForceReason"], "用户口头同意但来不及确认")
        audit = fleetd.archive_overrides_path()
        self.assertTrue(os.path.exists(audit))
        with open(audit, "r", encoding="utf-8") as handle:
            records = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["taskId"], "T01")
        self.assertEqual(records[0]["reason"], "用户口头同意但来不及确认")
        self.assertEqual(records[0]["title"], "例外归档")
        self.assertEqual(records[0]["via"], "fleetd archive --force")

    def test_restore_is_not_gated(self):
        self.seed_state([self.unconfirmed_card(archivedAt="2026-01-02T00:00:00.000Z")])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(self.archive_args(restore=True))
        self.assertEqual(code, 0)
        self.assertNotIn("archivedAt", self.task_of())

    def test_json_payload_reports_confirmation_and_force(self):
        self.seed_state([self.unconfirmed_card()])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_archive(self.archive_args(user_confirmed=True, json=True))
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["forced"])
        self.assertIsInstance(payload["userConfirmedAt"], str)
        self.assertIsNone(payload["overrideLog"])

    def test_confirm_unknown_task_is_invalid_input(self):
        self.seed_state([self.card()])
        before = self.state_bytes()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_confirm(self.confirm_args(task="T99"))
        self.assertEqual(code, 1)
        self.assertEqual(self.state_bytes(), before)


class TaskArchiveRestoreTest(unittest.TestCase):
    """`fleet_task_archive.py --restore` must survive the next gc pass."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._saved = {name: getattr(fleetd, name)
                       for name in ("HOME", "SESSIONS", "TARGETS_FILE", "SPAWN_PENDING")}
        fleetd.HOME = str(self.root / "fleetcord")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SPAWN_PENDING = str(self.root / "spawn-pending.jsonl")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)
        self.addCleanup(self._restore)
        import fleet_task_archive
        self.mod = fleet_task_archive
        self._saved_archive_dir = fleet_task_archive.ARCHIVE_DIR
        fleet_task_archive.ARCHIVE_DIR = str(self.root / "state")
        os.makedirs(fleet_task_archive.ARCHIVE_DIR, exist_ok=True)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)
        self.mod.ARCHIVE_DIR = self._saved_archive_dir

    def test_restore_bumps_updated_at_and_gc_does_not_rearchive(self):
        old = "2020-01-01T00:00:00.000Z"
        state = {
            "version": 2, "commanderSessionId": "session-commander", "briefings": {},
            "tasks": [], "hiddenSessions": [], "updatedAt": old,
        }
        (pathlib.Path(fleetd.HOME) / "state.json").write_text(json.dumps(state), encoding="utf-8")
        archive = self.root / "state" / "task-archive-test.json"
        archive.write_text(json.dumps({"version": 1, "tasks": [{
            "id": "T01", "status": "passed", "updatedAt": old,
            "archivedAt": "2020-01-02T00:00:00.000Z", "archiveReason": "gc",
        }]}), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.mod.do_restore(argparse.Namespace(restore=str(archive)))
        self.assertEqual(code, 0)
        restored = json.loads((pathlib.Path(fleetd.HOME) / "state.json").read_text(encoding="utf-8"))["tasks"][0]
        self.assertNotEqual(restored["updatedAt"], old)
        self.assertNotIn("archivedAt", restored)
        self.assertNotIn("archiveReason", restored)
        plan, _hours = fleetd.lifecycle().compute_archive_plan(fleetd, {"tasks": [restored]})
        self.assertEqual(plan, [], "restored card must not be re-archived by gc")


if __name__ == "__main__":
    unittest.main()


class TaskArchiveFileRestoreTest(ArchiveTestBase):
    def test_restore_clears_old_confirmation_and_force_fields(self):
        self.seed_state([])
        archive = self.root / "archive.json"
        archive.write_text(json.dumps({"tasks": [{
            "id": "T01", "title": "old", "status": "passed",
            "archivedAt": "2026-01-01T00:00:00.000Z",
            "userConfirmedAt": "2026-01-01T00:00:00.000Z",
            "userConfirmedSource": "fleetd confirm",
            "userConfirmedNote": "old OK",
            "archiveForceReason": "old force",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }]}), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = fleet_task_archive.do_restore(argparse.Namespace(restore=str(archive)))
        self.assertEqual(code, 0)
        task = self.read_state()["tasks"][0]
        for field in ("archivedAt", "userConfirmedAt", "userConfirmedSource",
                      "userConfirmedNote", "archiveForceReason"):
            self.assertNotIn(field, task, field)
