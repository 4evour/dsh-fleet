"""Unit tests for `fleetd report` (explicit structured task upsert).

Run:  python -m unittest discover -s tools/tests -p "test_*.py" -v

The command replaces the fixed markdown report block as the primary write path:
it upserts ONE task card into state.json under the sidecar's lock, touching only
the fields the operator named. These tests cover the contract:

  * new task / partial update (other fields and the file's other keys survive)
  * terminal statuses (passed/failed/paused) need --force to be revived
  * acceptance "N/M" -> {passed: N, failed: M-N}
  * worker alias or session id, existence checked, empty value unbinds
  * evidence merge/dedupe/cap, missing path warns unless --strict-evidence
  * dry-run writes nothing, JSON output, exit codes 0/1/3
  * atomic write failure leaves the previous state.json intact
  * lock contention times out instead of corrupting state
"""
import argparse
import contextlib
import glob
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


class ReportTestBase(unittest.TestCase):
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

    # -- fixtures ---------------------------------------------------------
    def seed_state(self, tasks=None, commander="session-commander", extra=None):
        state = {
            "version": 2,
            "commanderSessionId": commander,
            "briefings": {"session-commander": {"version": "v1", "injectedAt": "2026-01-01T00:00:00.000Z"}},
            "tasks": list(tasks or []),
            "hiddenSessions": ["session-hidden"],
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }
        if extra:
            state.update(extra)
        with open(fleetd.state_path(), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        return state

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def state_bytes(self):
        with open(fleetd.state_path(), "rb") as handle:
            return handle.read()

    def make_session_dir(self, session_id, workspace="--test--"):
        os.makedirs(os.path.join(fleetd.SESSIONS, workspace, session_id), exist_ok=True)

    def write_targets(self, targets):
        pathlib.Path(fleetd.TARGETS_FILE).write_text(json.dumps(targets), encoding="utf-8")

    def report_args(self, **overrides):
        values = dict(
            task="T01", status="running", acceptance=None, note=None, evidence=None,
            title=None, worker=None, round_number=None, reporter=None,
            force=False, dry_run=False, strict_evidence=False, json=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def task_of(self, state, task_id):
        for task in state.get("tasks", []):
            if isinstance(task, dict) and task.get("id") == task_id:
                return task
        return None


class NewTaskTests(ReportTestBase):
    def test_new_task_is_written_with_source_reporter_and_defaults(self):
        self.seed_state()
        missing = str(self.root / "evidence" / "review.json")
        result = fleetd.apply_report(
            task_id="t07",
            status="验收中",
            title="MCP 权限配置页 #4036",
            acceptance="3/5",
            note="AICR 0 blocking，等 pipeline",
            evidence=[missing],
            round_number=2,
        )
        self.assertTrue(result["created"])
        self.assertEqual(result["taskId"], "T07")
        task = result["task"]
        self.assertEqual(task["status"], "verifying")
        self.assertEqual(task["title"], "MCP 权限配置页 #4036")
        self.assertEqual(task["acceptance"], {"passed": 3, "failed": 2})
        self.assertEqual(task["round"], 2)
        self.assertEqual(task["workerSessionId"], "")
        self.assertEqual(task["reporterSessionId"], "session-commander")
        self.assertEqual(task["source"], "fleetd-report")
        self.assertEqual(task["note"], "AICR 0 blocking，等 pipeline")
        self.assertEqual(task["noteAt"], task["reportedAt"])
        self.assertEqual(task["updatedAt"], task["reportedAt"])
        self.assertEqual([item["path"] for item in task["evidence"]], [os.path.abspath(missing)])
        self.assertTrue(any("not found" in warning for warning in result["warnings"]))

        state = self.read_state()
        self.assertEqual(state["version"], 2)
        self.assertEqual(self.task_of(state, "T07")["status"], "verifying")
        self.assertEqual(state["briefings"], self.seed_state()["briefings"])
        self.assertEqual(state["hiddenSessions"], ["session-hidden"])
        self.assertEqual(state["updatedAt"], task["updatedAt"])
        # The sidecar-owned authority ledger survives host state rewrites that
        # drop unknown task fields; parse-reports consults it too.
        self.assertTrue(os.path.exists(fleetd.report_authority_path()))
        authority = fleetd.load_report_authority()
        self.assertEqual(authority["T07"]["reportedAt"], task["updatedAt"])

    def test_new_task_defaults_title_to_id_and_zero_acceptance(self):
        self.seed_state()
        result = fleetd.apply_report(task_id="T11", status="进行中")
        task = result["task"]
        self.assertEqual(task["title"], "T11")
        self.assertEqual(task["round"], 1)
        self.assertEqual(task["acceptance"], {"passed": 0, "failed": 0})

    def test_state_file_is_created_when_missing(self):
        # No state.json at all: an explicit --reporter is enough to create it.
        result = fleetd.apply_report(task_id="T01", status="running", reporter="session-reporter")
        self.assertTrue(result["created"])
        state = self.read_state()
        self.assertEqual(state["version"], 2)
        self.assertIsNone(state["commanderSessionId"])
        self.assertEqual(state["tasks"][0]["reporterSessionId"], "session-reporter")

    def test_missing_reporter_is_rejected_without_touching_state(self):
        self.seed_state(commander=None)
        before = self.state_bytes()
        with self.assertRaises(fleetd.ReportError) as caught:
            fleetd.apply_report(task_id="T01", status="running")
        self.assertIn("reporter", str(caught.exception))
        self.assertEqual(self.state_bytes(), before)


class PartialUpdateTests(ReportTestBase):
    def existing(self):
        return {
            "id": "T01",
            "title": "旧标题",
            "workspace": "/work/w",
            "workerSessionId": "session-worker-1",
            "reporterSessionId": "session-old-reporter",
            "status": "running",
            "round": 3,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 1, "failed": 1},
            "lastEventSeqBySession": {"session-reporter": 5},
            "operatorNote": "keep me",
        }

    def test_only_explicit_fields_change(self):
        self.make_session_dir("session-worker-1")
        self.seed_state(tasks=[self.existing()])
        result = fleetd.apply_report(task_id="T01", status="通过", acceptance="2/2")
        self.assertFalse(result["created"])
        task = result["task"]
        self.assertEqual(task["status"], "passed")
        self.assertEqual(task["acceptance"], {"passed": 2, "failed": 0})
        # Untouched fields survive, including ones this command does not know.
        self.assertEqual(task["title"], "旧标题")
        self.assertEqual(task["workspace"], "/work/w")
        self.assertEqual(task["workerSessionId"], "session-worker-1")
        self.assertEqual(task["round"], 3)
        self.assertEqual(task["lastEventSeqBySession"], {"session-reporter": 5})
        self.assertEqual(task["operatorNote"], "keep me")
        # Reporter is the audit identity of this write, so it is refreshed.
        self.assertEqual(task["reporterSessionId"], "session-commander")
        self.assertEqual(task["source"], "fleetd-report")
        self.assertNotEqual(task["updatedAt"], "2026-01-01T00:00:00.000Z")
        self.assertIn("status", result["changed"])
        self.assertEqual(self.task_of(self.read_state(), "T01")["status"], "passed")

    def test_note_evidence_and_round_are_optional(self):
        self.seed_state(tasks=[self.existing()])
        fleetd.apply_report(task_id="T01", status="验收中")
        task = self.task_of(self.read_state(), "T01")
        self.assertEqual(task["round"], 3)
        self.assertNotIn("note", task)
        self.assertNotIn("evidence", task)


class TerminalStatusTests(ReportTestBase):
    def seed_passed(self):
        self.seed_state(tasks=[{
            "id": "T01", "title": "old", "workspace": "", "workerSessionId": "",
            "reporterSessionId": "session-commander", "status": "passed", "round": 2,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 2, "failed": 0},
        }])

    def test_revive_requires_force_and_never_writes_on_rejection(self):
        for terminal in ("passed", "failed", "paused"):
            with self.subTest(status=terminal):
                self.seed_state(tasks=[{
                    "id": "T01", "title": "old", "workspace": "", "workerSessionId": "",
                    "reporterSessionId": "session-commander", "status": terminal, "round": 2,
                    "updatedAt": "2026-01-01T00:00:00.000Z",
                    "acceptance": {"passed": 2, "failed": 0},
                }])
                before = self.state_bytes()
                with self.assertRaises(fleetd.ReportError) as caught:
                    fleetd.apply_report(task_id="T01", status="verifying")
                self.assertIn("--force", str(caught.exception))
                self.assertEqual(self.state_bytes(), before)
                # --force is the documented escape hatch.
                result = fleetd.apply_report(task_id="T01", status="verifying", force=True)
                self.assertEqual(result["task"]["status"], "verifying")

    def test_non_revive_transitions_need_no_force(self):
        self.seed_passed()
        result = fleetd.apply_report(task_id="T01", status="返工")
        self.assertEqual(result["task"]["status"], "rework")


