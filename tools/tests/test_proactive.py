"""Unit tests for proactive reporting R2-R5 (blocked / digest / reminders).

Run:  python -m pytest tools/tests/test_proactive.py -q

The tests build real multi-frame zstd session logs so the same `session_turn_state`
walker the sidecar uses decides "stalled" vs "completed"; nothing is mocked at
the log layer. All writes stay inside a TemporaryDirectory.
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import zstandard as zstd

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

NOW = datetime.datetime(2026, 11, 30, 10, 30, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
COMMANDER = "session-commander"
WORKER = "session-w1"


def turn_start(time_ms):
    return {"type": "turn/start", "seq": 1, "time": time_ms, "data": {"turn": 1}}


def assistant(time_ms, text="干活中"):
    return {
        "type": "assistant/message", "seq": 5, "time": time_ms,
        "data": {"message": {"content": [{"type": "text", "text": text}]}},
    }


def turn_end(time_ms):
    return {"type": "turn/end", "seq": 10, "time": time_ms, "data": {"turn": 1}}


def task(task_id="T01", status="running", worker=WORKER, **extra):
    base = {
        "id": task_id,
        "title": "任务 " + task_id,
        "workspace": "",
        "workerSessionId": worker,
        "status": status,
        "acceptance": {"passed": 0, "failed": 0},
        "round": 1,
        "reporterSessionId": COMMANDER,
        "source": "fleetd-report",
        "reportedAt": "2026-11-30T10:00:00+08:00",
        "updatedAt": "2026-11-30T10:00:00+08:00",
    }
    base.update(extra)
    return base


class ProactiveTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._saved = (fleetd.HOME, fleetd.SESSIONS)
        fleetd.HOME = str(self.root / "fleetcord")
        fleetd.SESSIONS = str(self.root / "sessions")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)
        self.addCleanup(self._restore)

    def _restore(self):
        fleetd.HOME, fleetd.SESSIONS = self._saved

    @staticmethod
    def ms(stamp):
        return int(stamp.timestamp() * 1000)

    def write_state(self, tasks, commander=COMMANDER):
        with open(fleetd.state_path(), "w", encoding="utf-8") as handle:
            json.dump({
                "version": 2, "commanderSessionId": commander, "briefings": {},
                "tasks": tasks, "hiddenSessions": [], "updatedAt": fleetd.iso_now(),
            }, handle, ensure_ascii=False, indent=2)

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def write_session(self, events):
        path = os.path.join(fleetd.SESSIONS, "--test--", WORKER, "session.v4.jsonl.zstd")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            for event in events:
                payload = json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n"
                handle.write(zstd.ZstdCompressor().compress(payload))
        return path

    def read_jsonl(self, path):
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def queue(self):
        return self.read_jsonl(fleetd.relay_queue_path())

    def patrol(self, **overrides):
        values = {"json": False, "minutes": None, "task": None, "no_notify": False,
                  "dry_run": False}
        values.update(overrides)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_patrol(argparse.Namespace(**values))
        return code, out.getvalue(), err.getvalue()

    def digest(self, **overrides):
        values = {"json": True, "since": None, "minutes": None, "task": None}
        values.update(overrides)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_digest(argparse.Namespace(**values))
        return code, out.getvalue(), err.getvalue()


class PendingSummaryTests(ProactiveTestBase):
    def test_last_line_per_key_wins_and_resolved_removes(self):
        fleetd.append_pending_summary({"key": "turn-end:T01:1", "kind": "turn-end",
                                       "taskId": "T01", "round": 1, "state": "open",
                                       "reason": "card-terminal", "at": "2026-11-30T10:00:00+08:00"})
        fleetd.append_pending_summary({"key": "turn-end:T01:1", "kind": "turn-end",
                                       "taskId": "T01", "round": 1, "state": "open",
                                       "reason": "still-open", "at": "2026-11-30T10:01:00+08:00"})
        self.assertEqual(len(fleetd.read_pending_summary()), 1)
        self.assertEqual(fleetd.read_pending_summary()[0]["reason"], "still-open")
        resolved = fleetd.resolve_pending_summary(task_id="T01", kinds=("turn-end",))
        self.assertEqual(resolved, ["turn-end:T01:1"])
        self.assertEqual(fleetd.read_pending_summary(), [])

    def test_summary_survives_a_torn_line(self):
        path = fleetd.pending_summary_path()
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("{not json\n")
            handle.write(json.dumps({"key": "block:T02:1", "kind": "block",
                                     "taskId": "T02", "round": 1, "state": "open",
                                     "reason": "no-activity"}) + "\n")
        self.assertEqual([item["key"] for item in fleetd.read_pending_summary()],
                         ["block:T02:1"])


class BlockedDetectionTests(ProactiveTestBase):
    def test_stalled_running_worker_is_blocked_with_last_activity(self):
        self.write_state([task()])
        self.write_session([turn_start(self.ms(NOW) - 20 * 60_000),
                            assistant(self.ms(NOW) - 15 * 60_000)])
        blocked, skipped, stats = fleetd.detect_blocked_tasks(
            self.read_state()["tasks"], commander=COMMANDER, threshold_minutes=10, now=NOW)
        self.assertEqual(len(blocked), 1)
        entry = blocked[0]
        self.assertEqual(entry["taskId"], "T01")
        self.assertEqual(entry["reason"], "no-activity")
        self.assertEqual(entry["lastActivityAt"], "2026-11-30T02:15:00.000Z")
        self.assertEqual(entry["status"], "running")
        self.assertEqual(stats["blocked"], 1)

    def test_a_completed_turn_is_not_a_stall(self):
        self.write_state([task()])
        self.write_session([turn_start(self.ms(NOW) - 20 * 60_000),
                            assistant(self.ms(NOW) - 15 * 60_000),
                            turn_end(self.ms(NOW) - 14 * 60_000)])
        blocked, skipped, stats = fleetd.detect_blocked_tasks(
            self.read_state()["tasks"], commander=COMMANDER, threshold_minutes=10, now=NOW)
        self.assertEqual(blocked, [])
        self.assertEqual(stats["ended"], 1)
        self.assertIn("completion path", skipped[0]["reason"])

    def test_explicit_blocked_needs_no_log(self):
        self.write_state([task(status="blocked", worker="session-missing")])
        blocked, _skipped, _stats = fleetd.detect_blocked_tasks(
            self.read_state()["tasks"], commander=COMMANDER, now=NOW)
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["reason"], "explicit-blocked")

    def test_patrol_queues_a_block_notice_with_reason_and_time(self):
        self.write_state([task()])
        self.write_session([turn_start(self.ms(NOW) - 20 * 60_000),
                            assistant(self.ms(NOW) - 15 * 60_000)])
        code, out, err = self.patrol(json=True, minutes=10)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(len(payload["blocked"]), 1)
        self.assertEqual(payload["blockNotified"][0]["state"], "sent", payload)
        queued = self.queue()
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["source"], "fleet-block")
        self.assertIn("T01", queued[0]["text"])
        self.assertIn("no-activity", queued[0]["text"])
        self.assertIn("2026-11-30T02:15:00.000Z", queued[0]["text"])
        ledger = self.read_jsonl(fleetd.block_notify_path())
        self.assertEqual(ledger[-1]["state"], "sent")
        # A second pass does not queue the same stall again.
        self.patrol(json=True, minutes=10)
        self.assertEqual(len(self.queue()), 1)

    def test_patrol_dry_run_writes_no_ledger_and_no_relay(self):
        self.write_state([task()])
        self.write_session([turn_start(self.ms(NOW) - 20 * 60_000),
                            assistant(self.ms(NOW) - 15 * 60_000)])
        code, out, err = self.patrol(json=True, dry_run=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dryRun"])
        self.assertEqual(len(payload["blocked"]), 1)
        self.assertEqual(self.queue(), [], "dry-run must never touch the relay queue")
        self.assertFalse(os.path.exists(fleetd.block_notify_path()),
                         "dry-run must not write the production block ledger")
        self.assertFalse(os.path.exists(fleetd.pending_summary_path()),
                         "dry-run must not write the production pending summary")
        self.assertFalse(os.path.exists(fleetd.reminder_ledger_path()))
        code, out, err = self.patrol(json=False, dry_run=True)
        self.assertEqual(code, 0, err)
        self.assertIn("[dry-run]", out)

    def test_delivered_blocked_report_suppresses_a_duplicate_block(self):
        entry = {"taskId": "T01", "round": 1, "status": "blocked",
                 "workerSessionId": WORKER, "reason": "no-activity",
                 "lastActivityAt": "2026-11-30T10:15:00+08:00", "detectedAt": fleetd.iso_now()}
        fleetd.append_notify_entry(fleetd.notify_ledger_path(), {
            "key": "T01:1", "taskId": "T01", "round": 1, "state": "sent",
            "via": "report", "status": "blocked", "at": "2026-11-30T10:16:00+08:00",
        })
        result = fleetd.notify_blocked(entry, COMMANDER)
        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(self.queue(), [])

    def test_a_normal_running_report_does_not_hide_a_later_stall(self):
        entry = {"taskId": "T02", "round": 1, "status": "running",
                 "workerSessionId": WORKER, "reason": "no-activity",
                 "lastActivityAt": "2026-11-30T10:15:00+08:00", "detectedAt": fleetd.iso_now()}
        fleetd.append_notify_entry(fleetd.notify_ledger_path(), {
            "key": "T02:1", "taskId": "T02", "round": 1, "state": "sent",
            "via": "report", "status": "running", "at": "2026-11-30T10:16:00+08:00",
        })
        result = fleetd.notify_blocked(entry, COMMANDER)
        self.assertEqual(result["state"], "sent", "a start-of-work report does not report a stall")


class DigestTests(ProactiveTestBase):
    def test_digest_lists_completed_failed_blocked_and_produced_since(self):
        self.write_state([
            task("T01", status="passed", updatedAt="2026-11-30T10:05:00+08:00"),
            task("T02", status="blocked", updatedAt="2026-11-30T10:06:00+08:00"),
            task("T03", status="verifying", updatedAt="2026-11-30T09:00:00+08:00",
                 note="旧产出"),
            task("T04", status="verifying", updatedAt="2026-11-30T10:07:00+08:00",
                 note="新产出", evidence=[{"path": "D:/e.txt"}]),
        ])
        payload = fleetd.collect_digest(
            self.read_state(), "2026-11-30T10:00:00+08:00", now=NOW)
        self.assertEqual([item["taskId"] for item in payload["completed"]], ["T01"])
        self.assertEqual([item["taskId"] for item in payload["blocked"]], ["T02"])
        self.assertEqual([item["taskId"] for item in payload["produced"]], ["T04"])
        self.assertEqual(payload["produced"][0]["evidenceCount"], 1)
        self.assertNotIn("T03", [item["taskId"] for item in payload["produced"]])

    def test_digest_command_and_since_filter(self):
        self.write_state([task("T01", status="passed",
                               updatedAt="2026-11-30T10:05:00+08:00")])
        code, out, err = self.digest(since="2026-11-30T10:00:00+08:00")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["since"], "2026-11-30T10:00:00+08:00")
        self.assertEqual(payload["counts"]["completed"], 1)
        code, out, err = self.digest(since="2026-11-30T10:10:00+08:00")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["counts"]["total"], 0, "--since must hide older changes")
        code, out, err = self.digest(json=False, since="2026-11-30T10:00:00+08:00")
        self.assertEqual(code, 0, err)
        self.assertIn("完成 1", out)
        self.assertIn("T01", out)

    def test_default_since_prefers_the_digest_cursor(self):
        fleetd.write_digest_cursor({"lastRunAt": "2026-11-30T10:20:00+08:00"})
        since, source = fleetd.resolve_digest_since(None)
        self.assertEqual(source, "cursor")
        self.assertEqual(since.isoformat(timespec="seconds"), "2026-11-30T10:20:00+08:00")

    def test_digest_includes_open_pending_summary_items(self):
        self.write_state([])
        fleetd.append_pending_summary({
            "key": "turn-end:T09:1", "kind": "turn-end", "taskId": "T09", "round": 1,
            "state": "open", "reason": "card-terminal",
            "at": "2026-11-30T10:05:00+08:00",
        })
        payload = fleetd.collect_digest(
            self.read_state(), "2026-11-30T10:00:00+08:00", now=NOW)
        self.assertEqual(payload["counts"]["pending"], 1)
        self.assertEqual(payload["pending"][0]["taskId"], "T09")

    def test_digest_surfaces_a_turn_end_with_no_card_write(self):
        # The worker finished, the host delivered the wake, but the card still
        # says running: digest must still report the completion.
        self.write_state([task("T08", status="running",
                               updatedAt="2026-11-30T09:00:00+08:00")])
        fleetd.append_notify_entry(fleetd.wake_ledger_path(), {
            "key": "T08:1", "taskId": "T08", "round": 1, "workerSessionId": WORKER,
            "via": "turn-end", "state": "sent", "at": "2026-11-30T10:05:00+08:00",
        })
        payload = fleetd.collect_digest(
            self.read_state(), "2026-11-30T10:00:00+08:00", now=NOW)
        self.assertEqual([item["taskId"] for item in payload["completed"]], ["T08"])
        self.assertEqual(payload["completed"][0]["source"], "turn-end")
        self.assertEqual(payload["completed"][0]["status"], "awaiting-acceptance")


class UnreportedReminderTests(ProactiveTestBase):
    def test_unreported_after_threshold_is_reminded_and_pinned(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        items = fleetd.compute_unreported(self.read_state()["tasks"], minutes=10, now=NOW)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["taskId"], "T01")
        results = fleetd.remind_unreported(items, COMMANDER)
        self.assertEqual(results[0]["state"], "sent")
        queued = self.queue()
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["source"], "fleet-reminder")
        self.assertIn("T01", queued[0]["text"])
        self.assertIn("未汇报", queued[0]["text"])
        pending = fleetd.read_pending_summary()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "unreported")
        self.assertEqual(pending[0]["taskId"], "T01")
        # One terminal ledger line per reminder key (no pending+sent pair), so
        # the operator cannot mistake the success record for a duplicate write.
        self.assertEqual(len(self.read_jsonl(fleetd.reminder_ledger_path())), 1)
        # One reminder per task state, not one per watch cycle.
        fleetd.remind_unreported(items, COMMANDER)
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(len(self.read_jsonl(fleetd.reminder_ledger_path())), 1)

    def test_a_delivered_report_marks_the_card_as_reported(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        fleetd.append_notify_entry(fleetd.notify_ledger_path(), {
            "key": "T01:1", "taskId": "T01", "round": 1, "state": "sent",
            "via": "report", "at": "2026-11-30T10:16:00+08:00",
        })
        self.assertEqual(fleetd.compute_unreported(
            self.read_state()["tasks"], minutes=10, now=NOW), [])

    def test_terminal_or_archived_cards_are_not_reminded(self):
        self.write_state([
            task("T01", status="passed", updatedAt="2026-11-30T10:15:00+08:00"),
            task("T02", status="failed", updatedAt="2026-11-30T10:15:00+08:00"),
            task("T03", status="paused", updatedAt="2026-11-30T10:15:00+08:00"),
            task("T04", status="verifying", updatedAt="2026-11-30T10:15:00+08:00",
                 archivedAt="2026-11-30T10:20:00+08:00"),
            task("T05", status="verifying", updatedAt="2026-11-30T10:15:00+08:00"),
        ])
        items = fleetd.compute_unreported(self.read_state()["tasks"], minutes=10, now=NOW)
        self.assertEqual([item["taskId"] for item in items], ["T05"])

    def test_reminder_revalidation_drops_a_card_that_became_terminal(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        item = fleetd.compute_unreported(
            self.read_state()["tasks"], minutes=10, now=NOW)[0]
        # Simulate the operator accepting the card after the reminder was prepared.
        state = self.read_state()
        state["tasks"][0]["status"] = "passed"
        result = fleetd.remind_unreported([item], COMMANDER, state=state)
        self.assertEqual(result[0]["state"], "resolved")
        self.assertEqual(self.queue(), [], "a terminal card must not be woken")
        ledger = self.read_jsonl(fleetd.reminder_ledger_path())
        self.assertEqual(ledger, [], "nothing was sent, so there is nothing to resolve")

    def test_stale_sent_reminder_is_resolved_when_card_is_terminal(self):
        self.write_state([task("T01", status="passed",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        fleetd.append_notify_entry(fleetd.reminder_ledger_path(), {
            "key": "REMINDER:T01:1", "taskId": "T01", "round": 1,
            "state": "sent", "via": "reminder", "at": "2026-11-30T10:20:00+08:00",
        })
        fleetd.append_pending_summary({
            "key": "unreported:T01:1", "kind": "unreported", "taskId": "T01",
            "round": 1, "state": "open", "reason": "verifying 已 20 分钟",
        })
        resolved = fleetd.resolve_stale_reminders(self.read_state())
        self.assertEqual(resolved, ["REMINDER:T01:1"])
        ledger = fleetd.read_notify_entries(fleetd.reminder_ledger_path())
        self.assertEqual(ledger["REMINDER:T01:1"]["state"], "resolved")
        self.assertEqual(fleetd.read_pending_summary(), [])

    def test_one_unresolved_reminder_per_card_and_round(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        first = {"taskId": "T01", "round": 1, "status": "verifying",
                 "kind": "verifying", "ageMinutes": 15, "reason": "verifying 已 15 分钟",
                 "lastActivityAt": "2026-11-30T10:15:00+08:00"}
        second = dict(first, ageMinutes=20, reason="verifying 已 20 分钟",
                      lastActivityAt="2026-11-30T10:20:00+08:00")
        self.assertEqual(fleetd.remind_unreported([first], COMMANDER)[0]["state"], "sent")
        self.assertEqual(fleetd.remind_unreported([second], COMMANDER), [],
                         "the same card+round already has an unresolved reminder")
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(len(fleetd.read_notify_entries(fleetd.reminder_ledger_path())), 1)

    def test_unreported_threshold_is_configurable(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:25:00+08:00")])
        self.assertEqual(len(fleetd.compute_unreported(
            self.read_state()["tasks"], minutes=10, now=NOW)), 0)
        self.assertEqual(len(fleetd.compute_unreported(
            self.read_state()["tasks"], minutes=2, now=NOW)), 1)

    def test_failed_queue_write_is_retried_and_then_sent(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        items = fleetd.compute_unreported(self.read_state()["tasks"], minutes=10, now=NOW)
        real = fleetd.enqueue_relay_notice
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("queue down")
            return real(*args, **kwargs)

        with mock.patch.object(fleetd, "enqueue_relay_notice", side_effect=flaky):
            first = fleetd.remind_unreported(items, COMMANDER)
            self.assertEqual(first[0]["state"], "pending", first)
            second = fleetd.remind_unreported(items, COMMANDER)
        self.assertEqual(second[0]["state"], "sent", second)
        key = fleetd.reminder_key(items[0])
        entry = fleetd.read_notify_entries(fleetd.reminder_ledger_path())[key]
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["attempts"], 2)
        self.assertEqual(len(self.queue()), 1, "the retry delivered exactly one line")

    def test_pending_reminder_dead_letters_after_max_attempts(self):
        self.write_state([task("T01", status="verifying",
                               updatedAt="2026-11-30T10:15:00+08:00")])
        items = fleetd.compute_unreported(self.read_state()["tasks"], minutes=10, now=NOW)
        key = fleetd.reminder_key(items[0])
        fleetd.append_notify_entry(fleetd.reminder_ledger_path(), {
            "key": key, "taskId": "T01", "round": 1,
            "messageId": "fleet-reminder-t01-1", "sessionId": COMMANDER,
            "via": "reminder", "attempts": fleetd.MAX_NOTIFY_ATTEMPTS,
            "state": "pending", "at": "2026-11-30T10:20:00+08:00",
            "error": "queue down",
        })
        result = fleetd.remind_unreported(items, COMMANDER)
        self.assertEqual(result[0]["state"], "dead", result)
        entry = fleetd.read_notify_entries(fleetd.reminder_ledger_path())[key]
        self.assertEqual(entry["state"], "dead")
        dead = self.read_jsonl(fleetd.relay_dead_path())
        self.assertEqual(dead[-1]["key"], key)
        summary = fleetd.read_pending_summary()
        self.assertTrue(any(item.get("state") == "dead" for item in summary), summary)
        self.assertEqual(self.queue(), [], "a dead reminder is not queued again")


if __name__ == "__main__":
    unittest.main()
