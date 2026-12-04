"""Legacy watch.lock must never authorize a second resident watcher."""
import os
import sys
import pathlib
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import fleetd  # noqa: E402


class WatchLockTest(unittest.TestCase):
    def test_live_legacy_pid_without_cmdline_is_not_stale(self):
        # A live pre-T200 pid has no cmdline and does not hold watch.instance.lock;
        # refusing start is the only safe default.
        self.assertIsNone(fleetd._watch_lock_stale_reason({"pid": os.getpid(), "cmdline": ""}))

    def test_dead_pid_is_stale(self):
        reason = fleetd._watch_lock_stale_reason({"pid": 999999, "cmdline": "fleetd watch"})
        self.assertIsNotNone(reason)
        self.assertIn("not alive", reason)

    def test_dashboard_cmdline_is_not_stale(self):
        self.assertIsNone(fleetd._watch_lock_stale_reason(
            {"pid": os.getpid(), "cmdline": "python tools/fleetd.py watch"}))
