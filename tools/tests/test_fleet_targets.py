"""Tests for `tools/fleet_targets.py` (runtime registry validate / init).

Run:  python -m pytest tools/tests -q

The registry is runtime state, but its *shape* lives in the repo. These tests
pin the contract the validator promises: required fields, types, alias shape,
placeholder warnings, strict mode, and an init that never silently overwrites a
live target file.
"""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleet_targets  # noqa: E402
from fleet_adapters import gitlab as gitlab_adapter  # noqa: E402

TEMPLATE = TOOLS.parent / "examples" / "targets.example.json"


def _workspace(**overrides):
    workspace = {
        "name": "workspace-a",
        "path": "/home/you/code/repo-a",
        "session": "worker-a",
        "worker": "worker-a",
        "mrs": [{"project": "acme/web", "iid": "12"}],
        "notify": "lead",
        "heartbeat_minutes": 10,
    }
    workspace.update(overrides)
    return workspace


class FleetTargetsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_cli(self, argv):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = fleet_targets.main(argv)
        return code, stdout.getvalue()

    def isolated_env(self, **overrides):
        """A clean env so both resolvers see the same precedence inputs."""
        env = {
            key: value
            for key, value in os.environ.items()
            if key
            not in {
                "FLEET_WORKSPACE",
                "FLEET_HOME",
                "DSH_HOME",
                "FLEET_WORKSPACES_FILE",
                "FLEET_CONFIG",
            }
        }
        env.update({key: str(value) for key, value in overrides.items()})
        return env

    def fleetd_registry_path(self, env):
        """Ask the real consumer (fleetd) for the registry path under `env`."""
        code = (
            "import sys; sys.path.insert(0, %r); import fleetd; "
            "print(fleetd.workspace_registry_path())" % str(TOOLS)
        )
        completed = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return pathlib.Path(completed.stdout.strip())

    def watch_workspace_count(self, env):
        """Ask the watch config entry point how many workspaces it sees."""
        code = (
            "import sys; sys.path.insert(0, %r); import fleetd; "
            "print(len(fleetd._workspaces_config().get('workspaces') or []))"
            % str(TOOLS)
        )
        completed = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return int(completed.stdout.strip())

    # -- template ---------------------------------------------------------
    def test_shipped_template_is_structurally_valid(self):
        result = fleet_targets.validate_file(str(TEMPLATE))
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["workspaces"], 2)
        # Placeholders are warnings, not errors: `init` must be able to write it.
        self.assertTrue(any("<absolute-path" in item for item in result["warnings"]))
        self.assertEqual(result["errors"], [])

    # -- required / type --------------------------------------------------
    def test_missing_workspaces_is_an_error(self):
        result = fleet_targets.validate_targets({})
        self.assertIn("缺少必填字段 workspaces", result["errors"])

    def test_workspaces_must_be_a_list(self):
        result = fleet_targets.validate_targets({"workspaces": {}})
        self.assertTrue(any("workspaces" in item and "数组" in item for item in result["errors"]))

    def test_empty_workspaces_is_a_warning(self):
        result = fleet_targets.validate_targets({"workspaces": []})
        self.assertEqual(result["errors"], [])
        self.assertTrue(any("为空" in item for item in result["warnings"]))

    def test_required_workspace_fields(self):
        result = fleet_targets.validate_targets({"workspaces": [{"mrs": []}]})
        text = "\n".join(result["errors"])
        for field in ("name", "path", "session"):
            self.assertIn(field, text)

    def test_wrong_field_types_are_errors(self):
        result = fleet_targets.validate_targets(
            {"workspaces": [{"name": 7, "path": ["/tmp"], "session": None}]}
        )
        self.assertEqual(len([item for item in result["errors"] if ".name:" in item]), 1)
        self.assertEqual(len([item for item in result["errors"] if ".path:" in item]), 1)
        self.assertEqual(len([item for item in result["errors"] if ".session:" in item]), 1)

    def test_stale_minutes_must_be_positive_number(self):
        for value in ("20", 0, -1, True):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace()], "stale_minutes": value}
            )
            self.assertTrue(result["errors"], "stale_minutes=%r should fail" % (value,))
        result = fleet_targets.validate_targets(
            {"workspaces": [_workspace()], "stale_minutes": 5}
        )
        self.assertEqual(result["errors"], [])

    # -- aliases / heartbeat / mrs ---------------------------------------
    def test_notify_and_worker_accept_alias_or_session_id(self):
        for value in ("lead", "t01", "session-00000000-0000-0000-0000-000000000000"):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace(notify=value, worker=value)]}
            )
            self.assertEqual(result["errors"], [], value)

    def test_alias_shape_rejects_spaces_and_paths(self):
        for value in ("lead please", "C:" + "\\work\\repo", "/tmp" + "/worker", ""):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace(notify=value)]}
            )
            self.assertTrue(result["errors"], "notify=%r should fail" % (value,))

    def test_heartbeat_minutes_range_and_type(self):
        for value in ("10", True, -1):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace(heartbeat_minutes=value)]}
            )
            self.assertTrue(result["errors"], "heartbeat_minutes=%r should fail" % (value,))
        for value in (0, 10, 2.5, 1440):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace(heartbeat_minutes=value)]}
            )
            self.assertEqual(result["errors"], [], value)

    def test_mrs_require_valid_project_and_positive_iid(self):
        bad = [
            {"project": "", "iid": "12"},
            {"project": "https://gitlab.example.com/acme/web", "iid": "12"},
            {"project": "acme/web", "iid": "abc"},
            {"project": "acme/web", "iid": 0},
            {"project": "acme/web", "iid": True},
        ]
        for mr in bad:
            result = fleet_targets.validate_targets({"workspaces": [_workspace(mrs=[mr])]})
            self.assertTrue(result["errors"], "mr=%r should fail" % (mr,))
        result = fleet_targets.validate_targets(
            {"workspaces": [_workspace(mrs=[{"project": "acme/web", "iid": 12}])]}
        )
        self.assertEqual(result["errors"], [])

    def test_iid_must_be_raw_ascii_digits(self):
        for value in (" 12", "12 ", "²", "1²", "+12", "12.0", "١٢"):
            result = fleet_targets.validate_targets(
                {"workspaces": [_workspace(mrs=[{"project": "acme/web", "iid": value}])]}
            )
            self.assertTrue(result["errors"], "iid=%r should fail" % (value,))

    def test_string_iid_is_normalised_for_the_watch_spec(self):
        data = {
            "workspaces": [
                _workspace(mrs=[{"project": "acme/web", "iid": "0012"}])
            ]
        }
        result = fleet_targets.validate_targets(data)
        self.assertEqual(result["errors"], [])
        iid = data["workspaces"][0]["mrs"][0]["iid"]
        self.assertEqual(iid, 12)
        parsed = gitlab_adapter.parse_object("mr=%s!%s" % ("acme/web", iid))
        self.assertEqual(parsed["iid"], "12")
        self.assertEqual(parsed["object"], "mr:acme/web!12")

    def test_init_writes_normalised_iid(self):
        template = self.write(
            "template.json",
            {"workspaces": [_workspace(mrs=[{"project": "acme/web", "iid": "0012"}])]},
        )
        dest = self.root / "state" / "fleet_watch" / "targets.json"
        code, _ = self.run_cli(
            ["init", "--template", str(template), "--dest", str(dest), "--json"]
        )
        self.assertEqual(code, 0)
        on_disk = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["workspaces"][0]["mrs"][0]["iid"], 12)

    def test_duplicate_mr_is_a_warning(self):
        mrs = [
            {"project": "acme/web", "iid": "12"},
            {"project": "acme/web", "iid": 12},
        ]
        result = fleet_targets.validate_targets({"workspaces": [_workspace(mrs=mrs)]})
        self.assertEqual(result["errors"], [])
        self.assertTrue(any("重复" in item for item in result["warnings"]))

    # -- unknown / placeholder / strict ----------------------------------
    def test_unknown_fields_warn_and_strict_promotes_them(self):
        path = self.write(
            "targets.json",
            {
                "workspaces": [_workspace()],
                "extra": True,
                "_doc": {"ignored": "yes"},
            },
        )
        relaxed = fleet_targets.validate_file(str(path))
        self.assertTrue(relaxed["ok"])
        self.assertTrue(any("extra" in item for item in relaxed["warnings"]))
        self.assertFalse(any("_doc" in item for item in relaxed["warnings"]))
        strict = fleet_targets.validate_file(str(path), strict=True)
        self.assertFalse(strict["ok"])
        self.assertTrue(any("extra" in item for item in strict["errors"]))

    def test_placeholder_is_a_warning_that_strict_rejects(self):
        result = fleet_targets.validate_file(str(TEMPLATE), strict=True)
        self.assertFalse(result["ok"])
        self.assertTrue(any("占位符" in item for item in result["errors"]))

    # -- file handling ----------------------------------------------------
    def test_invalid_json_and_missing_file_are_errors(self):
        broken = self.write("broken.json", "{not json")
        result = fleet_targets.validate_file(str(broken))
        self.assertFalse(result["ok"])
        self.assertTrue(any("JSON" in item for item in result["errors"]))
        missing = fleet_targets.validate_file(str(self.root / "missing.json"))
        self.assertFalse(missing["ok"])
        self.assertTrue(any("无法读取" in item for item in missing["errors"]))

    def test_cli_json_shape_and_exit_codes(self):
        code, output = self.run_cli(["validate", str(TEMPLATE), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["workspaces"], 2)
        self.assertEqual(payload["action"], "validate")

        bad = self.write("bad.json", {"workspaces": [{"name": "x"}]})
        code, output = self.run_cli(["validate", str(bad), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["ok"])

    # -- init -------------------------------------------------------------
    def test_init_writes_template_and_refuses_to_overwrite(self):
        dest = self.root / "state" / "fleet_watch" / "targets.json"
        code, output = self.run_cli(["init", "--dest", str(dest), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertTrue(payload["created"])
        self.assertEqual(payload["workspaces"], 2)
        on_disk = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(len(on_disk["workspaces"]), 2)

        code, output = self.run_cli(["init", "--dest", str(dest), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["created"])
        self.assertEqual(json.loads(dest.read_text(encoding="utf-8")), on_disk)

        code, _ = self.run_cli(["init", "--dest", str(dest), "--force", "--json"])
        self.assertEqual(code, 0)

    def test_init_leaves_no_temp_files(self):
        dest = self.root / "state" / "fleet_watch" / "targets.json"
        self.run_cli(["init", "--dest", str(dest), "--json"])
        leftovers = [item.name for item in dest.parent.iterdir() if item.name != dest.name]
        self.assertEqual(leftovers, [])

    def test_init_rejects_invalid_template_without_writing(self):
        template = self.write("template.json", {"workspaces": [{"name": "x"}]})
        dest = self.root / "state" / "fleet_watch" / "targets.json"
        code, output = self.run_cli(
            ["init", "--template", str(template), "--dest", str(dest), "--json"]
        )
        self.assertEqual(code, 1)
        payload = json.loads(output)
        self.assertTrue(payload["errors"])
        self.assertFalse(dest.exists())

    # fleetd 子进程的默认根在 POSIX runner 上与 Windows 不同，这些用例只在 Windows 有意义
    @unittest.skipUnless(os.name == "nt", "Windows path semantics")
    def test_default_dest_matches_fleetd_with_config_paths(self):
        if os.name != "nt":
            self.skipTest("fleetd 默认根在 POSIX runner 上与 Windows 不同")
        config = self.write(
            "config.json",
            {
                "core": {
                    "home": str(self.root / "home"),
                    "workspace": str(self.root / "workspace"),
                },
                "runner": {"dsh_home": str(self.root / "dsh")},
            },
        )
        env = self.isolated_env(FLEET_CONFIG=str(config))
        with mock.patch.dict(os.environ, env, clear=True):
            ours = fleet_targets.default_dest()
        expected = self.root / "workspace" / "state" / "fleet_watch" / "targets.json"
        self.assertEqual(pathlib.Path(ours), expected)
        if os.name == "nt":  # fleetd 默认根在 POSIX runner 上不同
            self.assertEqual(self.fleetd_registry_path(env), expected)

    def test_default_dest_honours_workspaces_file_and_matches_fleetd(self):
        custom = self.root / "custom" / "targets.json"
        env = self.isolated_env(FLEET_WORKSPACES_FILE=str(custom))
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(pathlib.Path(fleet_targets.default_dest()), custom)
        self.assertEqual(self.fleetd_registry_path(env), custom)

    # fleetd 子进程的默认根在 POSIX runner 上与 Windows 不同，这些用例只在 Windows 有意义
    @unittest.skipUnless(os.name == "nt", "Windows path semantics")
    def test_init_writes_where_watch_reads_with_workspaces_file(self):
        if os.name != "nt":
            self.skipTest("fleetd 默认根在 POSIX runner 上与 Windows 不同")
        custom = self.root / "custom" / "targets.json"
        env = self.isolated_env(
            FLEET_WORKSPACES_FILE=str(custom),
            FLEET_CONFIG=str(self.root / "missing.json"),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            code, _ = self.run_cli(["init", "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(custom.exists())
        if os.name == "nt":
            self.assertEqual(self.watch_workspace_count(env), 2)

    def test_validate_expands_tilde_like_init(self):
        home = self.root / "home"
        home.mkdir()
        (home / "targets.json").write_text(
            json.dumps({"workspaces": [_workspace()]}), encoding="utf-8"
        )
        with mock.patch.dict(
            os.environ, {"HOME": str(home), "USERPROFILE": str(home)}, clear=False
        ):
            result = fleet_targets.validate_file("~/targets.json")
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(pathlib.Path(result["path"]), home / "targets.json")

    def test_trailing_newlines_are_rejected_everywhere(self):
        path = self.write(
            "targets.json",
            {
                "workspaces": [
                    _workspace(
                        name="workspace-a\n",
                        session="worker-a\n",
                        worker="worker-a\n",
                        notify="lead\n",
                        deploy_branch="main\n",
                        mrs=[{"project": "acme/web\n", "iid": "12"}],
                    )
                ]
            },
        )
        result = fleet_targets.validate_file(str(path), strict=True)
        messages = "\n".join(result["errors"])
        for field in (".name", ".session", ".worker", ".notify", ".deploy_branch", ".project"):
            self.assertIn(field, messages)

    # fleetd 子进程的默认根在 POSIX runner 上与 Windows 不同，这些用例只在 Windows 有意义
    @unittest.skipUnless(os.name == "nt", "Windows path semantics")
    def test_default_dest_expands_tilde_workspaces_file(self):
        if os.name != "nt":
            self.skipTest("fleetd 默认根在 POSIX runner 上与 Windows 不同")
        home = self.root / "home"
        home.mkdir()
        env = self.isolated_env(
            FLEET_WORKSPACES_FILE="~/custom/targets.json",
            HOME=str(home),
            USERPROFILE=str(home),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            ours = fleet_targets.default_dest()
        expected = home / "custom" / "targets.json"
        self.assertEqual(pathlib.Path(ours), expected)
        if os.name == "nt":  # fleetd 默认根在 POSIX runner 上不同
            self.assertEqual(self.fleetd_registry_path(env), expected)

    # fleetd 子进程的默认根在 POSIX runner 上与 Windows 不同，这些用例只在 Windows 有意义
    @unittest.skipUnless(os.name == "nt", "Windows path semantics")
    def test_default_dest_falls_back_to_fleet_home(self):
        if os.name != "nt":
            self.skipTest("fleetd 默认根在 POSIX runner 上与 Windows 不同")
        env = self.isolated_env(
            FLEET_CONFIG=str(self.root / "missing.json"),
            FLEET_HOME=str(self.root / "fleet"),
        )
        with mock.patch.dict(os.environ, env, clear=True):
            ours = fleet_targets.default_dest()
        expected = self.root / "fleet" / "state" / "fleet_watch" / "targets.json"
        self.assertEqual(pathlib.Path(ours), expected)
        if os.name == "nt":  # fleetd 默认根在 POSIX runner 上不同
            self.assertEqual(self.fleetd_registry_path(env), expected)

    def test_review_gate_is_supported_by_strict_validation(self):
        path = self.write(
            "targets.json", {"workspaces": [_workspace(review_gate=False)]}
        )
        result = fleet_targets.validate_file(str(path), strict=True)
        self.assertTrue(result["ok"], result["errors"])

        bad = self.write(
            "bad.json", {"workspaces": [_workspace(review_gate="no")]}
        )
        result = fleet_targets.validate_file(str(bad))
        self.assertTrue(any("review_gate" in item for item in result["errors"]))


    def test_beat_notify_key_validates(self):
        """`fleetd beat --config` writes this key, so validate --strict must accept it."""
        for policy in ("off", "dead-only", "all", "none", "on"):
            data = {"stale_minutes": 20, "beat_notify": policy,
                    "workspaces": [_workspace()]}
            result = fleet_targets.validate_targets(data)
            self.assertEqual(result["errors"], [], policy)
            self.assertEqual(result["warnings"], [], policy)
        bad = fleet_targets.validate_targets({"beat_notify": "sometimes", "workspaces": []})
        self.assertTrue(any("beat_notify" in error for error in bad["errors"]), bad)

    def test_beat_notify_contract_matches_fleetd(self):
        """The validator and the writer must accept exactly the same values."""
        sys.path.insert(0, str(TOOLS))
        import fleetd

        self.assertEqual(set(fleet_targets.BEAT_NOTIFY_VALUES),
                         set(fleetd.BEAT_NOTIFY_MODES))
        self.assertEqual(fleet_targets.BEAT_NOTIFY_ALIASES, fleetd.BEAT_NOTIFY_ALIASES)

    def test_template_beat_notify_is_valid(self):
        data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        self.assertIn(data.get("beat_notify"), fleet_targets.BEAT_NOTIFY_VALUES)


if __name__ == "__main__":
    unittest.main()
