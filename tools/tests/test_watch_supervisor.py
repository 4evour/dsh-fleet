"""T216: the resident `fleetd watch` must be supervised and restarted fast.

The supervisor is `tools/sidecar-watchdog.py`; these tests import it in-process
with every path pointed at a temporary tree, so no real watch, sidecar or
process table is touched. One subprocess test exercises the `--once --dry-run`
CLI wiring (including UTF-8 output on a cp936 console).
"""
import importlib.util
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
WATCHDOG = TOOLS / "sidecar-watchdog.py"

DASHBOARD_CMDLINE = '"py.exe" D:\\dsh-fleet\\tools\\fleetd.py watch --notify lead --interval 30'


def load_watchdog():
    spec = importlib.util.spec_from_file_location("sidecar_watchdog_t216", WATCHDOG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WatchSupervisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wd = load_watchdog()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "fleet-home"
        self.home.mkdir()
        self.workspace = self.root / "workspace"
        self.state = self.workspace / "state" / "fleet_watch"
        self.state.mkdir(parents=True)
        names = (
            "FLEET_HOME", "LOG", "OUT", "ERR", "WATCH_WORKSPACE", "WATCH_STATE_DIR",
            "WATCH_PIDFILE", "WATCH_LOCKFILE", "WATCH_LOGFILE", "WATCH_SUPERVISOR_LOG",
            "WATCH_STDERR_LOG",
        )
        self._saved = {name: getattr(self.wd, name) for name in names}
        self.addCleanup(self._restore)
        self.wd.FLEET_HOME = str(self.home)
        self.wd.LOG = str(self.home / "sidecar-watchdog.log")
        self.wd.OUT = str(self.home / "fleetd-watch.out.log")
        self.wd.ERR = str(self.home / "fleetd-watch.err.log")
        self.wd.WATCH_WORKSPACE = str(self.workspace)
        self.wd.WATCH_STATE_DIR = str(self.state)
        self.wd.WATCH_PIDFILE = str(self.state / "watch.pid")
        self.wd.WATCH_LOCKFILE = str(self.state / "watch.lock")
        self.wd.WATCH_LOGFILE = str(self.state / "watch.log")
        self.wd.WATCH_SUPERVISOR_LOG = str(self.state / "watch-supervisor.log")
        self.wd.WATCH_STDERR_LOG = str(self.state / "watch.stderr.log")

    def _restore(self):
        for name, value in self._saved.items():
            setattr(self.wd, name, value)

    # -- fixtures -------------------------------------------------------
    def write_pid(self, pid):
        (self.state / "watch.pid").write_text(str(pid), encoding="utf-8")

    def write_lock(self, pid, cmdline=DASHBOARD_CMDLINE):
        payload = {"pid": pid, "cmdline": cmdline, "startedAt": "2026-12-03T10:00:00+08:00"}
        (self.state / "watch.lock").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def touch_log(self, age=0.0):
        path = self.state / "watch.log"
        path.write_text("cycle\n", encoding="utf-8")
        if age:
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))

    def log_text(self):
        path = self.home / "sidecar-watchdog.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    # -- probe ----------------------------------------------------------
    def test_no_pid_is_down(self):
        verdict, detail = self.wd.probe_watch()
        self.assertEqual(verdict, "down")
        self.assertIn("no watch pid", detail)

    def test_dead_pid_is_down(self):
        self.write_pid(999999)
        self.write_lock(999999)
        self.touch_log()
        verdict, detail = self.wd.probe_watch()
        self.assertEqual(verdict, "down")
        self.assertIn("not alive", detail)

    def test_alive_pid_with_foreign_cmdline_is_unverified_not_restarted(self):
        pid = os.getpid()
        self.write_pid(pid)
        self.write_lock(pid, '"py.exe" D:\\dsh-fleet\\tools\\fleetd.py parse-reports --watch')
        self.touch_log()
        verdict, _detail = self.wd.probe_watch()
        self.assertEqual(verdict, "unverified")

    def test_alive_fleetd_watch_is_alive(self):
        pid = os.getpid()
        self.write_pid(pid)
        self.write_lock(pid)
        self.touch_log(age=5)
        verdict, detail = self.wd.probe_watch()
        self.assertEqual(verdict, "alive")
        self.assertIn("pid=", detail)
        self.assertIn("log_age=", detail)

    def test_quoted_fleetd_watch_path_with_spaces_is_alive(self):
        pid = os.getpid()
        self.write_pid(pid)
        self.write_lock(
            pid,
            '"C:\\Program Files\\Python\\python.exe" '
            '"D:\\my fleet\\tools\\fleetd.py" watch --notify lead')
        self.touch_log(age=5)
        verdict, _detail = self.wd.probe_watch()
        self.assertEqual(verdict, "alive")

    def test_alive_but_frozen_log_is_stalled(self):
        pid = os.getpid()
        self.write_pid(pid)
        self.write_lock(pid)
        self.touch_log(age=self.wd.WATCH_STALE_SECONDS + 30)
        verdict, detail = self.wd.probe_watch()
        self.assertEqual(verdict, "stalled")
        self.assertIn("watch.log", detail)

    # -- decisions ------------------------------------------------------
    def test_alive_watch_is_not_started(self):
        pid = os.getpid()
        self.write_pid(pid)
        self.write_lock(pid)
        self.touch_log()
        with mock.patch.object(self.wd, "start_watch") as start:
            self.assertEqual(self.wd.decide_watch(False, 0), 0)
        start.assert_not_called()

    def test_down_watch_is_restarted_after_short_grace(self):
        fake_time = mock.Mock()
        with mock.patch.object(self.wd, "probe_watch",
                               side_effect=[("down", "watch pid=1 not alive"),
                                            ("down", "watch pid=1 not alive")]), \
                mock.patch.object(self.wd, "start_watch", return_value=4242) as start, \
                mock.patch.object(self.wd, "wait_for_watch_ready", return_value=True), \
                mock.patch.object(self.wd, "time", fake_time):
            self.assertEqual(self.wd.decide_watch(False, 0), 0)
            fake_time.sleep.assert_called_with(self.wd.WATCH_CONFIRM_DELAY_SECONDS)
        start.assert_called_once_with()
        self.assertIn("watch started pid=4242", self.log_text())
        # Detection + grace is well inside the 60 s T216 budget.
        self.assertLessEqual(self.wd.CHECK_INTERVAL_SECONDS + self.wd.WATCH_CONFIRM_DELAY_SECONDS, 60)

    def test_watch_that_recovers_during_grace_is_not_started(self):
        with mock.patch.object(self.wd, "probe_watch",
                               side_effect=[("down", "gone"), ("alive", "back")]), \
                mock.patch.object(self.wd, "start_watch") as start, \
                mock.patch.object(self.wd, "time", mock.Mock()):
            self.assertEqual(self.wd.decide_watch(False, 0), 0)
        start.assert_not_called()
        self.assertIn("liveness changed before start", self.log_text())

    def test_dry_run_never_starts(self):
        with mock.patch.object(self.wd, "probe_watch", return_value=("down", "gone")), \
                mock.patch.object(self.wd, "start_watch") as start:
            self.assertEqual(self.wd.decide_watch(True, 0), 1)
        start.assert_not_called()
        self.assertIn("dry-run: would start watch now", self.log_text())

    def test_start_watch_launches_fleetd_watch_with_utf8_and_lock(self):
        with mock.patch.object(self.wd, "popen_hidden") as spawned:
            spawned.return_value = mock.Mock(pid=4321)
            pid = self.wd.start_watch()
        self.assertEqual(pid, 4321)
        argv = spawned.call_args[0][0]
        self.assertTrue(any(str(item).endswith("fleetd.py") for item in argv))
        self.assertIn("watch", argv)
        self.assertIn("--notify", argv)
        self.assertIn("lead", argv)
        kwargs = spawned.call_args.kwargs
        self.assertEqual(kwargs["env"]["PYTHONUTF8"], "1")
        self.assertEqual(kwargs["env"]["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(kwargs["cwd"], str(self.workspace))

    def test_log_survives_a_broken_console(self):
        with mock.patch("builtins.print", side_effect=OSError("console closed")):
            self.wd.log("still written")  # must not raise
        self.assertIn("still written", self.log_text())

    def test_once_cli_reports_down_watch_as_json(self):
        env = dict(os.environ)
        env["FLEET_HOME"] = str(self.home)
        env["FLEET_WORKSPACE"] = str(self.workspace)
        env.pop("PYTHONPATH", None)
        completed = subprocess.run(
            [sys.executable, str(WATCHDOG), "--once", "--dry-run"],
            capture_output=True, timeout=60, env=env)
        self.assertIn(completed.returncode, (0, 2), completed.stderr)
        text = completed.stdout.decode("utf-8", "replace")
        payload = json.loads([line for line in text.splitlines() if line.strip()][-1])
        self.assertEqual(payload["watchVerdict"], "down")
        self.assertEqual(payload["watchDownStreak"], 1)


if __name__ == "__main__":
    unittest.main()
