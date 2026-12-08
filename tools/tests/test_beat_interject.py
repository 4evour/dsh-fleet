"""T203: worker heartbeat (passive + active) and mid-turn interject.

The tests drive the real `tools/fleetd.py` as a subprocess against a temporary
FLEET_HOME/FLEET_WORKSPACE/FLEET_SESSIONS tree. `interject` is exercised against
a local fake DSH `/api` server so no real session is touched; the response
envelope and the `session/prompt` request shape are the ones documented in
`dsh-api-session-controller` and verified against the running DSH host.
"""
import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import zstandard as zstd

TOOLS = pathlib.Path(__file__).resolve().parents[1]
FLEETD = TOOLS / "fleetd.py"


def encode_secret():
    return base64.urlsafe_b64encode(b"0123456789abcdef0123456789abcdef").decode().rstrip("=")


def event(kind, seq, when_ms, **data):
    return {"type": kind, "seq": seq, "time": when_ms, "data": data}


def write_session(path, events):
    payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in events).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zstd.ZstdCompressor().compress(payload))


class FakeDsh:
    """Minimal DSH `/api` host: session/list + session/prompt + session/cancel."""

    def __init__(self, session_id, running=True, active_questions=None, fail_steer=False):
        self.session_id = session_id
        self.running = running
        self.active_questions = list(active_questions or [])
        self.fail_steer = fail_steer
        self.prompts = []
        self.cancels = 0
        self.on_prompt = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _reply(self, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    envelope = json.loads(raw.decode("utf-8"))
                except ValueError:
                    envelope = {}
                method = str(envelope.get("method") or "")
                args = ((envelope.get("payload") or {}).get("args")) or {}
                if not str(self.headers.get("Cookie") or "").startswith("dsh-auth-"):
                    self.send_response(401)
                    self.end_headers()
                    return
                if method == "session/list":
                    row = {
                        "sessionId": owner.session_id,
                        "running": owner.running,
                        "agentAvailable": True,
                        "projections": {
                            "values": {
                                "userQuestions": {
                                    "active": owner.active_questions,
                                    "settled": [],
                                }
                            }
                        },
                    }
                    self._reply({"type": "server-response", "rpcId": envelope.get("rpcId"),
                                 "result": {"ok": True, "value": {"items": [row]}}})
                    return
                if method == "session/prompt":
                    request = args.get("request") or {}
                    owner.prompts.append(request)
                    if owner.fail_steer and request.get("mode") == "steer":
                        self._reply({"type": "server-response", "rpcId": envelope.get("rpcId"),
                                     "result": {"ok": False, "error": {
                                         "code": "session/agent-busy",
                                         "message": "current turn no longer accepts steering",
                                         "details": {}}}})
                        return
                    if owner.on_prompt is not None:
                        owner.on_prompt(request)
                    self._reply({"type": "server-response", "rpcId": envelope.get("rpcId"),
                                 "result": {"ok": True, "value": {"accepted": True}}})
                    return
                if method == "session/cancel":
                    owner.cancels += 1
                    self._reply({"type": "server-response", "rpcId": envelope.get("rpcId"),
                                 "result": {"ok": True, "value": {"accepted": True}}})
                    return
                self._reply({"type": "server-response", "rpcId": envelope.get("rpcId"),
                             "result": {"ok": False, "error": {"code": "gateway/bad-request",
                                                              "message": "unknown method",
                                                              "details": {}}}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class BeatInterjectTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.fleet_home = self.root / "fleetcord"
        self.fleet_home.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.sessions = self.root / "sessions"
        self.session_id = "session-probe203"
        self.log = self.sessions / "--ws--" / self.session_id / "session.v4.jsonl.zstd"
        self.targets = self.root / "targets.json"
        self.targets.write_text(json.dumps({"probe": self.session_id, "lead": "session-lead999"}),
                                encoding="utf-8")
        self.credentials = self.root / ".credentials.yaml"
        self.credentials.write_text(
            """version: 1
records:
  client-connection/browser-session:
    kind: grant
    payload:
      version: 1
      secret: %s
""" % encode_secret(),
            encoding="utf-8",
        )
        self.env = dict(os.environ)
        self.env.update({
            "FLEET_HOME": str(self.fleet_home),
            "FLEET_SESSIONS": str(self.sessions),
            "FLEET_WORKSPACE": str(self.workspace),
            "FLEET_TARGETS": str(self.targets),
            "DSH_HOME": str(self.root),
            "FLEET_CREDENTIALS": str(self.credentials),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        })
        self.env.pop("DSH_WEB_URL", None)
        self.env.pop("FLEET_BEAT_NOTIFY", None)
        self.env.pop("FLEET_DSH_URL", None)
        self.write_state([self.card()])

    def tearDown(self):
        pass

    # -- fixtures -------------------------------------------------------
    def card(self, **overrides):
        value = {
            "id": "T03", "title": "probe", "workspace": "", "status": "running",
            "workerSessionId": self.session_id, "reporterSessionId": "session-lead999",
            "round": 1, "updatedAt": "2026-01-01T00:00:00.000Z",
        }
        value.update(overrides)
        return value

    def write_state(self, tasks, commander="session-lead999"):
        state = {
            "version": 2, "commanderSessionId": commander, "briefings": {},
            "hiddenSessions": [], "updatedAt": "2026-01-01T00:00:00.000Z", "tasks": tasks,
        }
        (self.fleet_home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def run_fleetd(self, *args, env=None, timeout=60):
        return subprocess.run(
            [sys.executable, str(FLEETD), *args],
            env=env or self.env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )

    def run_fleetd_all(self, *args):
        """Legacy `beat_notify=all` (stale + dead push) for the pre-T339 tests."""
        return self.run_fleetd(*args, env=dict(self.env, FLEET_BEAT_NOTIFY="all"))

    def base_ms(self):
        return int(time.time() * 1000)

    def write_activity(self, offset_seconds=30, kind="tool/call", name="pwsh"):
        now = self.base_ms()
        self.write_log([
            event("turn/start", 1, now - 120000, turn=1),
            event("step/start", 2, now - 119000, turn=1, step=1),
            event(kind, 3, now - int(offset_seconds * 1000),
                  turn=1, step=1, callId="call-1", name=name, arguments="{}"),
        ])

    def write_log(self, events):
        write_session(self.log, events)

    def beats(self):
        path = self.workspace / "state" / "fleet_watch" / "beats.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def interject_records(self):
        path = self.workspace / "state" / "fleet_watch" / "interject.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # -- passive heartbeat ---------------------------------------------
    def test_passive_beat_reads_open_tool_and_idle_grows(self):
        self.write_activity(offset_seconds=35)
        first = self.run_fleetd("beat", "--once", "--no-notify", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        payload = json.loads(first.stdout)
        record = payload["beats"][0]
        self.assertEqual(record["lastEventKind"], "tool/call")
        self.assertEqual(record["openTools"], ["pwsh"])
        self.assertGreaterEqual(record["idleSeconds"], 30)
        self.assertEqual(record["state"], "active")
        first_idle = record["idleSeconds"]
        # Same worker, older last event: idle must grow, not reset.
        self.write_activity(offset_seconds=90)
        second = self.run_fleetd("beat", "--once", "--no-notify", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertGreater(json.loads(second.stdout)["beats"][0]["idleSeconds"], first_idle)
        self.assertEqual(len(self.beats()), 1)  # one snapshot per worker, overwritten

    def test_beat_stale_then_dead_push_lead_with_dedupe(self):
        self.write_activity(offset_seconds=100)
        stale = self.run_fleetd_all("beat", "--once", "--stale-seconds", "50",
                                "--dead-seconds", "500", "--json")
        self.assertEqual(stale.returncode, 0, stale.stderr)
        stale_payload = json.loads(stale.stdout)
        self.assertEqual([event["kind"] for event in stale_payload["alerts"]], ["beat-stale"])
        queue = (self.fleet_home / "relay-queue.jsonl").read_text(encoding="utf-8")
        self.assertIn("beat-stale", queue)
        self.assertIn("session-lead999", queue)
        # Same idle epoch: no duplicate alert.
        again = self.run_fleetd_all("beat", "--once", "--stale-seconds", "50",
                                "--dead-seconds", "500", "--json")
        self.assertEqual(json.loads(again.stdout)["alerts"], [])
        # Escalate to dead with the reduced thresholds (equivalent to 15 min).
        dead = self.run_fleetd_all("beat", "--once", "--stale-seconds", "10",
                               "--dead-seconds", "20", "--json")
        self.assertEqual(dead.returncode, 0, dead.stderr)
        dead_payload = json.loads(dead.stdout)
        self.assertEqual([event["kind"] for event in dead_payload["alerts"]], ["beat-dead"])
        self.assertIn("换人", dead_payload["alerts"][0]["text"])
        events = (self.workspace / "state" / "fleet_watch" / "beat-events.jsonl").read_text(encoding="utf-8")
        self.assertIn("beat-stale", events)
        self.assertIn("beat-dead", events)

    def test_active_beat_updates_card_and_inbox(self):
        self.write_activity(offset_seconds=12)
        completed = self.run_fleetd("beat", "--task", "T03", "--note", "第 2 步完成", "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["beat"]["source"], "worker")
        self.assertEqual(payload["beat"]["note"], "第 2 步完成")
        state = json.loads((self.fleet_home / "state.json").read_text(encoding="utf-8"))
        card = state["tasks"][0]
        self.assertTrue(card["lastBeatAt"])
        self.assertEqual(card["lastBeatNote"], "第 2 步完成")
        inbox = self.run_fleetd("inbox", "--json")
        self.assertEqual(inbox.returncode, 0, inbox.stderr)
        inbox_payload = json.loads(inbox.stdout)
        self.assertTrue(any("第 2 步完成" == record.get("note") for record in inbox_payload["beats"]))
        text = self.run_fleetd("inbox").stdout
        self.assertIn("心跳", text)
        self.assertIn("正在 tool/call (pwsh)", text)

    def test_threads_shows_heartbeat(self):
        self.write_activity(offset_seconds=12)
        self.run_fleetd("beat", "--once", "--no-notify")
        (self.workspace / "state" / "fleet_watch" / "targets.json").write_text(json.dumps({
            "stale_minutes": 20,
            "workspaces": [{"name": "ws", "path": "/work/ws", "worker": "probe",
                            "session": self.session_id}],
        }), encoding="utf-8")
        completed = self.run_fleetd("threads")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("心跳", completed.stdout)
        self.assertIn("正在 tool/call (pwsh)", completed.stdout)

    # -- interject ------------------------------------------------------
    def _steer_log_after_prompt(self, request):
        text = request.get("content", [{}])[0].get("text", "")
        now = self.base_ms()
        self.write_log([
            event("turn/start", 1, now - 120000, turn=1),
            event("tool/call", 2, now - 100000, turn=1, step=1, callId="call-1",
                  name="pwsh", arguments="{}"),
            event("agent/inbox/spliced", 10, now, target="next-step", start=0,
                  inserted=[{"id": "msg-1", "role": "user",
                             "content": [{"type": "text", "text": text}],
                             "source": {"kind": "user"}}]),
            event("step/end", 11, now, turn=1, step=1),
            event("step/start", 12, now + 10, turn=1, step=2),
            event("assistant/message", 13, now + 100, turn=1, step=2,
                  message={"role": "assistant", "content": [
                      {"type": "text", "text": "已停止循环，收到新指令。"}]}),
        ])

    def test_interject_steers_same_turn(self):
        server = FakeDsh(self.session_id, running=True)
        self.addCleanup(server.close)
        server.on_prompt = self._steer_log_after_prompt
        self.write_activity(offset_seconds=30)
        completed = self.run_fleetd(
            "interject", "probe", "改方向：立刻停止循环并回报", "--wait-seconds", "10",
            "--url", server.url, "--json",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        record = json.loads(completed.stdout)
        self.assertEqual(record["path"], "steer")
        self.assertFalse(record["degraded"])
        self.assertTrue(record["midTurn"])
        self.assertEqual(record["result"]["splicedTarget"], "next-step")
        self.assertFalse(record["result"]["newTurn"])
        self.assertTrue(record["result"]["responded"])
        self.assertEqual(server.prompts[0]["mode"], "steer")
        self.assertTrue(server.prompts[0]["requestId"].startswith("fleetd-interject-"))
        self.assertEqual(server.cancels, 0)
        stored = self.interject_records()[-1]
        self.assertEqual(stored["path"], "steer")
        self.assertTrue(stored["result"]["spliceSeen"])

    def test_interject_blocked_question_refuses_fast(self):
        server = FakeDsh(self.session_id, running=True,
                         active_questions=[{"id": "q", "header": "Probe", "question": "继续？"}])
        self.addCleanup(server.close)
        self.write_activity(offset_seconds=30)
        started = time.monotonic()
        completed = self.run_fleetd(
            "interject", "probe", "改方向", "--wait-seconds", "30", "--url", server.url, "--json",
        )
        elapsed = time.monotonic() - started
        self.assertEqual(completed.returncode, 2, completed.stdout + completed.stderr)
        self.assertLess(elapsed, 5.0)
        self.assertIn("建议换人", json.loads(completed.stdout)["result"]["message"])
        self.assertEqual(server.prompts, [])
        self.assertEqual(self.interject_records()[-1]["path"], "blocked-question")

    def test_interject_offline_detects_unanswered_question_before_queueing(self):
        now = self.base_ms()
        self.write_log([
            event("turn/start", 1, now - 60000, turn=1),
            event("tool/call", 2, now - 20000, turn=1, step=1,
                  callId="call-ask", name="ask_user_question", arguments="{}"),
        ])
        completed = self.run_fleetd(
            "interject", "probe", "改方向", "--url", "http://127.0.0.1:1", "--wait-seconds", "1",
        )
        self.assertEqual(completed.returncode, 2, completed.stdout + completed.stderr)
        self.assertIn("建议换人", completed.stdout)
        self.assertFalse((self.fleet_home / "relay-queue.jsonl").exists())

    def _resend_log_after_prompt(self, request):
        text = request.get("content", [{}])[0].get("text", "")
        now = self.base_ms()
        self.write_log([
            event("turn/start", 1, now - 120000, turn=1),
            event("tool/call", 2, now - 100000, turn=1, step=1, callId="call-1",
                  name="pwsh", arguments="{}"),
            event("turn/end", 3, now, turn=1),
            event("turn/start", 10, now + 100, turn=2),
            event("agent/inbox/spliced", 11, now + 100, target="next-turn", start=0,
                  inserted=[{"id": "msg-2", "role": "user",
                             "content": [{"type": "text", "text": text}],
                             "source": {"kind": "user"}}]),
            event("assistant/message", 12, now + 200, turn=2, step=1,
                  message={"role": "assistant", "content": [
                      {"type": "text", "text": "收到接管指令。"}]}),
        ])

    def test_interject_degrades_to_cancel_resend(self):
        server = FakeDsh(self.session_id, running=True, fail_steer=True)
        self.addCleanup(server.close)
        server.on_prompt = self._resend_log_after_prompt
        self.write_activity(offset_seconds=30)
        completed = self.run_fleetd(
            "interject", "probe", "改方向", "--wait-seconds", "10", "--url", server.url, "--json",
        )
        self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
        record = json.loads(completed.stdout)
        self.assertEqual(record["path"], "cancel+resend")
        self.assertTrue(record["degraded"])
        self.assertEqual(record["result"]["splicedTarget"], "next-turn")
        self.assertTrue(record["result"]["newTurn"])
        self.assertEqual(server.cancels, 1)
        self.assertEqual([item.get("mode") for item in server.prompts], ["steer", "queue"])

    def test_interject_degrades_to_relay_when_api_down(self):
        self.write_activity(offset_seconds=10)
        completed = self.run_fleetd(
            "interject", "probe", "改方向", "--url", "http://127.0.0.1:1",
            "--wait-seconds", "0.5", "--json",
        )
        self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
        record = json.loads(completed.stdout)
        self.assertEqual(record["path"], "relay-queue")
        self.assertTrue(record["degraded"])
        queue = (self.fleet_home / "relay-queue.jsonl").read_text(encoding="utf-8")
        self.assertIn("fleetd-interject", queue)
        self.assertEqual(self.interject_records()[-1]["path"], "relay-queue")

    def test_beat_alert_retries_after_relay_write_failure(self):
        self.write_activity(offset_seconds=100)
        queue_path = self.fleet_home / "relay-queue.jsonl"
        queue_path.mkdir()  # a directory makes the append fail (OSError)
        first = self.run_fleetd_all("beat", "--once", "--stale-seconds", "50",
                                "--dead-seconds", "500", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        first_alert = json.loads(first.stdout)["alerts"][0]
        self.assertFalse(first_alert["notify"]["queued"])
        queue_path.rmdir()
        # The failed delivery must not consume the episode: the same idle epoch
        # still alerts on the next pass, and now the relay write succeeds.
        second = self.run_fleetd_all("beat", "--once", "--stale-seconds", "50",
                                 "--dead-seconds", "500", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        second_alerts = json.loads(second.stdout)["alerts"]
        self.assertEqual(len(second_alerts), 1)
        self.assertTrue(second_alerts[0]["notify"]["queued"])
        self.assertIn("beat-stale", queue_path.read_text(encoding="utf-8"))

    def test_report_restores_host_normalized_workspace_from_authority(self):
        state = {
            "version": 2, "commanderSessionId": "session-lead999", "briefings": {},
            "hiddenSessions": [], "updatedAt": "2026-01-01T00:00:00.000Z",
            "tasks": [{
                "id": "T03", "title": "probe", "status": "running", "workspace": "",
                "workerSessionId": "", "reporterSessionId": "session-lead999",
                "source": "fleetd-report", "round": 1,
                "updatedAt": "2026-01-01T00:00:00.000Z",
            }],
        }
        (self.fleet_home / "state.json").write_text(json.dumps(state), encoding="utf-8")
        (self.fleet_home / "report-authority.json").write_text(json.dumps({
            "version": 1,
            "tasks": {"T03": {
                "source": "fleetd-report", "reportedAt": "2026-01-01T00:00:00.000Z",
                "updatedAt": "2026-01-01T00:00:00.000Z",
                "workspace": "/work/task", "note": "old note",
            }},
        }), encoding="utf-8")
        completed = self.run_fleetd(
            "report", "--task", "T03", "--status", "running",
            "--reporter", "session-lead999", "--note", "new note",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        card = json.loads((self.fleet_home / "state.json").read_text(encoding="utf-8"))["tasks"][0]
        self.assertEqual(card["workspace"], "/work/task")
        self.assertEqual(card["note"], "new note")
        authority = json.loads((self.fleet_home / "report-authority.json").read_text(encoding="utf-8"))
        self.assertEqual(authority["tasks"]["T03"]["workspace"], "/work/task")

    def test_cookie_has_dsh_shape(self):
        sys.path.insert(0, str(TOOLS))
        import fleetd  # noqa: E402

        original = dict(os.environ)
        try:
            os.environ.update({"DSH_HOME": str(self.root),
                               "FLEET_CREDENTIALS": str(self.credentials)})
            cookie = fleetd.dsh_cookie_header("http://127.0.0.1:55350")
        finally:
            os.environ.clear()
            os.environ.update(original)
        self.assertTrue(cookie.startswith("dsh-auth-"))
        self.assertEqual(cookie.split("=", 1)[1].count("."), 2)


    def test_beat_stale_is_log_only_by_default(self):
        """T339: beat-stale stays in beat-events.jsonl but never reaches the user."""
        self.write_activity(offset_seconds=100)
        first = self.run_fleetd("beat", "--once", "--stale-seconds", "50",
                                "--dead-seconds", "500", "--json")
        self.assertEqual(first.returncode, 0, first.stderr)
        payload = json.loads(first.stdout)
        self.assertEqual(payload["notifyMode"], "dead-only")
        self.assertEqual([event["kind"] for event in payload["alerts"]], ["beat-stale"])
        self.assertEqual(payload["alerts"][0]["suppressed"], "mode=dead-only")
        queue = self.fleet_home / "relay-queue.jsonl"
        self.assertFalse(queue.exists() and "beat-stale" in queue.read_text(encoding="utf-8"))
        events = self.workspace / "state" / "fleet_watch" / "beat-events.jsonl"
        lines = [line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["kind"], "beat-stale")
        self.assertEqual(event["suppressed"], "mode=dead-only")
        self.assertIsNone(event["notify"])
        # The same idle epoch is not re-logged on every scan.
        again = self.run_fleetd("beat", "--once", "--stale-seconds", "50",
                                "--dead-seconds", "500", "--json")
        self.assertEqual(json.loads(again.stdout)["alerts"], [])
        lines = [line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)

    def test_beat_dead_still_notifies_by_default(self):
        self.write_activity(offset_seconds=100)
        dead = self.run_fleetd("beat", "--once", "--stale-seconds", "50",
                               "--dead-seconds", "80", "--json")
        self.assertEqual(dead.returncode, 0, dead.stderr)
        payload = json.loads(dead.stdout)
        self.assertEqual([event["kind"] for event in payload["alerts"]], ["beat-dead"])
        self.assertNotIn("suppressed", payload["alerts"][0])
        self.assertIn("beat-dead",
                      (self.fleet_home / "relay-queue.jsonl").read_text(encoding="utf-8"))

    def test_beat_config_off_silences_everything_then_dead_only_restores(self):
        config = self.workspace / "state" / "fleet_watch" / "targets.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"stale_minutes": 20, "workspaces": []}), encoding="utf-8")
        off = self.run_fleetd("beat", "--config", "off", "--json")
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["beat_notify"], "off")
        self.write_activity(offset_seconds=100)
        result = self.run_fleetd("beat", "--once", "--stale-seconds", "10",
                                 "--dead-seconds", "20", "--json")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["notifyMode"], "off")
        self.assertEqual([event["kind"] for event in payload["alerts"]], ["beat-dead"])
        self.assertEqual(payload["alerts"][0]["suppressed"], "mode=off")
        queue = self.fleet_home / "relay-queue.jsonl"
        self.assertFalse(queue.exists() and "beat-dead" in queue.read_text(encoding="utf-8"))
        back = self.run_fleetd("beat", "--config", "dead-only")
        self.assertEqual(back.returncode, 0, back.stderr)
        dead = self.run_fleetd("beat", "--once", "--stale-seconds", "10",
                               "--dead-seconds", "20", "--json")
        self.assertEqual([event["kind"] for event in json.loads(dead.stdout)["alerts"]],
                         ["beat-dead"])
        self.assertIn("beat-dead", queue.read_text(encoding="utf-8"))

    def test_config_combined_with_once_keeps_stdout_json(self):
        """`--config` + `--once --json` must print exactly one JSON document."""
        config = self.workspace / "state" / "fleet_watch" / "targets.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"stale_minutes": 20, "workspaces": []}), encoding="utf-8")
        self.write_activity(offset_seconds=12)
        run = self.run_fleetd("beat", "--config", "all", "--once", "--json")
        self.assertEqual(run.returncode, 0, run.stderr)
        payload = json.loads(run.stdout)          # exactly one document
        self.assertIn("beats", payload)
        self.assertEqual(payload["notifyMode"], "all")
        self.assertIn("beatNotify", run.stderr)   # the confirmation is on stderr
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["beat_notify"], "all")

    def test_config_without_registry_points_at_init(self):
        config = self.workspace / "state" / "fleet_watch" / "targets.json"
        if config.exists():
            config.unlink()
        run = self.run_fleetd("beat", "--config", "off")
        self.assertEqual(run.returncode, 1)
        self.assertIn("fleet_targets.py init", run.stdout + run.stderr)
        self.assertNotIn("fleetd watch", run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