class ValidationTests(ReportTestBase):
    def test_unknown_status_lists_legal_values_and_keeps_state(self):
        self.seed_state()
        before = self.state_bytes()
        with self.assertRaises(fleetd.ReportError) as caught:
            fleetd.apply_report(task_id="T01", status="差不多了")
        message = str(caught.exception)
        for legal in ("running", "verifying", "passed", "failed", "paused", "rework", "needs_decision"):
            self.assertIn(legal, message)
        self.assertEqual(self.state_bytes(), before)

    def test_task_id_is_normalized_and_validated(self):
        self.seed_state()
        self.assertEqual(fleetd.apply_report(task_id=" t3 ", status="running")["taskId"], "T3")
        with self.assertRaises(fleetd.ReportError):
            fleetd.apply_report(task_id="T 03/x", status="running")

    def test_acceptance_bounds(self):
        self.seed_state()
        cases = {"0/0": (0, 0), "5/5": (5, 0), "3/5": (3, 2), "1/3": (1, 2)}
        for text, (passed, failed) in cases.items():
            with self.subTest(value=text):
                task = fleetd.apply_report(task_id="T01", status="verifying", acceptance=text)["task"]
                self.assertEqual(task["acceptance"], {"passed": passed, "failed": failed})
        for bad in ("6/5", "a/b", "-1/2", "3", "3/0/1", ""):
            with self.subTest(value=bad):
                with self.assertRaises(fleetd.ReportError):
                    fleetd.apply_report(task_id="T01", status="verifying", acceptance=bad)

    def test_note_length_limit(self):
        self.seed_state()
        with self.assertRaises(fleetd.ReportError):
            fleetd.apply_report(task_id="T01", status="running", note="x" * 2001)
        task = fleetd.apply_report(task_id="T01", status="running", note="x" * 2000)["task"]
        self.assertEqual(len(task["note"]), 2000)


