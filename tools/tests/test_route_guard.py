"""T216: commander route drift guard.

`state.commanderSessionId` is the single source of truth for the commander
session; `targets.lead` and `targets.commander` are aliases that must resolve
to it. When the commander moved from session-8649786c to session-42f30fe5 the
alias table kept the retired id, so heartbeats and notifications kept aiming at
an offline session. These tests pin the check that catches that drift.
"""
import argparse
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import fleetd  # noqa: E402
import fleet_targets_sync  # noqa: E402


class CommanderRouteTests(unittest.TestCase):
    def test_matching_aliases_have_no_issues(self):
        state = {"version": 2, "commanderSessionId": "session-commander", "tasks": []}
        targets = {"lead": "session-commander", "commander": "session-commander"}
        self.assertEqual(fleetd.commander_route_issues(state, targets), [])

    def test_session_prefix_and_bare_id_are_the_same_session(self):
        state = {"commanderSessionId": "session-commander", "tasks": []}
        targets = {"lead": "commander", "commander": "session-commander"}
        self.assertEqual(fleetd.commander_route_issues(state, targets), [])

    def test_stale_lead_is_reported(self):
        state = {"commanderSessionId": "session-new", "tasks": []}
        targets = {"lead": "session-old", "commander": "session-new"}
        issues = fleetd.commander_route_issues(state, targets)
        self.assertEqual(len(issues), 1)
        self.assertIn("targets.lead=session-old", issues[0])
        self.assertIn("session-new", issues[0])

    def test_missing_commander_alias_is_reported(self):
        state = {"commanderSessionId": "session-commander", "tasks": []}
        targets = {"lead": "session-commander"}
        issues = fleetd.commander_route_issues(state, targets)
        self.assertEqual(len(issues), 1)
        self.assertIn("targets.commander is missing", issues[0])

    def test_empty_commander_state_is_reported(self):
        issues = fleetd.commander_route_issues({"tasks": []}, {})
        self.assertEqual(issues, ["state.commanderSessionId is empty"])

    def test_targets_check_cli_exit_codes_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            home.mkdir()
            targets = root / "targets.json"
            saved = (fleetd.HOME, fleetd.TARGETS_FILE)
            self.addCleanup(lambda: (setattr(fleetd, "HOME", saved[0]),
                                     setattr(fleetd, "TARGETS_FILE", saved[1])))
            fleetd.HOME = str(home)
            fleetd.TARGETS_FILE = str(targets)
            (home / "state.json").write_text(json.dumps({
                "version": 2, "commanderSessionId": "session-commander",
                "tasks": [], "briefings": {}, "hiddenSessions": [],
            }), encoding="utf-8")
            targets.write_text(json.dumps({
                "lead": "session-commander", "commander": "session-commander",
            }), encoding="utf-8")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = fleetd.command_targets(argparse.Namespace(check=True, json=True))
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["issues"], [])

            targets.write_text(json.dumps({
                "lead": "session-retired", "commander": "session-commander",
            }), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = fleetd.command_targets(argparse.Namespace(check=True, json=True))
            self.assertEqual(code, 2)
            payload = json.loads(out.getvalue())
            self.assertFalse(payload["ok"])
            self.assertIn("targets.lead=session-retired", payload["issues"][0])

    def test_desired_targets_overwrites_stale_commander_aliases(self):
        """targets-sync must overwrite old routing aliases with state.commander."""
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            (home / "state.json").write_text(json.dumps({
                "version": 2, "commanderSessionId": "session-new",
                "tasks": [], "briefings": {}, "hiddenSessions": [],
            }), encoding="utf-8")
            saved = fleetd.HOME
            self.addCleanup(setattr, fleetd, "HOME", saved)
            fleetd.HOME = str(home)
            wanted, _skipped = fleet_targets_sync.desired_targets({
                "lead": "session-old", "commander": "session-old",
                "keep-route": "session-keep",
            })
        self.assertEqual(wanted["lead"], "session-new")
        self.assertEqual(wanted["commander"], "session-new")
        self.assertEqual(wanted["keep-route"], "session-keep")


if __name__ == "__main__":
    unittest.main()
