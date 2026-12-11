"""Reporter identity for `fleetd report` / `fleetd spawn` (T379).

Root cause this test file pins down: `report --reporter` used to default to
`state.commanderSessionId`, so a WORKER running `fleetd report` wrote
`reporterSessionId == commander`. The wake-up chain then judged the report a
self-write (`skipped`, reason `self`) and the lead never got the
"worker finished" wake-up.

Contract under test:

  * reporter priority is `--reporter` > `$DSH_SESSION_ID` > `commander`;
  * a worker's report carries its OWN session id on the card and queues a real
    notice for the commander (not `skipped/self`);
  * `$DSH_SESSION_ID == commander` is still a self-write: `skipped/self`, no
    queue line (a lead must never wake itself);
  * without `$DSH_SESSION_ID` the commander fallback is unchanged (old scripts,
    scheduled tasks);
  * a value that does not look like a session id is ignored.

Run:  python -m pytest tools/tests/test_reporter_identity.py -q
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import sys
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fleetd  # noqa: E402
from test_report_notify import NotifyTestBase  # noqa: E402

COMMANDER = "session-commander"
WORKER = "session-worker"


class ReporterIdentityBase(NotifyTestBase):
    def report_args(self, **overrides):
        values = dict(
            task="T07", status="passed", acceptance=None, note=None, evidence=None,
            title=None, worker=None, round_number=1, reporter=None,
            force=True, dry_run=False, strict_evidence=False, json=True,
            workspace=None, waiting_on=None, owner=None, next_action=None,
            strict=False, object=None,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_report(self, **overrides):
        """Run the real `fleetd report` command entry and return its result JSON."""
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_report(self.report_args(**overrides))
        self.assertEqual(code, 0, "report failed: %s" % err.getvalue())
        return json.loads(out.getvalue())

    def card_of(self, task_id="T07"):
        for task in self.read_state()["tasks"]:
            if task.get("id") == task_id:
                return task
        return None

    def notify_entry(self, key="T07:1"):
        return self.ledger(key)


class InjectedSessionReporterTests(ReporterIdentityBase):
    def test_worker_report_carries_its_own_id_and_wakes_the_commander(self):
        """① $DSH_SESSION_ID=session-worker: the card and the wake both say worker."""
        self.seed_state([self.card(status="running")])
        with mock.patch.dict(os.environ, {"DSH_SESSION_ID": WORKER}):
            result = self.run_report(status="passed")
        self.assertEqual(result["after"]["reporterSessionId"], WORKER,
                         "the card must name the session that actually reported")
        self.assertEqual(result["notify"]["state"], "sent")
        entry = self.notify_entry()
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["reporterSessionId"], WORKER)
        self.assertNotEqual((entry["state"], entry.get("reason")),
                            ("skipped", "self"),
                            "a worker report must never be filed as a self-write")
        self.assertEqual(len(self.queue()), 1, "the lead gets exactly one wake-up")
        self.assertEqual(self.queue()[0]["sessionId"], COMMANDER)

    def test_lead_reporting_with_its_own_id_stays_a_self_write(self):
        """② $DSH_SESSION_ID == commander: still skipped/self, never a self-wake."""
        self.seed_state([self.card(status="running")])
        with mock.patch.dict(os.environ, {"DSH_SESSION_ID": COMMANDER}):
            result = self.run_report(status="passed")
        self.assertEqual(result["after"]["reporterSessionId"], COMMANDER)
        self.assertEqual(result["notify"]["state"], "skipped")
        self.assertEqual(result["notify"]["reason"], "self")
        entry = self.notify_entry()
        self.assertEqual(entry["state"], "skipped")
        self.assertEqual(entry["reason"], "self")
        self.assertEqual(self.queue(), [], "the lead must not wake itself")

    def test_without_the_variable_the_commander_is_still_the_reporter(self):
        """③ No $DSH_SESSION_ID (old scripts, scheduled tasks): unchanged."""
        self.seed_state([self.card(status="running")])
        self.assertNotIn("DSH_SESSION_ID", os.environ)
        result = self.run_report(status="passed")
        self.assertEqual(result["after"]["reporterSessionId"], COMMANDER)
        self.assertEqual(result["notify"]["state"], "skipped")
        self.assertEqual(result["notify"]["reason"], "self")

    def test_explicit_reporter_wins_over_the_variable(self):
        """④ --reporter X beats $DSH_SESSION_ID."""
        self.seed_state([self.card(status="running")])
        with mock.patch.dict(os.environ, {"DSH_SESSION_ID": WORKER}):
            result = self.run_report(status="passed", reporter="session-explicit")
        self.assertEqual(result["after"]["reporterSessionId"], "session-explicit")
        entry = self.notify_entry()
        self.assertEqual(entry["reporterSessionId"], "session-explicit")
        self.assertEqual(entry["state"], "sent")

    def test_a_non_session_value_is_ignored(self):
        """A placeholder/foreign value must not become the card's reporter."""
        self.seed_state([self.card(status="running")])
        for bogus in ("", "  ", "worker-1", "not-a-session"):
            with mock.patch.dict(os.environ, {"DSH_SESSION_ID": bogus}):
                self.assertIsNone(fleetd.injected_session_id())
            with mock.patch.dict(os.environ, {"DSH_SESSION_ID": bogus}):
                result = self.run_report(status="passed")
            self.assertEqual(result["after"]["reporterSessionId"], COMMANDER,
                             "bogus %r must fall back to the commander" % (bogus,))

    def test_worker_reporting_its_own_binding_keeps_the_reporter_but_still_wakes(self):
        """The real T377 shape: worker == card worker.

        `report_task_update` keeps the previous reporter so the host sanitizer
        does not blank `workerSessionId`, but the wake-up guard uses the REAL
        emitter — so the commander is still woken. This is the regression the
        whole task is about.
        """
        self.seed_state([self.card(status="running", workerSessionId=WORKER)])
        with mock.patch.dict(os.environ, {"DSH_SESSION_ID": WORKER}):
            result = self.run_report(status="passed")
        card = self.card_of()
        self.assertEqual(card["workerSessionId"], WORKER)
        self.assertEqual(card["reporterSessionId"], COMMANDER,
                         "worker == reporter would be blanked by the host")
        self.assertEqual(result["notify"]["state"], "sent",
                         "the real emitter still wakes the commander")
        entry = self.notify_entry()
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["reporterSessionId"], WORKER)
        self.assertEqual(len(self.queue()), 1)


class SpawnCardReporterTests(ReporterIdentityBase):
    def test_spawn_card_defaults_to_the_injected_session(self):
        """The same rule for the other entry that writes reporterSessionId."""
        self.seed_state([])
        with mock.patch.dict(os.environ, {"DSH_SESSION_ID": WORKER}):
            result = fleetd.bind_spawn_card("T09", "session-child",
                                            title="T09 子会话")
        self.assertTrue(result.get("ok"))
        card = self.card_of("T09")
        self.assertIsNotNone(card, "bind_spawn_card must create the card")
        self.assertEqual(card["reporterSessionId"], WORKER)
        self.assertEqual(card["workerSessionId"], "session-child")

    def test_spawn_card_without_the_variable_keeps_the_commander(self):
        self.seed_state([])
        self.assertNotIn("DSH_SESSION_ID", os.environ)
        result = fleetd.bind_spawn_card("T10", "session-child", title="T10 子会话")
        self.assertTrue(result.get("ok"))
        self.assertEqual(self.card_of("T10")["reporterSessionId"], COMMANDER)


if __name__ == "__main__":
    unittest.main()