class WorkerTests(ReportTestBase):
    def setUp(self):
        super().setUp()
        self.seed_state()
        self.make_session_dir("session-worker-1")
        self.make_session_dir("session-commander")
        self.write_targets({"t07": "session-worker-1"})

    def test_alias_resolves_to_the_on_disk_session_spelling(self):
        task = fleetd.apply_report(task_id="T01", status="running", worker="t07")["task"]
        self.assertEqual(task["workerSessionId"], "session-worker-1")

    def test_empty_worker_unbinds(self):
        fleetd.apply_report(task_id="T01", status="running", worker="t07")
        task = fleetd.apply_report(task_id="T01", status="running", worker="")["task"]
        self.assertEqual(task["workerSessionId"], "")

    def test_unknown_or_missing_or_self_worker_is_rejected(self):
        for value in ("nope", "session-missing", "session-commander"):
            with self.subTest(worker=value):
                with self.assertRaises(fleetd.ReportError):
                    fleetd.apply_report(task_id="T01", status="running", worker=value)

    def test_worker_cannot_be_the_commander_session(self):
        # The parser and the host strip a commander binding, so report must not
        # write it in the first place (only visible with a non-commander reporter).
        self.make_session_dir("session-worker-2")
        with self.assertRaises(fleetd.ReportError):
            fleetd.apply_report(task_id="T01", status="running",
                                reporter="session-worker-2", worker="session-commander")
        self.assertEqual(self.read_state()["tasks"], [])


