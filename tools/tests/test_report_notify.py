"""Unit tests for the report -> commander wake-up hand-off.

Run:  python -m pytest tools/tests/test_report_notify.py -q

Contract under test (`apply_report` / `apply_report_events` -> relay queue):

  * only a card with a REAL worker binding (`workerSessionId` non-empty and not
    the commander) reported by a NON-commander session queues a notice;
  * the commander (or a default `--reporter`, which resolves to the commander)
    writing a report is a self-write: it records `state=skipped, reason=self`
    and never queues anything (T114 regression);
  * the idempotency key is `taskId:round`: a second worker report for the same
    card and round, or a key already claimed by the host's `relay-wake.jsonl`
    turn-end ledger, is suppressed as `duplicate`; `skipped` is not terminal,
    so a later genuine worker report for the same round still notifies;
  * a broken queue (host unavailable / unwritable queue) never loses the card:
    the notice stays `pending` with an attempt counter and is dead-lettered to
    `relay-dead.jsonl` after MAX_NOTIFY_ATTEMPTS.
"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

COMMANDER = "session-commander"
WORKER = "session-worker-1"


class NotifyTestBase(unittest.TestCase):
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

    def seed_state(self, tasks=None, commander=COMMANDER):
        state = {
            "version": 2,
            "commanderSessionId": commander,
            "briefings": {},
            "tasks": list(tasks or []),
            "hiddenSessions": [],
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }
        with open(fleetd.state_path(), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        return state

    def card(self, **overrides):
        task = {
            "id": "T07",
            "title": "worker 汇报卡",
            "workspace": "/work/w",
            "workerSessionId": WORKER,
            "reporterSessionId": COMMANDER,
            "status": "running",
            "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
        }
        task.update(overrides)
        return task

    def make_session_dir(self, session_id):
        os.makedirs(os.path.join(fleetd.SESSIONS, "--test--", session_id), exist_ok=True)

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def read_jsonl(self, path):
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def queue(self):
        return self.read_jsonl(fleetd.relay_queue_path())

    def ledger_entries(self):
        return self.read_jsonl(fleetd.notify_ledger_path())

    def ledger(self, key=None):
        entries = {}
        for entry in self.ledger_entries():
            entries[entry.get("key")] = entry
        return entries.get(key) if key is not None else entries


class SelfWriteGuardTests(NotifyTestBase):
    def test_commander_self_report_records_skip_and_queues_nothing(self):
        self.seed_state([self.card(status="passed")])
        # No --reporter: it defaults to state.commanderSessionId, i.e. self.
        # owner/next_action keep the card contract satisfied (T180): a self report
        # with a complete card must not warn.
        result = fleetd.apply_report(task_id="T07", status="passed", round_number=1,
                                     owner="lead", next_action="主对话验收后归档")
        self.assertEqual(result["notify"]["state"], "skipped")
        self.assertEqual(result["notify"]["reason"], "self")
        self.assertEqual(self.queue(), [], "a commander self-report must not wake itself")
        entry = self.ledger("T07:1")
        self.assertEqual(entry["state"], "skipped")
        self.assertEqual(entry["reason"], "self")
        self.assertEqual(
            [item for item in self.ledger_entries() if item.get("state") == "sent"], [],
            "no sent notification may exist for a self report")
        self.assertEqual(result["warnings"], [], "a normal self report must not warn")

    def test_worker_report_queues_exactly_one_wake(self):
        self.seed_state([self.card()])
        result = fleetd.apply_report(task_id="T07", status="verifying",
                                     round_number=1, reporter=WORKER)
        self.assertEqual(result["notify"]["state"], "sent")
        queued = self.queue()
        self.assertEqual(len(queued), 1)
        line = queued[0]
        self.assertEqual(line["id"], "fleet-report-t07-r1")
        self.assertEqual(line["sessionId"], COMMANDER)
        self.assertEqual(line["source"], "fleet-report")
        self.assertIn("T07", line["text"])
        self.assertIn("第1轮", line["text"])
        entry = self.ledger("T07:1")
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["reporterSessionId"], WORKER)

    def test_report_without_a_worker_binding_stays_silent(self):
        self.seed_state([self.card(workerSessionId="")])
        result = fleetd.apply_report(task_id="T07", status="passed",
                                     round_number=1, reporter=WORKER)
        self.assertEqual(result["notify"]["state"], "skipped")
        self.assertEqual(result["notify"]["reason"], "no worker")
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.ledger("T07:1")["state"], "skipped")

    def test_worker_bound_to_the_commander_stays_silent(self):
        self.seed_state([self.card(workerSessionId=COMMANDER)])
        self.make_session_dir(COMMANDER)
        result = fleetd.apply_report(task_id="T07", status="running",
                                     round_number=1, reporter="session-other")
        self.assertEqual(result["notify"]["state"], "skipped")
        self.assertEqual(result["notify"]["reason"], "worker is commander")
        self.assertEqual(self.queue(), [])

    def test_a_later_worker_report_for_the_same_round_still_notifies(self):
        self.seed_state([self.card()])
        first = fleetd.apply_report(task_id="T07", status="running", round_number=1,
                                    note="commander passes it on")
        self.assertEqual(first["notify"]["state"], "skipped")
        second = fleetd.apply_report(task_id="T07", status="passed", round_number=1,
                                     reporter=WORKER)
        self.assertEqual(second["notify"]["state"], "sent",
                         "skipped is not terminal: a genuine worker report still wakes")
        self.assertEqual(len(self.queue()), 1)


class ReportWakeTests(NotifyTestBase):
    def test_same_task_and_round_returns_once(self):
        self.seed_state([self.card()])
        first = fleetd.apply_report(task_id="T07", status="running", round_number=1,
                                    reporter=WORKER, note="first")
        self.assertEqual(first["notify"]["state"], "sent")
        second = fleetd.apply_report(task_id="T07", status="running", round_number=1,
                                     reporter=WORKER, note="second")
        self.assertEqual(second["notify"]["state"], "duplicate")
        self.assertEqual(len(self.queue()), 1, "the same taskId+round never queues twice")
        third = fleetd.apply_report(task_id="T07", status="verifying", round_number=2,
                                    reporter=WORKER)
        self.assertEqual(third["notify"]["state"], "sent")
        self.assertEqual(len(self.queue()), 2)

    def test_host_turn_end_wake_claims_the_key_first(self):
        self.seed_state([self.card()])
        os.makedirs(fleetd.HOME, exist_ok=True)
        with open(fleetd.wake_ledger_path(), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": "T07:1", "state": "sent",
                                     "via": "turn-end"}) + "\n")
        result = fleetd.apply_report(task_id="T07", status="running", round_number=1,
                                     reporter=WORKER)
        self.assertEqual(result["notify"]["state"], "duplicate")
        self.assertEqual(self.queue(), [], "the host already woke the commander for this round")

    def test_parse_path_queues_a_wake_and_replay_is_silent(self):
        self.seed_state([self.card(workerSessionId=WORKER)])
        self.make_session_dir(WORKER)
        report = {
            "taskId": "T03", "title": "解析汇报", "status": "passed", "round": 1,
            "workerSessionId": WORKER,
            "conclusion": "", "nextStep": "", "acceptance": {"passed": 2, "failed": 0},
        }
        # A non-commander session forwards a block naming the real worker.
        event = {"sessionId": "session-reporter-1", "timeMs": 1767225600000,
                 "seq": 1, "reports": [report]}
        result = fleetd.apply_report_events([event])
        self.assertTrue(result["written"])
        self.assertEqual(result["notified"], 1)
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.queue()[0]["id"], "fleet-report-t03-r1")
        # Replaying the same event (offsets lost / --all) must not queue again.
        again = fleetd.apply_report_events([event])
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.ledger("T03:1")["state"], "sent")

    def test_commander_authored_block_does_not_wake_the_commander(self):
        self.seed_state([self.card(workerSessionId=WORKER)])
        self.make_session_dir(WORKER)
        report = {
            "taskId": "T04", "title": "主对话自述", "status": "passed", "round": 1,
            "workerSessionId": WORKER,
            "conclusion": "", "nextStep": "", "acceptance": {"passed": 1, "failed": 0},
        }
        event = {"sessionId": COMMANDER, "timeMs": 1767225600000,
                 "seq": 1, "reports": [report]}
        result = fleetd.apply_report_events([event])
        self.assertTrue(result["written"])
        self.assertEqual(result["notified"], 0)
        self.assertEqual(self.queue(), [], "waking the commander about its own block is noise")

    def test_unwritable_queue_keeps_the_card_and_dead_letters_the_notice(self):
        self.seed_state([self.card(id="T05")])
        # A directory at the queue path makes every append fail (host/disk down).
        os.makedirs(fleetd.relay_queue_path(), exist_ok=True)
        last = None
        for index in range(fleetd.MAX_NOTIFY_ATTEMPTS + 2):
            last = fleetd.apply_report(task_id="T05", status="verifying", round_number=1,
                                       reporter=WORKER, note="attempt %d" % index)
            if last["notify"]["state"] == "dead":
                break
        self.assertEqual(last["notify"]["state"], "dead",
                         "the notice must stop retrying after the cap")
        state = self.read_state()
        card = [task for task in state["tasks"] if task.get("id") == "T05"]
        self.assertEqual(len(card), 1, "the task card itself is durable, not lost")
        self.assertEqual(card[0]["status"], "verifying")
        self.assertEqual(self.ledger("T05:1")["state"], "dead")
        dead = self.read_jsonl(fleetd.relay_dead_path())
        self.assertEqual(len(dead), 1)
        self.assertEqual(dead[0]["key"], "T05:1")
        self.assertIn("relay queue write failed", dead[0]["reason"])
        self.assertTrue(os.path.isdir(fleetd.relay_queue_path()),
                        "the unwritable queue path is untouched (nothing was written)")


if __name__ == "__main__":
    unittest.main()
