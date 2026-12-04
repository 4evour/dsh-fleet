"""Regression tests for the Fleet audit/sidecar tools committed with N3.

These tools do not have a server-side test harness, so the tests drive the real
scripts as subprocesses in a temporary FLEET_HOME. The N3 round-3 identity layer
is file-based; every test below uses a temporary home and fake/real identity
files only. No test enumerates the global process table, so the suite is
hermetic even while a sidecar from this checkout (or another checkout) runs.
"""
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
IDENTITY = TOOLS / "fleet_identity.py"
sys.path.insert(0, str(TOOLS))
import fleet_identity  # noqa: E402


class SidecarToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.fleet_home = self.root / "fleetcord"
        self.fleet_home.mkdir()
        self.sessions = self.root / "sessions"
        self.log = self.sessions / "--ws--" / "session-1" / "session.v4.jsonl.zstd"
        self.log.parent.mkdir(parents=True)
        self.log.write_bytes(b"")  # size 0, but the offsets record claims 10 bytes
        state = {
            "version": 2,
            "commanderSessionId": None,
            "briefings": {},
            "hiddenSessions": [],
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "tasks": [{
                "id": "T01", "title": "t", "workspace": "", "workerSessionId": "",
                "reporterSessionId": "session-1", "status": "passed", "round": 1,
                "updatedAt": "2026-01-01T00:00:00.000Z",
            }],
        }
        (self.fleet_home / "state.json").write_text(json.dumps(state), encoding="utf-8")
        offsets = {
            "version": 1,
            "sessions": {str(self.log): {"offset": 10, "pending": "", "size": 10, "mtime_ns": 1}},
        }
        (self.fleet_home / "parse-offsets.json").write_text(json.dumps(offsets), encoding="utf-8")
        self.env = dict(os.environ)
        self.env["FLEET_HOME"] = str(self.fleet_home)
        self.env["FLEET_SESSIONS"] = str(self.sessions)
        self.env["DSH_HOME"] = str(self.root)
        self.audit_dir = self.root / "ux-audit"
        self.env["FLEET_AUDIT_DIR"] = str(self.audit_dir)
        self.targets = self.root / "targets.json"
        self.targets.write_text("{}", encoding="utf-8")
        self.env["FLEET_TARGETS"] = str(self.targets)
        # Point the old external dependency at an empty dir: nothing may import it.
        self.env["LOCAL_REVIEW_DIR"] = str(self.root / "empty-local-review")
        self.env.pop("PYTHONPATH", None)
        self._processes = []
        self.addCleanup(self._kill_tracked)
        self.addCleanup(self._stop_home_quietly)

    # -- fixtures -------------------------------------------------------
    def env_for(self, home):
        env = dict(self.env)
        env["FLEET_HOME"] = str(home)
        return env

    def write_state(self, tasks):
        state = {
            "version": 2,
            "commanderSessionId": None,
            "briefings": {},
            "hiddenSessions": [],
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "tasks": tasks,
        }
        (self.fleet_home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def write_targets(self, targets):
        self.targets.write_text(json.dumps(targets), encoding="utf-8")

    def task(self, **overrides):
        values = {
            "id": "T01", "title": "t", "workspace": "", "workerSessionId": "",
            "reporterSessionId": "session-1", "status": "passed", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }
        values.update(overrides)
        return values

    def run_tool(self, name, *arguments, home=None, tools=None):
        tools = tools or TOOLS
        return subprocess.run(
            [sys.executable, str(tools / name), *arguments],
            env=self.env_for(home or self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )

    def wait_for(self, predicate, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        return None

    def track(self, process):
        self._processes.append(process)
        return process

    def kill_process(self, process):
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)

    def _kill_tracked(self):
        for process in self._processes:
            if process.poll() is None:
                process.terminate()
        for process in self._processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def _stop_home_quietly(self):
        # Bootstrap tests start sidecars that are not Popen-tracked; stop them
        # through their identity files (never a global process filter).
        try:
            self.identity_stop()
        except Exception:
            pass

    def identity_status(self, home=None, tools=None):
        tools = tools or TOOLS
        completed = subprocess.run(
            [sys.executable, str(tools / "fleet_identity.py"), "status",
             "--home", str(home or self.fleet_home), "--tools", str(tools), "--json"],
            env=self.env_for(home or self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def identity_stop(self, home=None, tools=None, legacy_monitor_pidfile=None):
        tools = tools or TOOLS
        arguments = [sys.executable, str(tools / "fleet_identity.py"), "stop",
                     "--home", str(home or self.fleet_home), "--tools", str(tools), "--json"]
        if legacy_monitor_pidfile is not None:
            arguments += ["--legacy-monitor-pidfile", str(legacy_monitor_pidfile)]
        completed = subprocess.run(
            arguments,
            env=self.env_for(home or self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        payload = json.loads(completed.stdout)
        payload["exitCode"] = completed.returncode
        return payload

    def start_watcher(self, home=None, tools=None, relative=True):
        """Start a real watcher in ``home``; returns (process, home, tools)."""
        home = pathlib.Path(home or self.fleet_home)
        home.mkdir(parents=True, exist_ok=True)
        tools = pathlib.Path(tools or TOOLS)
        script = "fleetd.py" if relative else str(tools / "fleetd.py")
        cwd = str(tools) if relative else str(home)
        process = self.track(subprocess.Popen(
            [sys.executable, script, "parse-reports", "--watch", "--interval", "0.4"],
            cwd=cwd, env=self.env_for(home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))
        beat = self.wait_for(
            lambda: (home / "heartbeat.json").exists()
            and self.read_heartbeat(home).get("pid") == process.pid,
            timeout=20.0,
        )
        self.assertTrue(beat, "watcher never wrote its heartbeat")
        self.assertTrue(self.wait_for(lambda: self.read_heartbeat(home).get("cycle", 0) >= 1,
                                      timeout=10.0), "watcher heartbeat never advanced")
        return process, home, tools

    def start_sleeper(self, extra_args=()):
        process = self.track(subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)", *extra_args],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))
        self.wait_for(lambda: fleet_identity.process_start_epoch(process.pid) is not None, timeout=5.0)
        return process

    def read_heartbeat(self, home=None):
        home = home or self.fleet_home
        return json.loads((home / "heartbeat.json").read_text(encoding="utf-8"))

    def write_fake_heartbeat(self, pid, home=None, created_at=None, last_beat=None,
                             state="running", script=None):
        home = pathlib.Path(home or self.fleet_home)
        script = script or str(TOOLS / "fleetd.py")
        payload = fleet_identity.build_identity(
            "parse-reports", "watcher", str(home), str(script), pid=pid,
            created_at_epoch=created_at, last_beat_epoch=last_beat, state=state,
        )
        (home / "heartbeat.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload

    def write_fake_pidfile(self, alias, pid, home=None, kind=None, script=None,
                           created_at=None, state="running"):
        home = pathlib.Path(home or self.fleet_home)
        kind = kind or ("monitor" if alias == "health-monitor" else "watchdog")
        script = script or str(TOOLS / ("fleet_health_monitor.py" if alias == "health-monitor"
                                        else "sidecar-watchdog.py"))
        payload = fleet_identity.build_identity(
            alias, kind, str(home), str(script), pid=pid,
            created_at_epoch=created_at, state=state,
        )
        path = home / ("health-monitor.pid" if alias == "health-monitor" else "sidecar-watchdog.pid")
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload

    def watchdog_module(self, home=None):
        home = pathlib.Path(home or self.fleet_home)
        with mock.patch.dict(os.environ, {"FLEET_HOME": str(home)}):
            spec = importlib.util.spec_from_file_location(
                "fleet_sidecar_watchdog_%s" % abs(hash(str(home))),
                str(TOOLS / "sidecar-watchdog.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        return module

    def watchdog_once(self, *extra, home=None, expect=0):
        completed = self.run_tool("sidecar-watchdog.py", "--once", *extra, home=home)
        self.assertEqual(completed.returncode, expect, completed.stderr)
        return completed, json.loads(completed.stdout.strip().splitlines()[-1])

    def lint_json(self, home=None):
        completed = self.run_tool("fleet_state_lint.py", "--json", "--no-procs",
                                  "--sessions-root", str(self.sessions), home=home)
        self.assertNotIn("ModuleNotFoundError", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)
        return json.loads(completed.stdout)

    def lint_identity_json(self, home=None):
        completed = self.run_tool("fleet_state_lint.py", "--json",
                                  "--sessions-root", str(self.sessions), home=home)
        self.assertNotIn("Traceback", completed.stderr)
        return json.loads(completed.stdout)

    # -- existing behaviour --------------------------------------------
    def test_lint_handles_shrunk_log_and_exposes_tasks(self):
        data = self.lint_json()
        codes = [finding["code"] for finding in data["findings"]]
        self.assertIn("offsets-ahead", codes)
        self.assertEqual(data["tasks"], [{"id": "T01", "status": "passed"}])

    def test_monitor_task_signature_uses_the_real_lint_json(self):
        data = self.lint_json()
        import fleet_health_monitor  # noqa: E402
        self.assertEqual(fleet_health_monitor.task_signature(data), "T01=passed")

    def test_tools_import_without_the_external_winspawn_directory(self):
        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import fleet_state_lint, fleet_sidecar_guard, fleet_health_monitor\n"
            "print('ok')\n" % str(TOOLS)
        )
        completed = subprocess.run([sys.executable, "-c", code], env=self.env,
                                   capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "ok")

    def test_watchdog_once_dry_run_never_starts_a_process(self):
        completed, payload = self.watchdog_once("--dry-run")
        self.assertFalse((self.fleet_home / "parse.lock").exists())
        self.assertEqual(payload["verdict"], "down")
        self.assertFalse((self.fleet_home / "heartbeat.json").exists())

    def test_lint_normalizes_equivalent_session_spellings(self):
        bare = "aaaaaaaa-1111-2222-3333-444444444444"
        (self.sessions / "--ws--" / bare).mkdir(parents=True)
        self.write_state([self.task(workerSessionId="session-" + bare)])
        self.write_targets({"t01": bare})
        codes = [finding["code"] for finding in self.lint_json()["findings"]]
        self.assertNotIn("worker-missing", codes)
        self.assertNotIn("target-missing-session", codes)
        self.assertNotIn("target-state-drift", codes)

    def test_lint_survives_malformed_task_fields(self):
        self.write_state([self.task(title=123, workerSessionId="")])
        data = self.lint_json()
        self.assertIn("task-title", [finding["code"] for finding in data["findings"]])

    def test_lint_downgrades_unparsed_bytes_in_logs_not_touched_today(self):
        self.log.write_bytes(b"x" * 100000)
        old = datetime(2020, 1, 1, 12, 0, 0).timestamp()
        os.utime(self.log, (old, old))
        offsets = {"version": 1, "sessions": {
            str(self.log): {"offset": 0, "pending": "", "size": 0, "mtime_ns": 1},
        }}
        (self.fleet_home / "parse-offsets.json").write_text(json.dumps(offsets), encoding="utf-8")
        codes = [finding["code"] for finding in self.lint_json()["findings"]]
        self.assertIn("offsets-behind-idle", codes)
        self.assertNotIn("offsets-behind", codes)

    def test_report_only_card_alias_is_informational(self):
        findings = {finding["code"]: finding for finding in self.lint_json()["findings"]}
        self.assertEqual(findings["target-unbound-no-alias"]["severity"], "P2")
        self.assertNotIn("target-missing-alias", findings)

    def test_bound_card_without_alias_stays_p1(self):
        self.write_state([self.task(workerSessionId="session-1")])
        findings = {finding["code"]: finding for finding in self.lint_json()["findings"]}
        self.assertEqual(findings["target-missing-alias"]["severity"], "P1")

    def test_lint_reports_non_object_state_and_offsets(self):
        (self.fleet_home / "state.json").write_text("[]", encoding="utf-8")
        codes = [finding["code"] for finding in self.lint_json()["findings"]]
        self.assertIn("state-unreadable", codes)
        self.write_state([self.task()])
        (self.fleet_home / "parse-offsets.json").write_text("null", encoding="utf-8")
        codes = [finding["code"] for finding in self.lint_json()["findings"]]
        self.assertIn("offsets-unreadable", codes)

    # -- identity layer -------------------------------------------------
    def test_identity_uses_no_process_table_or_command_line_matching(self):
        for name in ("list_python_processes", "get_process", "script_in_command",
                     "is_watch_command", "is_watchdog_command", "validate_heartbeat"):
            self.assertFalse(hasattr(fleet_identity, name),
                             "%s must be gone from the file-based identity layer" % name)

    def test_heartbeat_schema_and_cycle_updates(self):
        watcher, home, _tools = self.start_watcher()
        payload = self.read_heartbeat()
        for key in ("home", "sid", "alias", "pid", "createdAt", "lastBeatAt",
                    "cycle", "scriptFingerprint"):
            self.assertIn(key, payload)
        self.assertEqual(payload["pid"], watcher.pid)
        self.assertEqual(payload["alias"], "parse-reports")
        self.assertEqual(payload["kind"], "watcher")
        self.assertEqual(len(payload["sid"]), 16)
        self.assertGreaterEqual(payload["cycle"], 1)
        first_beat = payload["lastBeatAtEpoch"]
        first_cycle = payload["cycle"]
        self.assertTrue(self.wait_for(
            lambda: self.read_heartbeat()["cycle"] > first_cycle
            and self.read_heartbeat()["lastBeatAtEpoch"] > first_beat, timeout=10.0),
            "lastBeatAt/cycle did not advance")
        stopped = self.identity_stop()
        self.assertEqual(stopped["exitCode"], 0, stopped)
        self.assertIsNotNone(watcher.wait(timeout=15))
        marked = self.read_heartbeat()
        self.assertEqual(marked["state"], "stopped")
        self.assertIn("watcher.lock", os.listdir(home))

    def test_manual_relative_watcher_is_visible_to_the_watchdog(self):
        watcher, _home, _tools = self.start_watcher(relative=True)
        self.assertFalse((self.fleet_home / "fleetd-watch.out.log").exists())
        completed, payload = self.watchdog_once()
        self.assertEqual(payload["verdict"], "alive", completed.stderr)
        self.assertIn("identity pid", payload["detail"])
        self.assertIsNone(watcher.poll())
        watchdog_log = (self.fleet_home / "sidecar-watchdog.log").read_text(encoding="utf-8")
        self.assertNotIn("sidecar started", watchdog_log)

    def test_guard_reads_the_heartbeat_when_the_log_is_absent(self):
        self.start_watcher(relative=True)
        completed = self.run_tool("fleet_sidecar_guard.py", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["verdict"], "ok")
        self.assertEqual(len(report["sidecars"]), 1)
        self.assertEqual(report["sidecars"][0]["source"], "heartbeat")
        self.assertFalse((self.fleet_home / "fleetd-watch.out.log").exists())

    def test_heartbeat_only_identity_is_accepted_by_guard_and_lint(self):
        sleeper = self.start_sleeper()
        self.write_fake_heartbeat(sleeper.pid)
        completed = self.run_tool("fleet_sidecar_guard.py", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        guard = json.loads(completed.stdout)
        self.assertEqual(guard["verdict"], "ok")
        self.assertEqual(guard["sidecars"][0]["source"], "heartbeat")
        lint = self.lint_identity_json()
        codes = {finding["code"]: finding for finding in lint["findings"]}
        self.assertNotIn("sidecar-down", codes)
        self.assertNotIn("sidecar-stalled", codes)
        self.assertNotIn("watch-log-missing", codes)
        self.assertIsNone(sleeper.poll())

    def test_lint_flags_a_stalled_heartbeat_from_the_identity_file(self):
        sleeper = self.start_sleeper()
        self.write_fake_heartbeat(sleeper.pid, last_beat=time.time() - 3600)
        lint = self.lint_identity_json()
        findings = {finding["code"]: finding for finding in lint["findings"]}
        self.assertEqual(findings["sidecar-stalled"]["severity"], "P1")
        self.assertNotIn("sidecar-down", findings)

    def test_stalled_live_watcher_is_not_duplicated(self):
        sleeper = self.start_sleeper()
        self.write_fake_heartbeat(sleeper.pid, last_beat=time.time() - 3600)
        completed, payload = self.watchdog_once("--dry-run")
        self.assertEqual(payload["verdict"], "stalled", completed.stderr)
        self.assertIn("not starting a duplicate", payload["detail"])
        self.assertIsNone(sleeper.poll())
        watchdog_log = (self.fleet_home / "sidecar-watchdog.log").read_text(encoding="utf-8")
        self.assertNotIn("sidecar started", watchdog_log)

    def test_watchdog_rejects_a_heartbeat_with_a_reused_pid(self):
        self.write_fake_heartbeat(os.getpid(), created_at=time.time() - 3600)
        completed, result = self.watchdog_once("--dry-run")
        self.assertEqual(result["verdict"], "down", completed.stderr)
        self.assertIn("reused", result["detail"])

    def test_fresh_log_without_a_heartbeat_is_unverified_not_alive(self):
        # The old contract treated a fresh stdout log as a live watcher. Logs are
        # no longer identity: this is "evidence of an old watcher", so the
        # watchdog must not start a duplicate and must not call it alive.
        (self.fleet_home / "fleetd-watch.out.log").write_text("[x] fresh\n", encoding="utf-8")
        completed, payload = self.watchdog_once("--dry-run", expect=2)
        self.assertEqual(payload["verdict"], "unverified", completed.stderr)
        self.assertIn("restart once", payload["detail"])
        self.assertFalse((self.fleet_home / "heartbeat.json").exists())

    def test_watch_lock_without_a_heartbeat_is_unverified(self):
        handle = fleet_identity.acquire_lifetime_lock(
            fleet_identity.lock_path(self.fleet_home, "parse-reports"))
        try:
            completed, payload = self.watchdog_once("--dry-run", expect=2)
            self.assertEqual(payload["verdict"], "unverified", completed.stderr)
            self.assertIn("watch lock", payload["detail"])
        finally:
            fleet_identity.release_lifetime_lock(handle)

    def test_stopped_heartbeat_with_a_fresh_log_is_down(self):
        # A watcher that exited cleanly marks its heartbeat stopped. That is
        # definitive even while fleetd-watch.out.log is still fresh; else the
        # watchdog would refuse to restart it (found in the isolated
        # verify-bootstrap -Restart -Race run).
        self.write_fake_heartbeat(os.getpid(), state="stopped")
        (self.fleet_home / "fleetd-watch.out.log").write_text("[x] just stopped\n", encoding="utf-8")
        completed, payload = self.watchdog_once("--dry-run")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(payload["verdict"], "down", completed.stderr)
        self.assertIn("stopped", payload["detail"])

    def test_ambient_other_home_watcher_does_not_mask_our_missing_watcher(self):
        # Blocking 3 reproduced: another watcher (same checkout, another home)
        # used to make this home's probe return stalled. Identity is per home.
        other_home = self.root / "other-home"
        other_proc, _home, _tools = self.start_watcher(home=other_home)
        module = self.watchdog_module(home=self.fleet_home)
        verdict, detail = module.probe()
        self.assertEqual(verdict, "down", detail)
        self.assertIsNone(other_proc.poll())

    def test_external_checkout_path_with_spaces_is_not_our_watcher(self):
        # Blocking 1: a space in another checkout's absolute script path must not
        # make its watcher look like this home's watcher.
        spaced = self.root / "external checkout"
        spaced_tools = spaced / "tools"
        spaced_tools.mkdir(parents=True)
        for name in ("fleetd.py", "fleet_identity.py", "winspawn.py", "fleet_lifecycle.py"):
            shutil.copy2(str(TOOLS / name), str(spaced_tools / name))
        other_home = spaced / "home"
        other_proc, _home, _tools = self.start_watcher(
            home=other_home, tools=spaced_tools, relative=False)
        module = self.watchdog_module(home=self.fleet_home)
        verdict, detail = module.probe()
        self.assertEqual(verdict, "down", detail)
        # Our watcher starts and both homes report exactly their own identity.
        own_proc, _home, _tools = self.start_watcher(home=self.fleet_home)
        self.assertEqual(module.probe()[0], "alive")
        self.assertEqual(self.identity_status(self.fleet_home)["running"], ["parse-reports"])
        self.assertEqual(self.identity_status(other_home, spaced_tools)["running"], ["parse-reports"])
        self.assertNotEqual(self.read_heartbeat()["sid"],
                            self.read_heartbeat(other_home)["sid"])
        self.assertIsNone(own_proc.poll())
        self.assertIsNone(other_proc.poll())

    def test_per_home_parallel_watchers_each_have_one(self):
        home_a = self.root / "home-a"
        home_b = self.root / "home-b"
        proc_a, _, _ = self.start_watcher(home=home_a)
        proc_b, _, _ = self.start_watcher(home=home_b)
        self.assertNotEqual(proc_a.pid, proc_b.pid)
        status_a = self.identity_status(home_a)
        status_b = self.identity_status(home_b)
        self.assertEqual(status_a["running"], ["parse-reports"])
        self.assertEqual(status_b["running"], ["parse-reports"])
        self.assertEqual(status_a["watcher"]["pid"], proc_a.pid)
        self.assertEqual(status_b["watcher"]["pid"], proc_b.pid)
        self.assertIsNone(proc_a.poll())
        self.assertIsNone(proc_b.poll())
        self.assertTrue(self.identity_stop(home_a)["ok"])
        self.assertTrue(self.identity_stop(home_b)["ok"])
        self.assertIsNotNone(proc_a.wait(timeout=15))
        self.assertIsNotNone(proc_b.wait(timeout=15))

    def test_second_watcher_on_the_same_home_exits(self):
        first, _home, _tools = self.start_watcher()
        second = subprocess.run(
            [sys.executable, str(TOOLS / "fleetd.py"), "parse-reports", "--watch",
             "--interval", "0.4"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(second.returncode, 2, second.stderr)
        self.assertIn("another watcher", second.stderr)
        self.assertEqual(self.read_heartbeat()["pid"], first.pid)
        self.assertIsNone(first.poll())

    def test_identity_stop_refuses_an_unverified_home(self):
        handle = fleet_identity.acquire_lifetime_lock(
            fleet_identity.lock_path(self.fleet_home, "parse-reports"))
        try:
            result = self.identity_stop()
            self.assertFalse(result["ok"])
            refused = {item["alias"]: item for item in result["refused"]}
            self.assertIn("parse-reports", refused)
            self.assertEqual(refused["parse-reports"]["state"], "unverified")
        finally:
            fleet_identity.release_lifetime_lock(handle)

    # -- health monitor pidfile -----------------------------------------
    def test_monitor_once_never_creates_or_overwrites_the_pidfile(self):
        pidfile = self.fleet_home / "health-monitor.pid"
        first = self.run_tool("fleet_health_monitor.py", "--once")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertFalse(pidfile.exists())

        sleeper = self.start_sleeper()
        self.write_fake_pidfile("health-monitor", sleeper.pid)
        before = pidfile.read_bytes()
        second = self.run_tool("fleet_health_monitor.py", "--once")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(pidfile.read_bytes(), before)
        self.assertIsNone(sleeper.poll())

    def test_monitor_once_removes_a_dead_pidfile(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=10)
        self.write_fake_pidfile("health-monitor", dead.pid, created_at=0)
        completed = self.run_tool("fleet_health_monitor.py", "--once")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertFalse((self.fleet_home / "health-monitor.pid").exists())

    def test_monitor_stop_refuses_a_pid_it_cannot_verify(self):
        sleeper = self.start_sleeper()
        # A monitor-shaped payload that names a different script: live pid but
        # no matching identity => never kill.
        self.write_fake_pidfile("health-monitor", sleeper.pid, script=str(TOOLS / "fleetd.py"))
        completed = self.run_tool("fleet_health_monitor.py", "--stop")
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("refusing to kill", completed.stdout)
        self.assertIsNone(sleeper.poll())
        self.assertTrue((self.fleet_home / "health-monitor.pid").exists())

    def test_monitor_stop_refuses_a_legacy_numeric_pidfile(self):
        sleeper = self.start_sleeper()
        (self.fleet_home / "health-monitor.pid").write_text(str(sleeper.pid), encoding="ascii")
        completed = self.run_tool("fleet_health_monitor.py", "--stop")
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn("no verifiable identity", completed.stdout)
        self.assertIsNone(sleeper.poll())

    def test_monitor_once_leaves_a_legacy_pidfile_unverified(self):
        sleeper = self.start_sleeper()
        pidfile = self.fleet_home / "health-monitor.pid"
        pidfile.write_text(str(sleeper.pid), encoding="ascii")
        completed = self.run_tool("fleet_health_monitor.py", "--once")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(pidfile.read_text(encoding="ascii").strip(), str(sleeper.pid))
        self.assertIsNone(sleeper.poll())

    def test_monitor_claim_refuses_a_legacy_pidfile_in_the_audit_dir(self):
        # The pre-migration monitor wrote <repo>/state/ux-audit/health-monitor.pid.
        # That bare PID must not let a second monitor start next to the old one.
        sleeper = self.start_sleeper()
        self.audit_dir.mkdir(exist_ok=True)
        legacy = self.audit_dir / "health-monitor.pid"
        legacy.write_text(str(sleeper.pid), encoding="ascii")
        monitor = subprocess.run(
            [sys.executable, str(TOOLS / "fleet_health_monitor.py"), "--interval", "999"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(monitor.returncode, 2, monitor.stdout + monitor.stderr)
        self.assertIn("legacy", monitor.stdout)
        self.assertIn("restart", monitor.stdout)
        self.assertIsNone(sleeper.poll())
        self.assertFalse((self.fleet_home / "health-monitor.pid").exists())

    def test_monitor_once_leaves_a_legacy_audit_dir_pidfile(self):
        sleeper = self.start_sleeper()
        self.audit_dir.mkdir(exist_ok=True)
        legacy = self.audit_dir / "health-monitor.pid"
        legacy.write_text(str(sleeper.pid), encoding="ascii")
        completed = self.run_tool("fleet_health_monitor.py", "--once")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(legacy.read_text(encoding="ascii").strip(), str(sleeper.pid))
        self.assertIsNone(sleeper.poll())

    def test_monitor_claim_refuses_a_reused_legacy_pidfile(self):
        # Blocking 2: the decoy process mentions the monitor script on its
        # command line. Legacy numeric identity has no command-line matching any
        # more: it is unverified and the monitor refuses to start (exit 2) but
        # never kills the decoy.
        sleeper = self.start_sleeper(extra_args=(str(TOOLS / "fleet_health_monitor.py"),))
        pidfile = self.fleet_home / "health-monitor.pid"
        pidfile.write_text(str(sleeper.pid), encoding="ascii")
        monitor = subprocess.run(
            [sys.executable, str(TOOLS / "fleet_health_monitor.py"), "--interval", "999"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(monitor.returncode, 2, monitor.stdout + monitor.stderr)
        self.assertIn("already running", monitor.stdout)
        self.assertIn("restart once manually", monitor.stdout)
        self.assertIsNone(sleeper.poll())
        self.assertEqual(pidfile.read_text(encoding="ascii").strip(), str(sleeper.pid))
        status = self.identity_status()
        entry = next(item for item in status["sidecars"] if item["name"] == "health-monitor")
        self.assertEqual(entry["state"], "unverified")
        self.assertEqual(entry["source"], "pidfile-legacy")

    def test_monitor_stop_verifies_and_removes_the_pidfile(self):
        monitor = self.track(subprocess.Popen(
            [sys.executable, str(TOOLS / "fleet_health_monitor.py"), "--interval", "999"],
            env=self.env_for(self.fleet_home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))
        pidfile = self.fleet_home / "health-monitor.pid"
        self.assertTrue(self.wait_for(pidfile.exists, timeout=15.0), "monitor never wrote a pidfile")
        payload = json.loads(pidfile.read_text(encoding="utf-8"))
        self.assertEqual(payload["alias"], "health-monitor")
        self.assertEqual(payload["pid"], monitor.pid)
        completed = self.run_tool("fleet_health_monitor.py", "--stop")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIsNotNone(monitor.wait(timeout=15))
        self.assertFalse(pidfile.exists())

    def test_monitor_stop_accepts_an_interpreter_flag_before_the_script(self):
        monitor = self.track(subprocess.Popen(
            [sys.executable, "-u", str(TOOLS / "fleet_health_monitor.py"), "--interval", "999"],
            env=self.env_for(self.fleet_home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))
        pidfile = self.fleet_home / "health-monitor.pid"
        self.assertTrue(self.wait_for(pidfile.exists, timeout=15.0), "monitor never wrote a pidfile")
        completed = self.run_tool("fleet_health_monitor.py", "--stop")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIsNotNone(monitor.wait(timeout=15))
        self.assertFalse(pidfile.exists())

    def test_monitor_refuses_to_overwrite_a_live_pidfile(self):
        monitor = self.track(subprocess.Popen(
            [sys.executable, str(TOOLS / "fleet_health_monitor.py"), "--interval", "999"],
            env=self.env_for(self.fleet_home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ))
        pidfile = self.fleet_home / "health-monitor.pid"
        self.assertTrue(self.wait_for(pidfile.exists, timeout=15.0), "monitor never wrote a pidfile")
        before = json.loads(pidfile.read_text(encoding="utf-8"))
        second = self.run_tool("fleet_health_monitor.py", "--interval", "999")
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("already running", second.stdout)
        after = json.loads(pidfile.read_text(encoding="utf-8"))
        self.assertEqual(after["pid"], monitor.pid)
        self.assertEqual(after["createdAtEpoch"], before["createdAtEpoch"])
        self.assertIsNone(monitor.poll())

    # -- bootstrap ------------------------------------------------------
    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_reports_a_legacy_audit_dir_pidfile_unverified(self):
        # Upgrade path: the old monitor pidfile lives in state/ux-audit. A live
        # bare PID there must make bootstrap report unverified instead of
        # starting a second monitor.
        sleeper = self.start_sleeper(extra_args=(str(TOOLS / "fleet_health_monitor.py"),))
        self.audit_dir.mkdir(exist_ok=True)
        legacy = self.audit_dir / "health-monitor.pid"
        legacy.write_text(str(sleeper.pid), encoding="ascii")
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        entry = next(item for item in payload["sidecars"] if item["name"] == "health-monitor")
        self.assertEqual(entry["status"], "unverified")
        self.assertEqual(entry["source"], "pidfile-legacy")
        self.assertNotIn("health-monitor", list(payload["wouldStart"]))
        self.assertIn("health-monitor:unverified", list(payload["failed"]))
        self.assertIsNone(sleeper.poll())

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_dry_run_recognizes_a_manual_relative_watcher(self):
        self.start_watcher(relative=True)
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["dryRun"])
        self.assertIn("parse-reports", list(payload["alreadyRunning"]))
        self.assertNotIn("parse-reports", list(payload["wouldStart"]))
        entry = next(item for item in payload["sidecars"] if item["name"] == "parse-reports")
        self.assertEqual(entry["status"], "already-running")
        self.assertEqual(entry["source"], "heartbeat")
        self.assertEqual(int(entry["count"]), 1)
        self.assertTrue(payload["ok"])

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_reports_a_legacy_pidfile_unverified(self):
        sleeper = self.start_sleeper(extra_args=(str(TOOLS / "fleet_health_monitor.py"),))
        (self.fleet_home / "health-monitor.pid").write_text(str(sleeper.pid), encoding="ascii")
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertNotIn("health-monitor", list(payload["wouldStart"]))
        entry = next(item for item in payload["sidecars"] if item["name"] == "health-monitor")
        self.assertEqual(entry["status"], "unverified")
        self.assertNotIn("health-monitor", list(payload["alreadyRunning"]))
        self.assertIn("health-monitor:unverified", list(payload["failed"]))
        self.assertIsNone(sleeper.poll())

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_reports_an_unverified_watcher_without_heartbeat(self):
        # An old watcher that only left a fresh stdout log is unverified: the
        # bootstrap must neither adopt it nor start a second one.
        (self.fleet_home / "fleetd-watch.out.log").write_text("[x] old watcher\n", encoding="utf-8")
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        entry = next(item for item in payload["sidecars"] if item["name"] == "parse-reports")
        self.assertEqual(entry["status"], "unverified")
        self.assertNotIn("parse-reports", list(payload["alreadyRunning"]))
        self.assertNotIn("parse-reports", list(payload["wouldStart"]))
        self.assertIn("parse-reports:unverified", list(payload["failed"]))
        watchdog = next(item for item in payload["sidecars"] if item["name"] == "sidecar-watchdog")
        self.assertEqual(watchdog["status"], "unverified")
        self.assertEqual(watchdog["source"], "watcher-evidence")

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_reports_an_old_watchdog_log_unverified(self):
        # The base watchdog wrote no pidfile, only its own log. A fresh log is
        # evidence of an old resident watchdog; bootstrap must not start a second.
        (self.fleet_home / "sidecar-watchdog.log").write_text(
            "2026-11-28 00:00:00 sidecar alive\n", encoding="utf-8")
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 1, completed.stderr)
        payload = json.loads(completed.stdout)
        entry = next(item for item in payload["sidecars"] if item["name"] == "sidecar-watchdog")
        self.assertEqual(entry["status"], "unverified")
        self.assertEqual(entry["source"], "log")
        self.assertNotIn("sidecar-watchdog", list(payload["wouldStart"]))
        self.assertIn("sidecar-watchdog:unverified", list(payload["failed"]))

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_identity_stop_refuses_a_legacy_audit_dir_monitor(self):
        # README promises identity stop refuses an old bare pidfile. The legacy
        # location must be passed to collect_status, or stop reports ok while
        # the old monitor keeps running.
        sleeper = self.start_sleeper()
        self.audit_dir.mkdir(exist_ok=True)
        legacy = self.audit_dir / "health-monitor.pid"
        legacy.write_text(str(sleeper.pid), encoding="ascii")
        result = self.identity_stop()  # default audit dir comes from FLEET_AUDIT_DIR
        self.assertFalse(result["ok"])
        self.assertNotEqual(result["exitCode"], 0)
        refused = {item["alias"]: item for item in result["refused"]}
        self.assertIn("health-monitor", refused)
        self.assertEqual(refused["health-monitor"]["state"], "unverified")
        self.assertIsNone(sleeper.poll())

    def test_dead_old_version_heartbeat_does_not_block_a_restart(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=10)
        payload = fleet_identity.build_identity(
            "parse-reports", "watcher", str(self.fleet_home), str(TOOLS / "fleetd.py"),
            pid=dead.pid)
        payload["version"] = 1
        (self.fleet_home / "heartbeat.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        completed, result = self.watchdog_once("--dry-run")
        self.assertEqual(result["verdict"], "down", completed.stderr)

    def test_identity_stop_marks_watchdog_stopped_and_bootstrap_restarts(self):
        sleeper = self.start_sleeper()
        self.write_fake_pidfile("sidecar-watchdog", sleeper.pid)
        (self.fleet_home / "sidecar-watchdog.log").write_text(
            "2026-11-28 00:00:00 sidecar alive\n", encoding="utf-8")
        result = self.identity_stop()
        self.assertTrue(result["ok"], result)
        self.assertIsNotNone(sleeper.wait(timeout=15))
        status = self.identity_stop()  # second stop: identity is stopped, nothing to kill
        self.assertTrue(status["ok"], status)
        identity = self.identity_status()["watchdog"]
        self.assertEqual(identity["state"], "stopped")
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        payload = json.loads(completed.stdout)
        entry = next(item for item in payload["sidecars"] if item["name"] == "sidecar-watchdog")
        self.assertEqual(entry["status"], "would-start")
        self.assertNotIn("sidecar-watchdog", list(payload["alreadyRunning"]))

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_is_home_scoped(self):
        other_home = self.root / "other-home"
        other_proc, _home, _tools = self.start_watcher(home=other_home)
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(TOOLS / "fleet-bootstrap.ps1"), "-DryRun"],
            env=self.env_for(self.fleet_home), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(list(payload["alreadyRunning"]), [])
        self.assertIn("parse-reports", list(payload["wouldStart"]))
        self.assertIsNone(other_proc.poll())

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_second_run_is_idempotent_and_counts_one(self):
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", str(TOOLS / "fleet-bootstrap.ps1")]
        first = subprocess.run(command, env=self.env_for(self.fleet_home), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=180)
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        first_payload = json.loads(first.stdout)
        self.assertEqual(sorted(first_payload["started"]),
                         ["health-monitor", "parse-reports", "sidecar-watchdog"])
        second = subprocess.run(command, env=self.env_for(self.fleet_home), capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=180)
        self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
        second_payload = json.loads(second.stdout)
        self.assertEqual(list(second_payload["started"]), [])
        self.assertEqual(sorted(second_payload["alreadyRunning"]), sorted(first_payload["started"]))
        status = self.identity_status()
        self.assertEqual(sorted(status["running"]),
                         ["health-monitor", "parse-reports", "sidecar-watchdog"])
        self.assertEqual([], status["unverified"])
        stopped = self.identity_stop()
        self.assertTrue(stopped["ok"], stopped)

    @unittest.skipUnless(os.name == "nt", "bootstrap is Windows-only")
    def test_bootstrap_race_starts_exactly_one_of_each_sidecar(self):
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", str(TOOLS / "fleet-bootstrap.ps1")]
        first = subprocess.Popen(command, env=self.env_for(self.fleet_home), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        second = subprocess.Popen(command, env=self.env_for(self.fleet_home), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        out1, err1 = first.communicate(timeout=180)
        out2, err2 = second.communicate(timeout=180)
        self.assertEqual(first.returncode, 0, err1 + out1)
        self.assertEqual(second.returncode, 0, err2 + out2)
        starts = list(json.loads(out1)["started"]) + list(json.loads(out2)["started"])
        self.assertEqual(sorted(starts), ["health-monitor", "parse-reports", "sidecar-watchdog"])
        status = self.identity_status()
        self.assertEqual(sorted(status["running"]),
                         ["health-monitor", "parse-reports", "sidecar-watchdog"])
        self.assertEqual(status["unverified"], [])
        stopped = self.identity_stop()
        self.assertTrue(stopped["ok"], stopped)


if __name__ == "__main__":
    unittest.main()
