"""T344 regression tests for the six review-gate blocking findings.

Covers:
  * round-less explicit `report` on an open round lands (status/unbind) while an
    explicitly OLDER `--round` stays stale;
  * a spawn retry (`--reuse-session-id`) finishes the card binding when the card
    still names the PREVIOUS worker of the same round;
  * a timed-out spawn is recoverable through the REAL `fleetd.main()`: reconcile
    settles the reservation and binds the card, and the retry opens the round
    the first attempt promised (review round 2, blocking 1 + 2);
  * `fleetd` and `sidecar-watchdog` resolve the same default workspace, and the
    local review dir resolver still finds an existing gate;
  * `fleet_state_repair` exits non-zero when a request was refused even though
    other requests were applied.

Round 3 additions:
  * reconcile binds an UNBOUND card and still opens the round the timed-out
    attempt promised (blocking 2);
  * a chat report updates a spawn card without dropping review evidence that
    `fleetd review --task` attached to it (blocking 3).

Run:  python -m unittest tools.tests.test_t344_regressions -v
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


def card(**overrides):
    base = {
        "id": "T01",
        "title": "T01 test",
        "status": "running",
        "round": 2,
        "roundStartedAt": "2026-01-01T00:00:00.000Z",
        "workerSessionId": "session-old",
        "reporterSessionId": "session-commander",
        "acceptance": {"passed": 0, "failed": 0},
        "updatedAt": "2026-01-01T00:00:00.000Z",
    }
    base.update(overrides)
    return base


class RoundLessReportTest(unittest.TestCase):
    """Finding 1: the generation guard must not swallow explicit reports."""

    def setUp(self):
        self.state = {"commanderSessionId": "session-commander",
                      "tasks": [card()]}
        patcher = mock.patch.object(fleetd, "load_report_authority", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_commander_round_less_report_updates_status(self):
        task, _before, changed = fleetd.report_task_update(
            self.state, "T01", "rework", reporter="session-commander")
        self.assertEqual(task["status"], "rework")
        self.assertIn("status", changed)
        self.assertEqual(task["round"], 2, "a round-less report stays in the current round")

    def test_round_less_report_can_unbind_worker(self):
        task, _before, changed = fleetd.report_task_update(
            self.state, "T01", "running", worker="", reporter="session-commander")
        self.assertEqual(task["workerSessionId"], "")
        self.assertIn("workerSessionId", changed)

    def test_explicit_older_round_is_still_stale(self):
        task, _before, _changed = fleetd.report_task_update(
            self.state, "T01", "passed", round_number=1, reporter="session-old")
        self.assertEqual(task["status"], "running", "older round must not complete the card")
        self.assertEqual(task["round"], 2)
        self.assertEqual(task["workerSessionId"], "session-old")


class SpawnRetryBindingTest(unittest.TestCase):
    """Finding 2: the retry hint must be able to finish the binding."""

    def setUp(self):
        patcher = mock.patch.object(fleetd, "load_report_authority", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retry_rebinds_previous_worker_when_round_matches(self):
        state = {"tasks": [card()]}
        task, _before, changed = fleetd.spawn_card_update(
            state, "T01", "session-new", title="T01 test", workspace="D:/w",
            reporter="session-commander", commander="session-commander",
            authority_entry={}, retry_of="session-new", target_round=2,
            retry_previous_worker="session-old")
        self.assertEqual(task["workerSessionId"], "session-new")
        self.assertIn("workerSessionId", changed)

    def test_retry_without_a_recorded_pre_spawn_worker_keeps_the_card(self):
        # Reconcile already dropped spawn-pending, so nobody knows whether the
        # card still names the pre-spawn worker: never steal it.
        state = {"tasks": [card()]}
        task, _before, _changed = fleetd.spawn_card_update(
            state, "T01", "session-new", title="T01 test", workspace="D:/w",
            reporter="session-commander", commander="session-commander",
            authority_entry={}, retry_of="session-new", target_round=2)
        self.assertEqual(task["workerSessionId"], "session-old")

    def test_retry_on_a_later_round_keeps_the_foreign_worker(self):
        state = {"tasks": [card(round=4)]}
        task, _before, _changed = fleetd.spawn_card_update(
            state, "T01", "session-new", title="T01 test", workspace="D:/w",
            reporter="session-commander", commander="session-commander",
            authority_entry={}, retry_of="session-new", target_round=2,
            retry_previous_worker="session-old")
        self.assertEqual(task["workerSessionId"], "session-old")


class DefaultPathConsistencyTest(unittest.TestCase):
    """Finding 4: fleetd and the watchdog must agree on the workspace/root."""

    def test_fleet_workspace_defaults_to_repo_root_like_watchdog(self):
        if os.environ.get("FLEET_WORKSPACE") or fleetd._config_path("core", "workspace"):
            # The watchdog reads no config, so an operator config that sets
            # core.workspace makes the two differ by design; this test only
            # owns the DEFAULT resolution.
            self.skipTest("the workspace is overridden in this environment")
        spec = importlib.util.spec_from_file_location(
            "t344_sidecar_watchdog", str(TOOLS / "sidecar-watchdog.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(
            os.path.normcase(os.path.abspath(fleetd.FLEET_WORKSPACE)),
            os.path.normcase(os.path.abspath(module.WATCH_WORKSPACE)))

    def test_local_review_dir_skips_a_directory_without_review_py(self):
        # Review R4-3: an existing but EMPTY default dir must not shadow a
        # usable gate; selection is by review.py, not by directory existence.
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            empty = root / "empty-gate"
            empty.mkdir()
            legacy = root / "legacy-gate"
            legacy.mkdir()
            (legacy / "review.py").write_text("# gate\n", encoding="utf-8")
            with mock.patch.dict(os.environ,
                                 {"FLEET_REVIEW_DIR": str(empty),
                                  "FLEET_REVIEW_LEGACY_DIR": str(legacy)},
                                 clear=False):
                self.assertEqual(
                    os.path.normcase(fleetd.local_review_dir()),
                    os.path.normcase(str(legacy)),
                    "a gate that has review.py must win over an empty dir")
                self.assertEqual(
                    os.path.normcase(fleetd.local_review_script()),
                    os.path.normcase(str(legacy / "review.py")))


class RepairExitCodeTest(unittest.TestCase):
    """Finding 6: a refused request must not hide behind a successful one."""

    def test_partial_refusal_exits_nonzero(self):
        import fleet_state_repair as repair
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            state_path = root / "state.json"
            state = {
                "updatedAt": "2026-01-01T00:00:00.000Z",
                "tasks": [
                    card(id="T01", workerSessionId="", reporterSessionId="session-r"),
                    card(id="T02", workerSessionId="", reporterSessionId="session-c"),
                ],
            }
            state_path.write_text(json.dumps(state), encoding="utf-8")
            with mock.patch.object(fleetd, "state_path", return_value=str(state_path)), \
                    mock.patch.object(fleetd, "state_lock_path",
                                      return_value=str(root / "state.lock")), \
                    mock.patch.object(fleetd, "load_report_authority", return_value={}), \
                    mock.patch.object(fleetd, "session_dir_exists", return_value=True), \
                    mock.patch.object(repair, "report", return_value=None):
                code = repair.main(["--apply",
                                    "--set-worker", "T01=session-r",
                                    "--set-worker", "T02=session-ok"])
        self.assertEqual(code, 1, "one refused request must make the run fail")


class SpawnTimeoutRetryProbeTest(unittest.TestCase):
    """Blocking 1 + 2, reproduced the way the review gate does it.

    The gate puts a timed-out spawn's reservation on disk, patches only the host
    boundaries (`wait_spawn_result` / `wait_session_log` / `append_spawn_request`)
    and calls the REAL `fleetd.main()` for the retry. These tests do the same, so
    they fail whenever the CLI can no longer recover the card — a unit test on
    `spawn_card_update` alone cannot see the reconcile step `main()` runs first.
    """

    SESSION_NEW = "session-new"
    SESSION_OLD = "session-old"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "dsh-fleet"
        self.home.mkdir()
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self._saved = {name: getattr(fleetd, name) for name in
                       ("HOME", "SPAWN_QUEUE", "SPAWN_RESULT", "SPAWN_PENDING",
                        "TARGETS_FILE", "SESSIONS")}
        fleetd.HOME = str(self.home)
        fleetd.SPAWN_QUEUE = str(self.home / "spawn-queue.jsonl")
        fleetd.SPAWN_RESULT = str(self.home / "spawn-result.jsonl")
        fleetd.SPAWN_PENDING = str(self.home / "spawn-pending.jsonl")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SESSIONS = str(self.sessions)
        self.addCleanup(self._restore)
        self.write_targets({"t01": self.SESSION_NEW})
        self.write_state([card()])

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    # -- fixtures ---------------------------------------------------------
    def add_session(self, session_id):
        log = self.sessions / "ws" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")

    def write_state(self, tasks):
        payload = {"version": 2, "commanderSessionId": "session-commander",
                   "briefings": {}, "tasks": tasks, "hiddenSessions": [],
                   "updatedAt": "2026-01-01T00:00:00.000Z"}
        (self.home / "state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_card(self):
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        return next(task for task in state["tasks"] if task["id"] == "T01")

    def write_targets(self, targets):
        pathlib.Path(fleetd.TARGETS_FILE).write_text(
            json.dumps(targets, ensure_ascii=False), encoding="utf-8")

    def write_pending(self, records):
        pathlib.Path(fleetd.SPAWN_PENDING).write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
            encoding="utf-8")

    def pending_entry(self, **overrides):
        entry = {
            "alias": "t01",
            "sessionId": self.SESSION_NEW,
            "requestId": "spawn-probe-1",
            "deadline": time.time() + 900,
            "startedAt": fleetd.iso_now(),
            "previous": {},
            "cardWorkerBefore": self.SESSION_OLD,
        }
        entry.update(overrides)
        return entry

    # -- driver -----------------------------------------------------------
    def run_main(self, argv):
        """Run real `fleetd.main()` with only the host boundaries faked."""
        queued = []
        out = io.StringIO()
        with mock.patch.object(fleetd, "wait_spawn_result",
                              return_value={"ok": True, "sessionId": self.SESSION_NEW}), \
                mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                mock.patch.object(fleetd, "append_spawn_request",
                                  side_effect=queued.append), \
                mock.patch.object(sys, "argv", ["fleetd.py"] + argv), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.main()
        return code, out.getvalue(), queued

    def run_spawn_retry(self):
        return self.run_main([
            "spawn", "t01", "--cwd", str(self.root), "--title", "T01 修复绑定",
            "--prompt", "干活", "--reuse-session-id", self.SESSION_NEW,
            "--timeout", "5", "--poll", "0.01", "--json"])

    # -- blocking 1 -------------------------------------------------------
    def test_retry_after_reconcile_binds_the_card_to_the_new_session(self):
        # The session log exists, so main()'s reconcile settles AND DELETES the
        # reservation before the retry starts. The retry can no longer read
        # `cardWorkerBefore`; reconcile itself has to finish the binding.
        self.add_session(self.SESSION_NEW)
        self.write_pending([self.pending_entry()])
        code, _out, _queued = self.run_spawn_retry()
        self.assertEqual(code, 0)
        card = self.read_card()
        self.assertEqual(card["workerSessionId"], self.SESSION_NEW,
                         "the timed-out spawn's Session must end up on the card")
        self.assertEqual(card["round"], 3,
                         "the attempt's round must be opened, not left on the old one")
        self.assertEqual(fleetd.read_pending(), [], "the settled reservation is gone")

    def test_retry_after_reconcile_uses_the_reservation_recorded_bind_target(self):
        # Same, but the reservation carries the fields command_spawn writes
        # (bindTaskId/targetRound/title): reconcile must use them verbatim.
        self.add_session(self.SESSION_NEW)
        self.write_pending([self.pending_entry(bindTaskId="T01", targetRound=3,
                                               title="T01 修复绑定",
                                               workspace=str(self.root))])
        code, _out, _queued = self.run_spawn_retry()
        self.assertEqual(code, 0)
        card = self.read_card()
        self.assertEqual(card["workerSessionId"], self.SESSION_NEW)
        self.assertEqual(card["round"], 3)
        self.assertEqual(card["title"], "T01 test",
                         "an existing card keeps its title on a rebind")

    def test_any_command_settles_the_card_of_a_delivered_spawn(self):
        # No retry at all: the next unrelated command proves delivery and must
        # leave the card pointing at the Session that was actually created.
        self.add_session(self.SESSION_NEW)
        self.write_pending([self.pending_entry()])
        code, _out, _queued = self.run_main(["targets"])
        self.assertEqual(code, 0)
        self.assertEqual(self.read_card()["workerSessionId"], self.SESSION_NEW)
        self.assertEqual(fleetd.read_pending(), [])

    # -- blocking 2 -------------------------------------------------------
    def test_retry_with_the_reservation_intact_opens_the_promised_round(self):
        # No session log yet, so reconcile KEEPS the reservation: the retry
        # itself must rebind AND open the round the first attempt promised, and
        # the injected clause has to ask the worker to report that round.
        self.write_pending([self.pending_entry()])
        code, out, queued = self.run_spawn_retry()
        self.assertEqual(code, 0)
        card = self.read_card()
        self.assertEqual(card["workerSessionId"], self.SESSION_NEW)
        self.assertEqual(card["round"], 3,
                         "the retry must open the round the first attempt promised")
        payload = json.loads(out)
        self.assertEqual(payload["cardRound"], 3,
                         "the reported clause round and the card must agree")
        self.assertTrue(queued, "the retry re-queues the spawn request")
        self.assertIn("--round 3", queued[0]["prompt"],
                      "the worker must be told to report the new round")
        self.assertNotIn("--round 2", queued[0]["prompt"])

    def test_retry_does_not_steal_a_card_rebound_by_another_worker(self):
        # The reservation says the card named session-old before the attempt,
        # but another writer bound session-other: keep it, in its own round.
        self.add_session(self.SESSION_NEW)
        self.write_state([card(workerSessionId="session-other")])
        self.write_pending([self.pending_entry()])
        code, _out, _queued = self.run_spawn_retry()
        self.assertEqual(code, 0)
        bound = self.read_card()
        self.assertEqual(bound["workerSessionId"], "session-other")
        self.assertEqual(bound["round"], 2)

    def test_reconcile_binds_the_card_even_when_the_alias_was_rebound(self):
        # R4 open question: an operator that took the alias keeps the name, but
        # the receipt proves the Session exists and the card binding does not
        # depend on the alias (the command's alias-conflict exit binds it too).
        self.add_session(self.SESSION_NEW)
        self.write_state([card(workerSessionId="", status="passed", round=2)])
        self.write_targets({"t01": "session-other"})
        self.write_pending([self.pending_entry(bindTaskId="T01", targetRound=3)])
        code, _out, _queued = self.run_main(["targets"])
        self.assertEqual(code, 0)
        bound = self.read_card()
        self.assertEqual(bound["workerSessionId"], self.SESSION_NEW,
                         "the created Session must still reach its card")
        self.assertEqual(bound["round"], 3)
        self.assertEqual(fleetd.read_pending(), [], "the settled reservation is gone")
        self.assertEqual(
            json.loads(pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))["t01"],
            "session-other", "an operator rebind must not be overwritten")

    def test_reconcile_opens_the_promised_round_of_an_unbound_card(self):
        # Review round 3, blocking 2 (the gate's own probe): the card has NO
        # worker, so there is no pre-spawn worker to compare against. Binding it
        # must still open the round attempt 1 promised (targetRound=3): a card
        # left on round=2/status=passed while the injected clause asks the worker
        # for `--round 3` stays wrong forever in chat/--no-report-clause mode.
        self.add_session(self.SESSION_NEW)
        self.write_state([card(workerSessionId="", status="passed", round=2)])
        self.write_pending([self.pending_entry(bindTaskId="T01", targetRound=3,
                                               cardWorkerBefore=None)])
        code, _out, _queued = self.run_main(["targets"])
        self.assertEqual(code, 0)
        bound = self.read_card()
        self.assertEqual(bound["workerSessionId"], self.SESSION_NEW)
        self.assertEqual(bound["round"], 3,
                         "an unbound card must still receive the promised round")
        self.assertEqual(bound["status"], "running",
                         "an unbound card must not keep its stale passed status")


class OverlappingSpawnBindingTest(unittest.TestCase):
    """R4-2: a second, overlapping spawn must not steal the card."""

    def setUp(self):
        patcher = mock.patch.object(fleetd, "load_report_authority", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def spawn(self, state, session_id):
        return fleetd.spawn_card_update(
            state, "T01", session_id, title="T01 test", workspace="D:/w",
            reporter="session-commander", commander="session-commander",
            authority_entry={}, spawn_started_at="2026-01-01T00:00:00.000Z",
            target_round=3, retry_previous_worker=None)

    def test_the_second_overlapping_spawn_keeps_the_running_worker(self):
        # Both attempts read round 2, so both promise round 3. The first binds
        # its Session; the second must not take the card from a worker that is
        # still running (the card write lands between the two calls).
        state = {"tasks": [card(workerSessionId="")]}
        first, _before, _changed = self.spawn(state, "session-a")
        self.assertEqual(first["workerSessionId"], "session-a")
        self.assertEqual(first["round"], 3)
        state["tasks"][0] = first
        second, _before2, changed2 = self.spawn(state, "session-b")
        self.assertEqual(second["workerSessionId"], "session-a",
                         "an overlapping spawn must not steal a running worker")
        self.assertEqual(second["round"], 3)
        self.assertEqual(changed2, [], "nothing to rewrite: the card stays as it is")

class SpawnCardEvidenceTest(unittest.TestCase):
    """Blocking 3: a chat report must not drop review evidence from a spawn card.

    `fleetd review --task` attaches evidence to a spawn card WITHOUT granting it
    report authority (that is what keeps it chat-reportable), so the next chat
    block rebuilds the card. The rebuild has to keep the evidence.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "fleet-home"
        self.home.mkdir()
        self.sessions = self.root / "sessions"
        (self.sessions / "ws" / "session-worker").mkdir(parents=True)
        self._saved = {name: getattr(fleetd, name) for name in ("HOME", "SESSIONS")}
        fleetd.HOME = str(self.home)
        fleetd.SESSIONS = str(self.sessions)
        self.addCleanup(self._restore)
        patcher = mock.patch.object(fleetd, "load_report_authority", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.write_state([card(workerSessionId="session-worker", round=2,
                               status="running", source="fleetd-spawn",
                               note="review 已跑完", noteAt="2026-01-01T00:00:00.000Z",
                               waiting_on="user", owner="lead",
                               next_action="等评审",
                               objects=[{"kind": "mr", "value": "acme/web!12"}],
                               archivedAt="2026-01-01T01:00:00.000Z",
                               userConfirmedAt="2026-01-01T01:00:00.000Z",
                               lastBeatAt="2026-01-01T01:00:00.000Z")])

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    def write_state(self, tasks):
        payload = {"version": 2, "commanderSessionId": "session-commander",
                   "briefings": {}, "tasks": tasks, "hiddenSessions": [],
                   "updatedAt": "2026-01-01T00:00:00.000Z"}
        (self.home / "state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def card(self):
        return next(task for task in self.read_state()["tasks"] if task["id"] == "T01")

    def test_chat_report_keeps_evidence_attached_to_a_spawn_card(self):
        ok, message = fleetd.attach_task_evidence("T01", [str(self.root)])
        self.assertTrue(ok, message)
        attached = self.card()["evidence"]
        self.assertTrue(attached, "the review evidence must be on the card")
        chat = {"taskId": "T01", "title": "chat summary", "status": "passed",
                "round": 2, "workerSessionId": None,
                "acceptance": {"passed": 2, "failed": 0}}
        stats = {}
        out = fleetd.upsert_reports(self.read_state()["tasks"], [chat],
                                    "session-chatter", "2026-01-02T00:00:00.000Z",
                                    stats=stats)
        rebuilt = next(task for task in out if task["id"] == "T01")
        self.assertFalse(stats.get("skipped_report_source"),
                         "a spawn card stays chat-reportable, so the block must land")
        self.assertEqual(rebuilt["status"], "passed")
        self.assertEqual(rebuilt["workerSessionId"], "session-worker")
        self.assertEqual(rebuilt["evidence"], attached,
                         "the chat rebuild must keep the attached review evidence")
        self.assertEqual(rebuilt["note"], "review 已跑完",
                         "a chat block carries no note, so it must not erase one")
        self.assertEqual(rebuilt["noteAt"], "2026-01-01T00:00:00.000Z")
        self.assertEqual(rebuilt["waiting_on"], "user",
                         "a chat block carries no waiting_on either")
        # The fields a chat block knows nothing about must survive the rebuild
        # (review R4-1): a summary is not a lifecycle event.
        self.assertEqual(rebuilt["owner"], "lead")
        self.assertEqual(rebuilt["next_action"], "等评审")
        self.assertEqual(rebuilt["objects"], [{"kind": "mr", "value": "acme/web!12"}])
        self.assertEqual(rebuilt["archivedAt"], "2026-01-01T01:00:00.000Z",
                         "a chat summary must not un-archive the card")
        self.assertEqual(rebuilt["userConfirmedAt"], "2026-01-01T01:00:00.000Z")
        self.assertEqual(rebuilt["lastBeatAt"], "2026-01-01T01:00:00.000Z")


if __name__ == "__main__":
    unittest.main()
