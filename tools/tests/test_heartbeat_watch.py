"""T212: resident watch heartbeat (state changes + N-minute summaries).

The tests drive the real `fleetd.watch_cycle` in-process with a temporary
FLEET_HOME/FLEET_WORKSPACE/FLEET_SESSIONS tree, a fake zstd session log, and the
real relay queue. No model, network, or GitLab access is involved.
"""
import datetime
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

T0 = datetime.datetime(2026, 12, 3, 10, 0, tzinfo=datetime.timezone.utc)


def event(kind, seq, when, **data):
    return {"type": kind, "seq": seq, "time": int(when.timestamp() * 1000), "data": data}


class WatchHeartbeatTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "fleetcord"
        self.workspace = self.root / "workspace"
        self.sessions = self.root / "sessions"
        self.home.mkdir()
        (self.workspace / "state" / "fleet_watch").mkdir(parents=True)
        self.log = self.sessions / "--ws--" / "session-w1" / "session.v4.jsonl.zstd"
        self.log.parent.mkdir(parents=True)
        self._saved = {
            name: getattr(fleetd, name)
            for name in ("HOME", "SESSIONS", "FLEET_WORKSPACE", "TARGETS_FILE",
                         "SPAWN_PENDING", "RELAY_LOG")
        }
        self.addCleanup(self._restore)
        fleetd.HOME = str(self.home)
        fleetd.SESSIONS = str(self.sessions)
        fleetd.FLEET_WORKSPACE = str(self.workspace)
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SPAWN_PENDING = str(self.root / "spawn-pending.jsonl")
        fleetd.RELAY_LOG = str(self.home / "relay-log.jsonl")
        fleetd._SESSION_TAIL_CACHE.clear()
        self.write_targets({"lead": "session-lead", "w1": "session-w1"})
        self.write_state()
        self.write_workspace_config()
        self.write_log(2)
        self._beat_env = os.environ.pop(fleetd.BEAT_NOTIFY_ENV, None)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)
        fleetd._SESSION_TAIL_CACHE.clear()
        if self._beat_env is not None:
            os.environ[fleetd.BEAT_NOTIFY_ENV] = self._beat_env

    def write_targets(self, data):
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        pathlib.Path(fleetd.TARGETS_FILE).write_text(json.dumps(data), encoding="utf-8")

    def write_state(self, status="running", card_overrides=None, commander="session-lead"):
        card = {
            "id": "T212P", "title": "probe", "workspace": "/work/ws",
            "workerSessionId": "session-w1", "reporterSessionId": "session-lead",
            "status": status, "round": 1, "updatedAt": "2026-12-03T09:59:00.000Z",
            "owner": "w1", "next_action": "continue",
        }
        card.update(card_overrides or {})
        state = {
            "version": 2, "commanderSessionId": commander, "briefings": {},
            "tasks": [card], "hiddenSessions": [], "updatedAt": "2026-12-03T09:59:00.000Z",
        }
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def write_workspace_config(self, beat_notify=None, **workspace):
        entry = {"name": "ws", "path": "/work/ws", "worker": "w1",
                 "notify": "lead", "heartbeat_minutes": 10}
        entry.update(workspace)
        cfg = {"stale_minutes": 999, "workspaces": [entry]}
        if beat_notify is not None:
            cfg["beat_notify"] = beat_notify
        pathlib.Path(fleetd.workspace_registry_path()).write_text(json.dumps(cfg), encoding="utf-8")

    def write_log(self, tool_count=2, base=None, final_tool="pwsh"):
        base = base or T0
        events = [
            event("turn/start", 1, base - datetime.timedelta(seconds=120), turn=1),
            event("assistant/message", 2, base - datetime.timedelta(seconds=90),
                  turn=1, step=1,
                  message={"role": "assistant", "content": [{"type": "text", "text": "start"}]}),
        ]
        seq = 3
        for index in range(tool_count):
            call_id = "call-%d" % index
            events.append(event("tool/call", seq,
                                base - datetime.timedelta(seconds=70 - index * 10),
                                turn=1, step=1, callId=call_id,
                                name="pwsh", arguments="{}"))
            events.append(event("tool/result", seq + 1,
                                base - datetime.timedelta(seconds=65 - index * 10),
                                turn=1, step=1, toolCallId=call_id,
                                message={"role": "tool", "toolCallId": call_id,
                                         "content": [{"type": "text", "text": "ok"}]}))
            seq += 2
        # One open tool call remains: this is the "current tool" the heartbeat reports.
        events.append(event("tool/call", seq, base - datetime.timedelta(seconds=5),
                            turn=1, step=1, callId="call-final", name=final_tool,
                            arguments="{}"))
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in events).encode("utf-8")
        self.log.write_bytes(zstd.ZstdCompressor().compress(payload))
        fleetd._SESSION_TAIL_CACHE.clear()

    def args(self, **overrides):
        values = {"once": True, "json": False, "notify": None, "dry_run": False,
                  "stale_minutes": 999, "object": None, "interval": 30,
                  # Legacy T212 behavior is opt-in now; pass beat_notify=None
                  # to exercise the shipped default (dead-only).
                  "beat_notify": "all", "stale_seconds": None,
                  "dead_seconds": None}
        values.update(overrides)
        return mock.Mock(**values)

    def queue_records(self):
        path = self.home / "relay-queue.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def heartbeats(self):
        return [record for record in self.queue_records()
                if record.get("source") == "fleet-heartbeat"]

    def ledger(self):
        path = self.workspace / "state" / "fleet_watch" / "heartbeat-ledger.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def test_change_then_silent_then_periodic_and_no_restart_duplicate(self):
        first = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(first["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", first["heartbeats"]["pushed"][0]["text"])
        self.assertEqual(len(self.heartbeats()), 1)

        # Same state 2 minutes later: no push.
        second = fleetd.watch_cycle(self.args(), cycle=2, now=T0 + datetime.timedelta(minutes=2))
        self.assertEqual(second["heartbeats"]["pushed"], [])
        self.assertEqual(len(self.heartbeats()), 1)

        # 10 minutes after the first push: exactly one periodic summary.
        third = fleetd.watch_cycle(self.args(), cycle=3, now=T0 + datetime.timedelta(minutes=10))
        self.assertEqual(len(third["heartbeats"]["pushed"]), 1)
        self.assertIn("10分钟", third["heartbeats"]["pushed"][0]["text"])
        self.assertEqual(len(self.heartbeats()), 2)

        # A restart (fresh in-process caches) must not re-push the same state.
        fleetd._SESSION_TAIL_CACHE.clear()
        fourth = fleetd.watch_cycle(self.args(), cycle=4, now=T0 + datetime.timedelta(minutes=11))
        self.assertEqual(fourth["heartbeats"]["pushed"], [])
        self.assertEqual(len(self.heartbeats()), 2)
        self.assertTrue(self.ledger()["workers"])

        # A tool switch 2 minutes after the summary is merged, not pushed (T216).
        self.write_log(tool_count=3, base=T0 + datetime.timedelta(minutes=12),
                       final_tool="write")
        merged = fleetd.watch_cycle(self.args(), cycle=5,
                                    now=T0 + datetime.timedelta(minutes=12))
        self.assertEqual(merged["heartbeats"]["pushed"], [])
        self.assertEqual(len(self.heartbeats()), 2)
        self.assertIn("tool switch merged",
                      json.dumps(merged["heartbeats"]["skipped"], ensure_ascii=False))

        # 6 minutes after the last push a tool switch is news again.
        self.write_log(tool_count=4, base=T0 + datetime.timedelta(minutes=16),
                       final_tool="read")
        fifth = fleetd.watch_cycle(self.args(), cycle=6,
                                   now=T0 + datetime.timedelta(minutes=16))
        self.assertEqual(len(fifth["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", fifth["heartbeats"]["pushed"][0]["text"])
        self.assertEqual(len(self.heartbeats()), 3)

    def test_turn_end_and_card_field_change_are_state_changes(self):
        fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(self.heartbeats()), 1)

        # turn/end changes `turnRunning`; the card is still non-terminal.
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in [
            event("turn/start", 1, T0 - datetime.timedelta(seconds=120), turn=1),
            event("tool/call", 2, T0 - datetime.timedelta(seconds=60), turn=1, step=1,
                  callId="call-1", name="pwsh", arguments="{}"),
            event("turn/end", 3, T0 - datetime.timedelta(seconds=1), turn=1),
        ]).encode("utf-8")
        self.log.write_bytes(zstd.ZstdCompressor().compress(payload))
        fleetd._SESSION_TAIL_CACHE.clear()
        turn_end = fleetd.watch_cycle(self.args(), cycle=2, now=T0 + datetime.timedelta(minutes=1))
        self.assertEqual(len(turn_end["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", turn_end["heartbeats"]["pushed"][0]["text"])

        # A card field change (next_action/updatedAt) is also a state change.
        self.write_state(card_overrides={"next_action": "new direction",
                                         "updatedAt": "2026-12-03T10:02:00.000Z"})
        card_change = fleetd.watch_cycle(self.args(), cycle=3, now=T0 + datetime.timedelta(minutes=2))
        self.assertEqual(len(card_change["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", card_change["heartbeats"]["pushed"][0]["text"])

    def test_tool_jitter_within_five_minutes_pushes_once(self):
        """Many tool switches inside the window must not spam the commander."""
        fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(self.heartbeats()), 1)
        for index, tool in enumerate(("write", "read", "pwsh", "write"), start=1):
            base = T0 + datetime.timedelta(seconds=30 * index)
            self.write_log(tool_count=2, base=base, final_tool=tool)
            payload = fleetd.watch_cycle(self.args(), cycle=index + 1, now=base)
            self.assertEqual(payload["heartbeats"]["pushed"], [],
                             "tool switch %r at +%ds must be merged" % (tool, 30 * index))
        self.assertEqual(len(self.heartbeats()), 1)
        # The merged state still reaches the commander through the periodic summary.
        summary = fleetd.watch_cycle(self.args(), cycle=9,
                                     now=T0 + datetime.timedelta(minutes=10))
        self.assertEqual(len(summary["heartbeats"]["pushed"]), 1)
        self.assertIn("10分钟", summary["heartbeats"]["pushed"][0]["text"])

    def test_turn_start_and_end_always_push_inside_tool_window(self):
        """A new turn and a finished turn are hard changes, not tool noise."""
        fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(self.heartbeats()), 1)

        start = T0 + datetime.timedelta(seconds=30)
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in [
            event("turn/start", 1, start, turn=2),
            event("tool/call", 2, start, turn=2, step=1,
                  callId="call-t2", name="pwsh", arguments="{}"),
        ]).encode("utf-8")
        self.log.write_bytes(zstd.ZstdCompressor().compress(payload))
        fleetd._SESSION_TAIL_CACHE.clear()
        started = fleetd.watch_cycle(self.args(), cycle=2, now=start)
        self.assertEqual(len(started["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", started["heartbeats"]["pushed"][0]["text"])

        ended = start + datetime.timedelta(seconds=30)
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in [
            event("turn/start", 1, start, turn=2),
            event("tool/call", 2, start, turn=2, step=1,
                  callId="call-t2", name="pwsh", arguments="{}"),
            event("turn/end", 3, ended, turn=2),
        ]).encode("utf-8")
        self.log.write_bytes(zstd.ZstdCompressor().compress(payload))
        fleetd._SESSION_TAIL_CACHE.clear()
        stopped = fleetd.watch_cycle(self.args(), cycle=3, now=ended)
        self.assertEqual(len(stopped["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", stopped["heartbeats"]["pushed"][0]["text"])

    def test_no_running_task_is_silent(self):
        self.write_state(status="passed")
        payload = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])
        self.assertEqual(self.ledger().get("workers", {}), {})

    def test_heartbeat_minutes_zero_disables(self):
        self.write_workspace_config(heartbeat_minutes=0)
        payload = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])

    def test_default_notify_is_commander(self):
        self.write_workspace_config(notify=None)
        payload = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(payload["heartbeats"]["pushed"]), 1)
        self.assertEqual(self.heartbeats()[0]["sessionId"], "session-lead")

    def test_dry_run_does_not_push_or_advance_ledger(self):
        payload = fleetd.watch_cycle(self.args(dry_run=True), cycle=1, now=T0)
        self.assertEqual(len(payload["heartbeats"]["pushed"]), 1)
        self.assertEqual(self.heartbeats(), [])
        self.assertEqual(self.ledger().get("workers", {}), {})

    def watch_log_text(self):
        path = self.workspace / "state" / "fleet_watch" / "watch.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def test_cycle_crash_writes_traceback_and_returns_none(self):
        with mock.patch.object(fleetd, "watch_cycle", side_effect=RuntimeError("boom")):
            result = fleetd._watch_cycle_guarded(self.args(), 7)
        self.assertIsNone(result)
        stderr = (self.workspace / "state" / "fleet_watch" / "watch.stderr.log").read_text(
            encoding="utf-8")
        self.assertIn("Traceback", stderr)
        self.assertIn("RuntimeError: boom", stderr)
        self.assertIn("cycle #7 error", self.watch_log_text())
        self.assertIn("RuntimeError: boom", self.watch_log_text())

    def test_cycle_sys_exit_is_contained_not_fatal(self):
        """A stray sys.exit() inside one cycle must not end the resident daemon."""
        with mock.patch.object(fleetd, "watch_cycle", side_effect=SystemExit(2)):
            result = fleetd._watch_cycle_guarded(self.args(), 8)
        self.assertIsNone(result)
        stderr = (self.workspace / "state" / "fleet_watch" / "watch.stderr.log").read_text(
            encoding="utf-8")
        self.assertIn("SystemExit", stderr)
        self.assertIn("cycle #8 error", self.watch_log_text())

    def test_console_print_failure_never_raises(self):
        class Closed:
            def write(self, *_args):
                raise OSError("console closed")

            def flush(self):
                raise OSError("console closed")

        fleetd._watch_console("x", stream=Closed())  # must not raise
        fleetd._watch_console("y", stream=object())  # not even a text stream

    def test_dashboard_cmdline_parser_handles_quoted_paths(self):
        self.assertTrue(fleetd._watch_cmdline_is_dashboard(
            '"/usr/local/bin/python3" '
            '"/work/my fleet/tools/fleetd.py" watch --notify lead'))
        self.assertFalse(fleetd._watch_cmdline_is_dashboard(
            '"/usr/local/bin/python3" '
            '"/work/my fleet/tools/fleetd.py" parse-reports --watch'))

    def test_heartbeat_retry_outcome_is_logged_once_per_transition(self):
        first = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        message_id = first["heartbeats"]["pushed"][0]["messageId"]
        relay_log = self.home / "relay-log.jsonl"

        def write_outcome(outcome):
            relay_log.write_text(
                json.dumps({"messageId": message_id, "outcome": outcome}) + "\n",
                encoding="utf-8")

        write_outcome("retry 3/180: no live agent for this session")
        fleetd.watch_cycle(self.args(), cycle=2, now=T0 + datetime.timedelta(seconds=30))
        self.assertIn("heartbeat not delivered yet", self.watch_log_text())
        self.assertEqual(self.watch_log_text().count("heartbeat not delivered yet"), 1)

        # Same state, higher retry count: update the ledger, do not spam the log.
        write_outcome("retry 9/180: no live agent for this session")
        fleetd.watch_cycle(self.args(), cycle=3, now=T0 + datetime.timedelta(seconds=60))
        self.assertEqual(self.watch_log_text().count("heartbeat not delivered yet"), 1)
        worker = next(iter(self.ledger()["workers"].values()))
        self.assertIn("retry 9/180", worker["lastOutcome"])

        # Delivery is a new transition and must be logged.
        write_outcome("delivered")
        fleetd.watch_cycle(self.args(), cycle=4, now=T0 + datetime.timedelta(seconds=90))
        self.assertIn("heartbeat delivered", self.watch_log_text())

    def test_heartbeat_enqueue_failure_is_logged_and_retried(self):
        with mock.patch.object(fleetd, "enqueue_relay_notice",
                               side_effect=ValueError("relay down")):
            first = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(first["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])
        self.assertEqual(self.ledger().get("workers", {}), {})
        self.assertIn("heartbeat not queued", self.watch_log_text())
        self.assertIn("ValueError", self.watch_log_text())
        # No ledger advance => the next cycle retries the same state change.
        second = fleetd.watch_cycle(self.args(), cycle=2,
                                    now=T0 + datetime.timedelta(seconds=30))
        self.assertEqual(len(second["heartbeats"]["pushed"]), 1)

    def test_heartbeat_delivery_outcome_is_recorded(self):
        first = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        message_id = first["heartbeats"]["pushed"][0]["messageId"]
        (self.home / "relay-log.jsonl").write_text(
            json.dumps({"messageId": message_id, "outcome": "delivered"}) + "\n",
            encoding="utf-8")
        fleetd.watch_cycle(self.args(), cycle=2, now=T0 + datetime.timedelta(seconds=30))
        worker = next(iter(self.ledger()["workers"].values()))
        self.assertEqual(worker["lastOutcome"], "delivered")
        self.assertIn("heartbeat delivered", self.watch_log_text())

    def test_stale_notify_alias_falls_back_to_commander(self):
        self.write_targets({"lead": "session-old", "w1": "session-w1"})
        self.write_state(commander="session-new")
        payload = fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        self.assertEqual(len(payload["heartbeats"]["pushed"]), 1)
        self.assertEqual(self.heartbeats()[0]["sessionId"], "session-new")
        self.assertIn("falling back to commander", self.watch_log_text())

    def test_default_heartbeat_minutes_is_ten(self):
        cfg = json.loads(pathlib.Path(fleetd.workspace_registry_path()).read_text(encoding="utf-8"))
        del cfg["workspaces"][0]["heartbeat_minutes"]
        pathlib.Path(fleetd.workspace_registry_path()).write_text(json.dumps(cfg), encoding="utf-8")
        fleetd.watch_cycle(self.args(), cycle=1, now=T0)
        five = fleetd.watch_cycle(self.args(), cycle=2, now=T0 + datetime.timedelta(minutes=5))
        self.assertEqual(five["heartbeats"]["pushed"], [])
        ten = fleetd.watch_cycle(self.args(), cycle=3, now=T0 + datetime.timedelta(minutes=10))
        self.assertEqual(len(ten["heartbeats"]["pushed"]), 1)


    def iso(self, when):
        return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def test_default_policy_is_dead_only_and_six_minute_idle_is_silent(self):
        """T339: a stale-but-alive worker must not push anything by default."""
        self.write_log(base=T0 - datetime.timedelta(minutes=6))
        self.write_state(card_overrides={"updatedAt": self.iso(T0 - datetime.timedelta(minutes=6))})
        first = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        self.assertEqual(first["heartbeats"]["mode"], "dead-only")
        self.assertEqual(first["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])
        self.assertIn("not dead (idle 360s)",
                      json.dumps(first["heartbeats"]["skipped"], ensure_ascii=False))
        # Five minutes later it is still below the 15-minute dead threshold: silent.
        second = fleetd.watch_cycle(self.args(beat_notify=None), cycle=2,
                                    now=T0 + datetime.timedelta(minutes=5))
        self.assertEqual(second["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])

    def test_dead_only_notifies_once_past_dead_threshold(self):
        self.write_log(base=T0 - datetime.timedelta(minutes=30))
        self.write_state(card_overrides={"updatedAt": self.iso(T0 - datetime.timedelta(minutes=30))})
        first = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        pushed = first["heartbeats"]["pushed"]
        self.assertEqual(len(pushed), 1)
        self.assertEqual(pushed[0]["kind"], "dead")
        self.assertIn("【心跳·dead】", pushed[0]["text"])
        self.assertIn("已 30m 无事件", pushed[0]["text"])
        self.assertEqual(len(self.heartbeats()), 1)
        # Same idle epoch: exactly one notification, not one per cycle.
        second = fleetd.watch_cycle(self.args(beat_notify=None), cycle=2,
                                    now=T0 + datetime.timedelta(minutes=1))
        self.assertEqual(second["heartbeats"]["pushed"], [])
        self.assertEqual(len(self.heartbeats()), 1)
        # A new session event re-arms the epoch; dead again -> a new notification.
        self.write_log(base=T0 - datetime.timedelta(minutes=9))
        third = fleetd.watch_cycle(self.args(beat_notify=None), cycle=3,
                                   now=T0 + datetime.timedelta(minutes=8))
        self.assertEqual(len(third["heartbeats"]["pushed"]), 1)
        self.assertEqual(len(self.heartbeats()), 2)

    def test_notify_off_never_pushes(self):
        self.write_log(base=T0 - datetime.timedelta(hours=2))
        payload = fleetd.watch_cycle(self.args(beat_notify="off"), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["mode"], "off")
        self.assertEqual(payload["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])
        self.assertIn("beat_notify=off",
                      json.dumps(payload["heartbeats"]["skipped"], ensure_ascii=False))

    def test_config_beat_notify_off_is_honoured(self):
        self.write_log(base=T0 - datetime.timedelta(hours=2))
        self.write_workspace_config(beat_notify="off")
        payload = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["pushed"], [])
        self.assertEqual(self.heartbeats(), [])

    def test_env_override_wins_over_config(self):
        self.write_log(base=T0 - datetime.timedelta(hours=2))
        self.write_workspace_config(beat_notify="off")
        with mock.patch.dict(os.environ, {fleetd.BEAT_NOTIFY_ENV: "all"}):
            payload = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["mode"], "all")
        self.assertEqual(len(payload["heartbeats"]["pushed"]), 1)
        self.assertIn("变化", payload["heartbeats"]["pushed"][0]["text"])

    def test_idle_is_clamped_to_card_activity_not_session_age(self):
        """The 7213m bug: an old session reused by a new card must not report days."""
        self.write_log(base=T0 - datetime.timedelta(days=5))
        self.write_state(card_overrides={"updatedAt": self.iso(T0 - datetime.timedelta(minutes=2))})
        running = fleetd.watch_cycle(self.args(beat_notify="all"), cycle=1, now=T0)
        text = running["heartbeats"]["pushed"][0]["text"]
        self.assertNotIn("7213", text)
        self.assertNotIn("7200m", text)
        self.assertIn("已跑 2m", text)

        # Same session, turn already finished: the line must talk about the card.
        ended = [
            event("turn/start", 1, T0 - datetime.timedelta(days=5), turn=1),
            event("tool/call", 2, T0 - datetime.timedelta(days=5), turn=1, step=1,
                  callId="call-1", name="pwsh", arguments="{}"),
            event("turn/end", 3, T0 - datetime.timedelta(days=5) + datetime.timedelta(seconds=5),
                  turn=1),
        ]
        self.log.write_bytes(zstd.ZstdCompressor().compress(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in ended).encode("utf-8")))
        fleetd._SESSION_TAIL_CACHE.clear()
        done = fleetd.watch_cycle(self.args(beat_notify="all", dry_run=True), cycle=2,
                                  now=T0 + datetime.timedelta(seconds=30))
        text = done["heartbeats"]["pushed"][0]["text"]
        self.assertIn("本任务 2m 无新事件", text)
        self.assertNotIn("空闲 7200m", text)

    def test_card_bound_to_another_worker_is_not_attributed(self):
        self.write_state(card_overrides={"workerSessionId": "session-other"})
        payload = fleetd.watch_cycle(self.args(beat_notify="all"), cycle=1, now=T0)
        self.assertEqual(payload["heartbeats"]["pushed"], [])
        self.assertIn("another worker",
                      json.dumps(payload["heartbeats"]["skipped"], ensure_ascii=False))

    def test_dead_threshold_is_configurable(self):
        self.write_log(base=T0 - datetime.timedelta(minutes=2))
        self.write_state(card_overrides={"updatedAt": self.iso(T0 - datetime.timedelta(minutes=2))})
        payload = fleetd.watch_cycle(
            self.args(beat_notify=None, dead_seconds=60, stale_seconds=30),
            cycle=1, now=T0)
        self.assertEqual(len(payload["heartbeats"]["pushed"]), 1)
        self.assertEqual(payload["heartbeats"]["pushed"][0]["kind"], "dead")

    def test_dead_epoch_rearms_after_a_card_only_update(self):
        """A card update alone moves the clamped idle; the next dead episode re-alerts."""
        self.write_log(base=T0 - datetime.timedelta(minutes=40))
        self.write_state(card_overrides={"updatedAt": self.iso(T0 - datetime.timedelta(minutes=40))})
        first = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        self.assertEqual(len(first["heartbeats"]["pushed"]), 1)
        # The card is refreshed by an external writer: idle drops back to ~0.
        self.write_state(card_overrides={"updatedAt": self.iso(T0)})
        quiet = fleetd.watch_cycle(self.args(beat_notify=None), cycle=2,
                                   now=T0 + datetime.timedelta(minutes=1))
        self.assertEqual(quiet["heartbeats"]["pushed"], [])
        # 40 minutes later it is dead again, with no new session event at all.
        again = fleetd.watch_cycle(self.args(beat_notify=None), cycle=3,
                                   now=T0 + datetime.timedelta(minutes=41))
        self.assertEqual(len(again["heartbeats"]["pushed"]), 1)
        self.assertEqual(len(self.heartbeats()), 2)

    def write_cards(self, cards, commander="session-lead"):
        state = {
            "version": 2, "commanderSessionId": commander, "briefings": {},
            "tasks": cards, "hiddenSessions": [], "updatedAt": self.iso(T0),
        }
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def card(self, card_id, session, updated_at=None, reported_at=None):
        value = {
            "id": card_id, "title": "probe", "workspace": "D:\\ws",
            "workerSessionId": session, "reporterSessionId": "session-lead",
            "status": "running", "round": 1, "owner": "w1",
        }
        if updated_at is not None:
            value["updatedAt"] = self.iso(updated_at)
        if reported_at is not None:
            value["reportedAt"] = self.iso(reported_at)
        return value

    def test_shared_path_picks_the_card_owned_by_this_worker(self):
        """Two workers on one path: the other worker's newer card must not shadow ours."""
        self.write_log(base=T0 - datetime.timedelta(minutes=30))
        self.write_cards([
            self.card("T2", "session-other", updated_at=T0),
            self.card("T1", "session-w1", updated_at=T0 - datetime.timedelta(minutes=30)),
        ])
        payload = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        pushed = payload["heartbeats"]["pushed"]
        self.assertEqual(len(pushed), 1, json.dumps(payload["heartbeats"]["skipped"],
                                                    ensure_ascii=False))
        self.assertIn("T1", pushed[0]["text"])

    def test_reported_at_only_card_rearms_after_refresh(self):
        """A card with only `reportedAt` must re-alert on the next dead episode."""
        self.write_log(base=T0 - datetime.timedelta(minutes=40))
        self.write_cards([self.card("T3", "session-w1", reported_at=T0 - datetime.timedelta(minutes=40))])
        first = fleetd.watch_cycle(self.args(beat_notify=None), cycle=1, now=T0)
        self.assertEqual(len(first["heartbeats"]["pushed"]), 1)
        self.write_cards([self.card("T3", "session-w1", reported_at=T0)])
        quiet = fleetd.watch_cycle(self.args(beat_notify=None), cycle=2,
                                   now=T0 + datetime.timedelta(minutes=1))
        self.assertEqual(quiet["heartbeats"]["pushed"], [])
        again = fleetd.watch_cycle(self.args(beat_notify=None), cycle=3,
                                   now=T0 + datetime.timedelta(minutes=41))
        self.assertEqual(len(again["heartbeats"]["pushed"]), 1)
        self.assertEqual(len(self.heartbeats()), 2)


if __name__ == "__main__":
    unittest.main()