class EvidenceTests(ReportTestBase):
    def test_dedupe_merge_and_cap(self):
        self.seed_state()
        real = str(self.root / "review.json")
        pathlib.Path(real).write_text("{}", encoding="utf-8")
        fleetd.apply_report(task_id="T01", status="verifying", evidence=[real, real])
        task = self.task_of(self.read_state(), "T01")
        self.assertEqual([item["path"] for item in task["evidence"]], [os.path.abspath(real)])
        # A later report appends new paths but never duplicates an old one.
        second = str(self.root / "review.md")
        pathlib.Path(second).write_text("x", encoding="utf-8")
        fleetd.apply_report(task_id="T01", status="verifying", evidence=[real, second])
        task = self.task_of(self.read_state(), "T01")
        self.assertEqual(len(task["evidence"]), 2)
        many = [str(self.root / ("e%02d" % index)) for index in range(20)]
        with self.assertRaises(fleetd.ReportError):
            fleetd.apply_report(task_id="T01", status="verifying", evidence=many)

    def test_string_evidence_survives_a_later_append(self):
        self.seed_state(tasks=[{
            "id": "T01", "title": "t", "status": "running", "round": 1,
            "acceptance": {"passed": 0, "failed": 0},
            "evidence": ["log://t20/1"],
        }])
        real = str(self.root / "new.json")
        pathlib.Path(real).write_text("{}", encoding="utf-8")
        fleetd.apply_report(task_id="T01", status="verifying", evidence=[real])
        task = self.task_of(self.read_state(), "T01")
        paths = [item["path"] for item in task["evidence"]]
        self.assertIn("log://t20/1", paths)
        self.assertIn(os.path.abspath(real), paths)

    def test_strict_evidence_rejects_missing_path(self):
        self.seed_state()
        with self.assertRaises(fleetd.ReportError):
            fleetd.apply_report(task_id="T01", status="verifying",
                                evidence=[str(self.root / "gone.json")], strict_evidence=True)


