"""Unit tests for `fleetd sweep` (turn/end + non-terminal card -> acceptance list).

Run:  python -m pytest tools/tests -q

The sweep is offline by design: it reads `state.json` plus the durable session
logs (`session.v4.jsonl.zstd`) and never needs the DSH host. These tests build
real multi-frame zstd logs so the frame walker is exercised, not mocked.
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

import zstandard as zstd

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

NOW = "2026-11-30T10:00:00+08:00"
EVENT_MS = 1796028365227


def turn_end(seq=10, time_ms=EVENT_MS):
    return {"type": "turn/end", "seq": seq, "time": time_ms, "data": {"turn": 1, "reason": "end"}}


def turn_start(seq=1, time_ms=EVENT_MS - 60000):
    return {"type": "turn/start", "seq": seq, "time": time_ms, "data": {"turn": 1}}


def assistant(seq=5, time_ms=EVENT_MS - 30000, text="做完了"):
    return {
        "type": "assistant/message",
        "seq": seq,
        "time": time_ms,
        "data": {"message": {"content": [{"type": "text", "text": text}]}},
    }


def task(task_id="T01", status="running", worker="session-w1", **extra):
    base = {
        "id": task_id,
        "title": "任务 " + task_id,
        "workspace": "",
        "workerSessionId": worker,
        "status": status,
        "acceptance": {"passed": 0, "failed": 0},
        "round": 1,
        "reporterSessionId": "session-commander",
        "source": "fleetd-report",
        "reportedAt": NOW,
        "updatedAt": NOW,
    }
    base.update(extra)
    return base


class SweepTestBase(unittest.TestCase):
    def setUp(self):
        self._saved = (fleetd.HOME, fleetd.SESSIONS)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        fleetd.HOME = os.path.join(self._tmp.name, "dsh-fleet")
        fleetd.SESSIONS = os.path.join(self._tmp.name, "sessions")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)
        self.addCleanup(self._restore)

    def _restore(self):
        fleetd.HOME, fleetd.SESSIONS = self._saved

    def session_path(self, session_id, workspace="--test--"):
        return os.path.join(fleetd.SESSIONS, workspace, session_id, "session.v4.jsonl.zstd")

    @staticmethod
    def frame(item):
        payload = json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n"
        return zstd.ZstdCompressor().compress(payload)

    def write_session(self, session_id, events, raw_tail=b""):
        path = self.session_path(session_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            for event in events:
                handle.write(self.frame(event))
            handle.write(raw_tail)
        return path

    def write_state(self, tasks, commander="session-commander"):
        with open(fleetd.state_path(), "w", encoding="utf-8") as handle:
            json.dump({
                "version": 2,
                "commanderSessionId": commander,
                "briefings": {},
                "tasks": tasks,
                "hiddenSessions": [],
                "updatedAt": NOW,
            }, handle, ensure_ascii=False, indent=2)

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def sweep(self, **overrides):
        values = {"json": False, "apply": False, "task": None, "session": None}
        values.update(overrides)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_sweep(argparse.Namespace(**values))
        return code, out.getvalue(), err.getvalue()

    def sweep_json(self, **overrides):
        code, out, err = self.sweep(json=True, **overrides)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class SessionTurnStateTests(SweepTestBase):
    def test_multi_frame_log_detects_ended_turn(self):
        path = self.write_session("session-w1", [turn_start(), assistant(), turn_end()])
        summary = fleetd.session_turn_state(path)
        self.assertEqual(summary["turn"], "ended")
        self.assertEqual(summary["lastType"], "turn/end")
        self.assertEqual(summary["events"], 3)
        self.assertEqual(summary["lastTimeMs"], EVENT_MS)
        self.assertEqual(summary["turnEndMs"], EVENT_MS)
        self.assertIsNone(summary["error"])

    def test_turn_end_time_is_not_moved_by_a_later_log_event(self):
        # The silence net must compare card writes to the actual turn/end, not
        # to a later message/tool event that shares the log's newest time.
        later = EVENT_MS + 5000
        path = self.write_session("session-w1", [turn_start(), turn_end(),
                                                 assistant(seq=11, time_ms=later)])
        summary = fleetd.session_turn_state(path)
        self.assertEqual(summary["turn"], "ended")
        self.assertEqual(summary["lastTimeMs"], later)
        self.assertEqual(summary["turnEndMs"], EVENT_MS)

    def test_a_new_turn_start_means_the_worker_is_still_running(self):
        path = self.write_session("session-w1", [turn_start(), turn_end(seq=10), turn_start(seq=11)])
        self.assertEqual(fleetd.session_turn_state(path)["turn"], "running")

    def test_no_turn_boundary_is_unknown(self):
        path = self.write_session("session-w1", [assistant()])
        summary = fleetd.session_turn_state(path)
        self.assertEqual(summary["turn"], "unknown")
        self.assertIsNone(summary["error"])

    def test_corrupt_log_is_an_error_not_a_crash(self):
        path = self.session_path("session-bad")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"this is not zstd")
        summary = fleetd.session_turn_state(path)
        self.assertIsNotNone(summary["error"])
        self.assertIn("zstd", summary["error"])

    def test_missing_log_is_an_error(self):
        summary = fleetd.session_turn_state(self.session_path("session-absent"))
        self.assertIsNotNone(summary["error"])
        self.assertIn("unreadable", summary["error"])

    def test_truncated_trailing_frame_is_tolerated(self):
        # A writer mid-append leaves a truncated frame: committed frames still
        # decide the turn state, so a half-written tail never hides a finished
        # worker (and never invents a turn boundary).
        path = self.write_session("session-w1", [turn_start(), turn_end()],
                                  raw_tail=b"\x28\xb5\x2f\xfd\x00\x00")
        summary = fleetd.session_turn_state(path)
        self.assertEqual(summary["turn"], "ended", "committed frames still count")
        self.assertEqual(summary["events"], 2)
        self.assertIsNone(summary["error"])


class SweepListingTests(SweepTestBase):
    def test_lists_a_running_card_whose_worker_ended_its_turn(self):
        self.write_state([task()])
        self.write_session("session-w1", [turn_start(), assistant(), turn_end()])
        payload = self.sweep_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        self.assertEqual(candidate["taskId"], "T01")
        self.assertEqual(candidate["status"], "running")
        self.assertEqual(candidate["round"], 1)
        self.assertEqual(candidate["workerSessionId"], "session-w1")
        self.assertEqual(candidate["lastEvent"], "turn/end")
        self.assertTrue(candidate["apply"])
        self.assertIn("verifying", candidate["suggestedAction"])
        self.assertIsNotNone(candidate["lastActivityAt"])

    def test_terminal_cards_and_active_workers_are_not_listed(self):
        self.write_state([
            task("T02", status="passed", worker="session-w2"),
            task("T03", status="running", worker="session-w3"),
        ])
        self.write_session("session-w2", [turn_start(), turn_end()])
        self.write_session("session-w3", [turn_start(), assistant()])
        payload = self.sweep_json()
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["stats"]["stillRunning"], 1)

    def test_missing_and_corrupt_logs_are_skipped_with_a_reason(self):
        self.write_state([
            task("T04", status="running", worker="session-missing"),
            task("T05", status="running", worker="session-bad"),
        ])
        path = self.session_path("session-bad")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"not zstd")
        code, out, err = self.sweep()
        self.assertEqual(code, 0, err)
        self.assertIn("skipped 2 card(s)", out)
        self.assertIn("session log not found", out)
        self.assertIn("zstd", out)
        payload = self.sweep_json()
        self.assertEqual(payload["candidates"], [])
        reasons = {entry["taskId"]: entry["reason"] for entry in payload["skipped"]}
        self.assertIn("not found", reasons["T04"])
        self.assertIn("zstd", reasons["T05"])

    def test_text_table_has_the_required_columns(self):
        self.write_state([task()])
        self.write_session("session-w1", [turn_end()])
        code, out, err = self.sweep()
        self.assertEqual(code, 0, err)
        header = out.splitlines()[1]
        for column in ("TASK", "STATUS", "ROUND", "WORKER SESSION", "LAST ACTIVITY", "SUGGESTED ACTION"):
            self.assertIn(column, header)
        self.assertIn("T01", out)
        self.assertIn("session-w1", out)

    def test_task_and_session_filters(self):
        self.write_state([
            task("T06", status="running", worker="session-w6"),
            task("T07", status="running", worker="session-w7"),
        ])
        self.write_session("session-w6", [turn_end()])
        self.write_session("session-w7", [turn_end()])
        only_task = self.sweep_json(task=["T06"])
        self.assertEqual([item["taskId"] for item in only_task["candidates"]], ["T06"])
        only_session = self.sweep_json(session="session-w7")
        self.assertEqual([item["taskId"] for item in only_session["candidates"]], ["T07"])

    def test_commander_bound_as_worker_is_reported_not_listed(self):
        self.write_state([task("T08", status="running", worker="session-commander")])
        payload = self.sweep_json()
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["skipped"][0]["taskId"], "T08")
        self.assertIn("commander", payload["skipped"][0]["reason"])

    def test_empty_state_is_not_an_error(self):
        code, out, err = self.sweep()
        self.assertEqual(code, 0, err)
        self.assertIn("no card is waiting for acceptance", out)


class SweepApplyTests(SweepTestBase):
    def test_apply_marks_verifying_with_the_agreed_note_only(self):
        self.write_state([
            task("T10", status="running", worker="session-w10"),
            task("T11", status="rework", worker="session-w11"),
        ])
        self.write_session("session-w10", [turn_end()])
        self.write_session("session-w11", [turn_end()])
        payload = self.sweep_json(apply=True)
        self.assertEqual({item["taskId"] for item in payload["applied"]}, {"T10", "T11"})
        state = self.read_state()
        by_id = {item["id"]: item for item in state["tasks"]}
        for task_id in ("T10", "T11"):
            self.assertEqual(by_id[task_id]["status"], "verifying")
            self.assertEqual(by_id[task_id]["note"], fleetd.SWEEP_NOTE)
            self.assertEqual(by_id[task_id]["note"], "worker 已结束，待验收")
            self.assertIn("noteAt", by_id[task_id])
            self.assertNotIn(by_id[task_id]["status"], ("passed", "failed"))
        # The sweep never judges acceptance: no card is passed/failed by it.
        self.assertFalse(any(item["status"] in ("passed", "failed") for item in state["tasks"]))

    def test_apply_leaves_verifying_and_needs_decision_untouched(self):
        self.write_state([
            task("T12", status="verifying", worker="session-w12", note="old verifying note"),
            task("T13", status="needs_decision", worker="session-w13"),
        ])
        self.write_session("session-w12", [turn_end()])
        self.write_session("session-w13", [turn_end()])
        payload = self.sweep_json(apply=True)
        self.assertEqual(payload["applied"], [])
        state = self.read_state()
        by_id = {item["id"]: item for item in state["tasks"]}
        self.assertEqual(by_id["T12"]["status"], "verifying")
        self.assertEqual(by_id["T12"]["note"], "old verifying note")
        self.assertEqual(by_id["T13"]["status"], "needs_decision")
        self.assertEqual({item["taskId"] for item in payload["unchanged"]}, {"T12", "T13"})

    def test_apply_is_idempotent(self):
        self.write_state([task("T14", status="running", worker="session-w14")])
        self.write_session("session-w14", [turn_end()])
        first = self.sweep_json(apply=True)
        self.assertEqual(len(first["applied"]), 1)
        second = self.sweep_json(apply=True)
        self.assertEqual(second["applied"], [], "a verifying card is not rewritten")

    def test_apply_without_candidates_writes_nothing(self):
        self.write_state([task("T15", status="passed", worker="session-w15")])
        self.write_session("session-w15", [turn_end()])
        before = pathlib.Path(fleetd.state_path()).read_text(encoding="utf-8")
        payload = self.sweep_json(apply=True)
        self.assertEqual(payload["applied"], [])
        self.assertEqual(pathlib.Path(fleetd.state_path()).read_text(encoding="utf-8"), before)


class SweepStalledTests(SweepTestBase):
    """T369: `sweep --apply` writes the stalled mark and tells the lead once.

    A worker that is still mid-turn (no `turn/end`) but silent past the threshold
    is a stall; a `turn/end` card stays with the silent-worker net.
    """

    def seed_session(self, session_id, minutes_ago, last="assistant/message"):
        now_ms = int(time.time() * 1000)
        self.write_session(session_id, [
            {"type": "turn/start", "seq": 1,
             "time": now_ms - int((minutes_ago + 5) * 60000)},
            {"type": last, "seq": 2,
             "time": now_ms - int(minutes_ago * 60000)},
        ])

    def seed_stalled(self, task_id="T30", session_id="session-w30", minutes_ago=12,
                     last="assistant/message"):
        self.write_state([task(task_id, status="running", worker=session_id)])
        self.seed_session(session_id, minutes_ago, last)
        return session_id

    def queued(self, source=None):
        path = fleetd.relay_queue_path()
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            entries = [json.loads(line) for line in handle if line.strip()]
        return [entry for entry in entries
                if source is None or entry.get("source") == source]

    def test_apply_marks_the_card_and_notifies_once(self):
        session_id = self.seed_stalled()
        payload = self.sweep_json(apply=True)
        self.assertEqual([item["taskId"] for item in payload["stalled"]["detected"]],
                         ["T30"])
        self.assertEqual([item["taskId"] for item in payload["stalled"]["notified"]],
                         ["T30"])
        queued = self.queued("fleet-stalled")
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["sessionId"], "session-commander")
        self.assertIn("T30", queued[0]["text"])
        self.assertIn("停摆", queued[0]["text"])

        card = self.read_state()["tasks"][0]
        self.assertEqual(card["status"], "running",
                         "the card keeps its status: stalled is a field, not a status")
        self.assertEqual(card["stalledAt"],
                         payload["stalled"]["detected"][0]["stalledAt"])
        self.assertIn("assistant/message", card["stalledReason"])
        self.assertEqual(card["stalledNotifyKey"],
                         payload["stalled"]["notified"][0]["key"])
        self.assertEqual(card["workerSessionId"], session_id)

        # A repeated sweep over the same epoch must not send a second notice.
        second = self.sweep_json(apply=True)
        self.assertEqual(second["stalled"]["notified"], [])
        self.assertEqual(len(self.queued("fleet-stalled")), 1)

    def test_plain_sweep_reports_a_stall_without_writing_state(self):
        self.seed_stalled()
        before = pathlib.Path(fleetd.state_path()).read_text(encoding="utf-8")
        payload = self.sweep_json()
        self.assertEqual([item["taskId"] for item in payload["stalled"]["detected"]],
                         ["T30"])
        self.assertEqual(payload["stalled"]["notified"], [])
        self.assertEqual(pathlib.Path(fleetd.state_path()).read_text(encoding="utf-8"),
                         before, "a listing sweep is read-only")
        self.assertEqual(self.queued(), [])

    def test_a_new_event_clears_the_mark_without_a_new_notice(self):
        self.seed_stalled()
        self.sweep_json(apply=True)
        # The worker resumed: append a fresh tool/call frame to the same log.
        path = self.session_path("session-w30")
        with open(path, "ab") as handle:
            handle.write(self.frame({
                "type": "tool/call", "seq": 3, "time": int(time.time() * 1000)}))
        payload = self.sweep_json(apply=True)
        self.assertEqual(payload["stalled"]["detected"], [])
        self.assertEqual(payload["stalled"]["cleared"], ["T30"])
        card = self.read_state()["tasks"][0]
        self.assertNotIn("stalledAt", card)
        self.assertNotIn("stalledReason", card)
        self.assertEqual(card["status"], "running")
        self.assertEqual(len(self.queued("fleet-stalled")), 1,
                         "recovery never alerts")

    def test_turn_end_stays_with_the_silent_net(self):
        self.seed_stalled(minutes_ago=30, last="turn/end")
        payload = self.sweep_json(apply=True)
        self.assertEqual(payload["stalled"]["detected"], [],
                         "turn/end is the silent-worker net's case, not a stall")
        self.assertEqual([item["taskId"] for item in payload["candidates"]], ["T30"])
        card = self.read_state()["tasks"][0]
        self.assertNotIn("stalledAt", card)

    def test_a_live_tool_call_is_not_stalled(self):
        self.seed_stalled(minutes_ago=2, last="tool/call")
        payload = self.sweep_json(apply=True)
        self.assertEqual(payload["stalled"]["detected"], [],
                         "a long command that keeps emitting events is alive")
        self.assertNotIn("stalledAt", self.read_state()["tasks"][0])

    def test_task_filter_does_not_clear_unscanned_cards(self):
        self.write_state([
            task("T30", status="running", worker="session-w30"),
            task("T31", status="running", worker="session-w31",
                 stalledAt="2026-11-30T00:00:00.000Z", stalledReason="old mark"),
        ])
        self.seed_session("session-w30", 12)
        self.seed_session("session-w31", 1)
        payload = self.sweep_json(apply=True, task=["T30"])
        self.assertEqual([item["taskId"] for item in payload["stalled"]["detected"]],
                         ["T30"])
        by_id = {item["id"]: item for item in self.read_state()["tasks"]}
        self.assertIn("stalledAt", by_id["T30"])
        self.assertIn("stalledAt", by_id["T31"],
                      "--task T30 must not clear a card it did not scan")


if __name__ == "__main__":
    unittest.main()