class DryRunAndCliTests(ReportTestBase):
    def test_dry_run_computes_the_task_but_writes_nothing(self):
        self.seed_state()
        before = self.state_bytes()
        with mock.patch.object(fleetd, "_write_state_atomic") as writer:
            result = fleetd.apply_report(task_id="T09", status="passed", dry_run=True)
        writer.assert_not_called()
        self.assertTrue(result["dryRun"])
        self.assertTrue(result["created"])
        self.assertEqual(self.state_bytes(), before)

    def test_command_json_output_and_exit_codes(self):
        self.seed_state()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fleetd.command_report(self.report_args(task="T01", status="running", json=True))
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["after"]["status"], "running")
        self.assertIn("source", payload["after"])

        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_report(self.report_args(status="bogus")), 1)

    def test_command_returns_3_when_state_cannot_be_written(self):
        self.seed_state()
        real_replace = os.replace

        def failing_replace(source, destination):
            if os.path.abspath(destination) == os.path.abspath(fleetd.state_path()):
                raise OSError("disk full")
            return real_replace(source, destination)

        with mock.patch("os.replace", side_effect=failing_replace):
            with contextlib.redirect_stderr(io.StringIO()):
                code = fleetd.command_report(self.report_args())
        self.assertEqual(code, 3)

    def test_unreadable_state_returns_exit_3(self):
        self.seed_state()
        os.unlink(fleetd.state_path())
        os.makedirs(fleetd.state_path())  # state.json is now a directory
        with contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_report(self.report_args())
        self.assertEqual(code, 3)

    def test_atomic_write_failure_leaves_previous_state_intact(self):
        self.seed_state()
        before = self.state_bytes()
        real_replace = os.replace

        def failing_replace(source, destination):
            if os.path.abspath(destination) == os.path.abspath(fleetd.state_path()):
                raise OSError("disk full")
            return real_replace(source, destination)

        with mock.patch("os.replace", side_effect=failing_replace):
            with self.assertRaises(fleetd.FleetdError):
                fleetd.apply_report(task_id="T01", status="running")
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(glob.glob(fleetd.state_path() + ".tmp-fleetd-*"), [])

    def test_note_and_evidence_survive_a_host_state_round_trip(self):
        self.seed_state()
        real = str(self.root / "review.json")
        pathlib.Path(real).write_text("{}", encoding="utf-8")
        fleetd.apply_report(task_id="T01", status="verifying", title="卡",
                           note="原始备注", evidence=[real])
        # Simulate POST /fleet/api/state: whitelist rebuild drops note/evidence.
        state = self.read_state()
        task = state["tasks"][0]
        keep = ("id", "title", "workspace", "workerSessionId", "reporterSessionId",
                "status", "round", "updatedAt", "acceptance")
        state["tasks"] = [{key: task[key] for key in keep if key in task}]
        with open(fleetd.state_path(), "w", encoding="utf-8") as handle:
            json.dump(state, handle)

        restored = fleetd.apply_report(task_id="T01", status="验收中")["task"]
        self.assertEqual(restored["note"], "原始备注")
        self.assertEqual([item["path"] for item in restored["evidence"]], [os.path.abspath(real)])
        # A new --evidence merges into the recovered list instead of starting over.
        second = str(self.root / "review.md")
        pathlib.Path(second).write_text("x", encoding="utf-8")
        merged = fleetd.apply_report(task_id="T01", status="验收中", evidence=[second])["task"]
        self.assertEqual([item["path"] for item in merged["evidence"]],
                         [os.path.abspath(real), os.path.abspath(second)])

    def test_gbk_console_success_output_does_not_fail_after_write(self):
        # cp936 is the default console encoding on zh-CN Windows; an emoji in
        # the success line used to raise after state.json was already written.
        self.seed_state()
        env = dict(os.environ)
        env["FLEET_HOME"] = fleetd.HOME
        env["PYTHONIOENCODING"] = "cp936"
        env.pop("PYTHONUTF8", None)
        command = [
            sys.executable, str(TOOLS / "fleetd.py"), "report",
            "--task", "T01", "--status", "通过", "--title", "中文标题 ✅",
            "--note", "中文备注", "--reporter", "session-commander",
        ]
        first = subprocess.run(command, env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.task_of(self.read_state(), "T01")["status"], "passed")
        second = subprocess.run(command + ["--json"], env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        self.assertEqual(second.returncode, 0, second.stderr)
        payload = json.loads(second.stdout)
        self.assertEqual(payload["after"]["title"], "中文标题 ✅")

    def test_lock_contention_times_out(self):
        self.seed_state()
        code = "\n".join([
            "import sys, time",
            "sys.path.insert(0, %r)" % str(TOOLS),
            "import fleetd",
            "with fleetd.file_lock(fleetd.state_lock_path(), timeout=10):",
            "    print('held', flush=True)",
            "    time.sleep(3)",
        ])
        env = dict(os.environ)
        env["FLEET_HOME"] = fleetd.HOME
        proc = subprocess.Popen([sys.executable, "-c", code], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "held")
            started = time.monotonic()
            with self.assertRaises(fleetd.FleetdError) as caught:
                fleetd.apply_report(task_id="T01", status="running", lock_timeout=0.3)
            self.assertLess(time.monotonic() - started, 2.5)
            self.assertIn("state.lock", str(caught.exception))
        finally:
            proc.kill()
            proc.wait(timeout=10)
            proc.communicate()
        # The lock dies with its holder: the next report succeeds.
        self.assertEqual(fleetd.apply_report(task_id="T01", status="running")["task"]["status"], "running")


if __name__ == "__main__":
    unittest.main()
