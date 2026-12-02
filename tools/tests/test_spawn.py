"""Unit tests for the fleetd "spawn a new session" bridge.

Run:  python -m unittest discover -s tools/tests -p "test_*.py" -v

The host plugin half is covered by node --test (tests/host.test.mjs). These
tests cover the CLI half: request validation, queue/result file parsing and the
full spawn -> wait result -> verify addressable -> register path with a fake
host (no DSH, no real session, no network).
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


class SpawnTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name)
        self._saved = {
            "HOME": fleetd.HOME,
            "SPAWN_QUEUE": fleetd.SPAWN_QUEUE,
            "SPAWN_RESULT": fleetd.SPAWN_RESULT,
            "SPAWN_PENDING": fleetd.SPAWN_PENDING,
            "TARGETS_FILE": fleetd.TARGETS_FILE,
            "SESSIONS": fleetd.SESSIONS,
        }
        fleetd.HOME = str(self.home)
        fleetd.SPAWN_QUEUE = str(self.home / "spawn-queue.jsonl")
        fleetd.SPAWN_RESULT = str(self.home / "spawn-result.jsonl")
        fleetd.SPAWN_PENDING = str(self.home / "spawn-pending.jsonl")
        fleetd.TARGETS_FILE = str(self.home / "targets.json")
        fleetd.SESSIONS = str(self.home / "sessions")
        self.addCleanup(self._restore)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    def spawn_args(self, **overrides):
        values = dict(
            alias="t16",
            cwd=str(self.home),
            title="T16 新子对话",
            prompt="开始干活",
            prompt_file=None,
            reuse_session_id=None,
            request_id=None,
            timeout=2.0,
            address_timeout=1.0,
            poll=0.01,
            force=False,
            dry_run=False,
            json=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def read_queue(self):
        path = pathlib.Path(fleetd.SPAWN_QUEUE)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def write_targets(self, targets):
        pathlib.Path(fleetd.TARGETS_FILE).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(fleetd.TARGETS_FILE).write_text(json.dumps(targets), encoding="utf-8")

    def read_targets(self):
        return json.loads(pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))

    def wait_for_reservation(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pathlib.Path(fleetd.TARGETS_FILE).exists() and self.read_targets():
                return True
            time.sleep(0.01)
        return False

    def delayed_result(self, record, delay=0.6):
        def write():
            with open(fleetd.SPAWN_RESULT, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        timer = threading.Timer(delay, write)
        timer.daemon = True
        timer.start()
        return timer


class BuildRequestTests(SpawnTestBase):
    def test_defaults_fill_session_and_request_ids(self):
        request = fleetd.build_spawn_request("T16", str(self.home), " 标题 ", " 任务 ")
        self.assertEqual(request["alias"], "t16")
        self.assertTrue(request["sessionId"].startswith("session-"))
        self.assertTrue(request["id"].startswith("spawn-"))
        self.assertEqual(request["prompt"], "任务")
        self.assertEqual(request["title"], "标题")
        self.assertEqual(request["cwd"], str(self.home))
        self.assertIn("T", request["createdAt"])

    def test_reuse_session_id_is_kept(self):
        request = fleetd.build_spawn_request(
            "t16", str(self.home), "t", "p",
            session_id="session-11111111-1111-1111-1111-111111111111",
        )
        self.assertEqual(request["sessionId"], "session-11111111-1111-1111-1111-111111111111")

    def test_accepts_a_bare_uuid_session_id(self):
        bare = "aaaaaaaa-1111-2222-3333-444444444444"
        request = fleetd.build_spawn_request("t16", str(self.home), "t", "p", session_id=bare)
        self.assertEqual(request["sessionId"], bare)

    def test_rejects_bad_alias(self):
        for alias in ("", "T16 空格", "-x", "x" * 40):
            with self.assertRaises(SystemExit):
                fleetd.build_spawn_request(alias, str(self.home), "t", "p")

    def test_rejects_missing_cwd(self):
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home / "missing"), "t", "p")

    def test_rejects_empty_title_and_prompt(self):
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home), "   ", "p")
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home), "t", "   ")

    def test_rejects_oversized_prompt(self):
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home), "t", "x" * (fleetd.MAX_SPAWN_PROMPT + 1))


class QueueFileTests(SpawnTestBase):
    def test_append_request_writes_one_jsonl_line(self):
        request = fleetd.build_spawn_request("t16", str(self.home), "t", "p", request_id="spawn-test-1")
        fleetd.append_spawn_request(request)
        rows = self.read_queue()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "spawn-test-1")
        self.assertEqual(rows[0]["prompt"], "p")

    def test_read_new_jsonl_waits_for_a_complete_line_and_advances_offset(self):
        path = self.home / "out.jsonl"
        path.write_bytes(b'{"a":1}\n{"b"')
        offset, records = fleetd.read_new_jsonl(str(path), 0)
        self.assertEqual(records, [{"a": 1}])
        self.assertEqual(offset, len(b'{"a":1}\n'))
        with open(path, "ab") as handle:
            handle.write(b':2}\n')
        offset, records = fleetd.read_new_jsonl(str(path), offset)
        self.assertEqual(records, [{"b": 2}])

    def test_wait_spawn_result_matches_id_only(self):
        path = pathlib.Path(fleetd.SPAWN_RESULT)
        path.write_text(
            json.dumps({"id": "other", "ok": True}) + "\n"
            + json.dumps({"id": "spawn-test-1", "ok": True, "sessionId": "session-x"}) + "\n",
            encoding="utf-8",
        )
        result = fleetd.wait_spawn_result("spawn-test-1", 0, timeout=0.5, poll=0.01)
        self.assertIsNotNone(result)
        self.assertEqual(result["sessionId"], "session-x")

    def test_wait_spawn_result_times_out(self):
        self.assertIsNone(fleetd.wait_spawn_result("missing", 0, timeout=0.05, poll=0.01))


class RegisterTests(SpawnTestBase):
    def test_register_alias_only_adds_an_entry(self):
        self.write_targets({"t01": "session-existing"})
        fleetd.register_alias("t16", "session-new")
        targets = self.read_targets()
        self.assertEqual(targets["t01"], "session-existing")
        self.assertEqual(targets["t16"], "session-new")

    def test_write_targets_leaves_another_writer_temp_file_alone(self):
        pathlib.Path(fleetd.TARGETS_FILE).parent.mkdir(parents=True, exist_ok=True)
        stranded = fleetd.TARGETS_FILE + ".tmp"
        pathlib.Path(stranded).write_text("other-writer", encoding="utf-8")
        fleetd.write_targets({"t01": "session-a"})
        self.assertEqual(pathlib.Path(stranded).read_text(encoding="utf-8"), "other-writer")

    def test_two_processes_registering_different_aliases_keep_both(self):
        tools_dir = self.home / "tools"
        tools_dir.mkdir()
        (tools_dir / "fleetd.py").write_bytes(pathlib.Path(fleetd.__file__).read_bytes())
        for index in range(2):
            session = "session-concurrent-%d" % index
            log = self.home / "sessions" / "ws-1" / session / "session.v4.jsonl.zstd"
            log.parent.mkdir(parents=True)
            log.write_bytes(b"")
        env = dict(os.environ, DSH_HOME=str(self.home))
        procs = [
            subprocess.Popen(
                [sys.executable, str(tools_dir / "fleetd.py"), "register",
                 "t1%d" % index, "session-concurrent-%d" % index],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            for index in range(2)
        ]
        self.assertEqual([proc.wait(timeout=60) for proc in procs], [0, 0])
        targets = json.loads((self.home / "fleetcord" / "targets.json").read_text(encoding="utf-8"))
        for index in range(2):
            self.assertEqual(targets["t1%d" % index], "session-concurrent-%d" % index)

    def test_register_alias_refuses_to_move_without_force(self):
        self.write_targets({"t01": "session-existing"})
        with self.assertRaises(SystemExit):
            fleetd.register_alias("t01", "session-new")
        with self.assertRaises(SystemExit):
            fleetd.register_alias("t16", "session-existing")
        self.assertEqual(self.read_targets(), {"t01": "session-existing"})


class CommandSpawnTests(SpawnTestBase):
    def test_dry_run_prints_request_without_writing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fleetd.command_spawn(self.spawn_args(dry_run=True))
        self.assertEqual(code, 0)
        self.assertIn("dry-run", out.getvalue())
        self.assertFalse(pathlib.Path(fleetd.SPAWN_QUEUE).exists())

    def test_dry_run_reports_alias_conflict(self):
        self.write_targets({"t16": "session-existing"})
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                fleetd.command_spawn(self.spawn_args(dry_run=True))

    def test_success_path_registers_the_returned_session(self):
        self.write_targets({"t01": "session-existing"})
        args = self.spawn_args(
            reuse_session_id="session-22222222-2222-2222-2222-222222222222",
            request_id="spawn-test-ok",
        )
        self.delayed_result({
            "id": "spawn-test-ok",
            "ok": True,
            "sessionId": "session-22222222-2222-2222-2222-222222222222",
            "title": "T16 新子对话",
        })
        out = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(out):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 0)
        self.assertIn("spawned t16 -> session-22222222-2222-2222-2222-222222222222", out.getvalue())
        targets = self.read_targets()
        self.assertEqual(targets["t01"], "session-existing", "existing targets are untouched")
        self.assertEqual(targets["t16"], "session-22222222-2222-2222-2222-222222222222")
        queued = self.read_queue()
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["id"], "spawn-test-ok")

    def test_host_failure_exits_3_and_keeps_targets(self):
        self.write_targets({"t01": "session-existing"})
        args = self.spawn_args(request_id="spawn-test-fail")
        self.delayed_result({
            "id": "spawn-test-fail",
            "ok": False,
            "code": "spawn/create-failed",
            "message": "session/conflict: named Session is in another directory",
            "sessionId": "session-33333333-3333-3333-3333-333333333333",
        })
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 3)
        self.assertIn("spawn/create-failed", err.getvalue())
        self.assertEqual(self.read_targets(), {"t01": "session-existing"})
        self.assertFalse(pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8").count("t16"))

    def test_force_spawn_failure_restores_the_previous_alias(self):
        self.write_targets({"t16": "session-old"})
        args = self.spawn_args(request_id="spawn-force-fail", force=True)
        self.delayed_result({
            "id": "spawn-force-fail",
            "ok": False,
            "code": "spawn/create-failed",
            "message": "named Session is in another directory",
        })
        with contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 3)
        self.assertEqual(self.read_targets(), {"t16": "session-old"}, "a failed --force spawn must restore the old mapping")

    def test_timeout_keeps_the_alias_for_a_possibly_delivered_spawn(self):
        args = self.spawn_args(request_id="spawn-test-timeout", timeout=0.15, poll=0.01)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 4)
        self.assertIn("was not drained", err.getvalue())
        self.assertIn("alias t16 kept", err.getvalue())
        self.assertEqual(list(self.read_targets()), ["t16"], "an unknown outcome must not drop the binding")

    def test_expired_result_rolls_back_the_alias(self):
        args = self.spawn_args(request_id="spawn-test-expired")
        self.delayed_result({
            "id": "spawn-test-expired",
            "ok": False,
            "code": "spawn/expired",
            "message": "request expired before the host drained it",
        })
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 3)
        self.assertEqual(self.read_targets(), {}, "a durable spawn/expired proves nothing was created")

    def test_late_expired_result_reclaims_the_reservation(self):
        args = self.spawn_args(request_id="spawn-late-expired", timeout=0.1, poll=0.01)
        self.delayed_result({
            "id": "spawn-late-expired",
            "ok": False,
            "code": "spawn/expired",
            "message": "request expired before the host drained it",
        }, delay=0.3)
        with contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 3)
        self.assertEqual(self.read_targets(), {}, "a late spawn/expired must reclaim the reservation")

    def test_timeout_retry_with_the_same_session_id_is_accepted(self):
        first = self.spawn_args(request_id="spawn-retry-1", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = self.read_targets()["t16"]
        retry = self.spawn_args(request_id="spawn-retry-2", timeout=0.1, poll=0.01,
                                reuse_session_id=session_id)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(retry), 4,
                             "the printed retry must not be rejected by its own reservation")
        self.assertEqual(self.read_targets()["t16"], session_id)

    def test_next_command_reclaims_a_late_expired_reservation(self):
        first = self.spawn_args(request_id="spawn-late-proof", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = self.read_targets()["t16"]
        with open(fleetd.SPAWN_RESULT, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "id": "spawn-late-proof", "alias": "t16", "ok": False,
                "code": "spawn/expired", "message": "late", "sessionId": session_id,
            }) + "\n")
        with mock.patch.object(sys, "argv", ["fleetd.py", "targets"]), contextlib.redirect_stdout(io.StringIO()):
            fleetd.main()
        self.assertEqual(self.read_targets(), {}, "the next command must reclaim the stale reservation")
        self.assertEqual(fleetd.read_pending(), [], "the settled reservation must leave no pending entry")

    def test_retry_failure_clears_the_reservation_instead_of_keeping_it(self):
        first = self.spawn_args(request_id="spawn-retry-f1", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = self.read_targets()["t16"]
        retry = self.spawn_args(request_id="spawn-retry-f2", timeout=2.0, poll=0.01,
                                reuse_session_id=session_id)
        self.delayed_result({
            "id": "spawn-retry-f2", "alias": "t16", "ok": False,
            "code": "spawn/expired", "message": "late", "sessionId": session_id,
        }, delay=0.3)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(retry), 3)
        self.assertEqual(self.read_targets(), {},
                         "a confirmed not-created retry must clear the alias, not restore the reservation")

    def test_operator_rebind_survives_a_late_expired_reconcile(self):
        first = self.spawn_args(request_id="spawn-clobber", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        reserved = self.read_targets()["t16"]
        self.write_targets({"t16": "session-operator-new"})
        with open(fleetd.SPAWN_RESULT, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "id": "spawn-clobber", "alias": "t16", "ok": False,
                "code": "spawn/expired", "message": "late", "sessionId": reserved,
            }) + "\n")
        fleetd.reconcile_spawn_pending()
        self.assertEqual(self.read_targets(), {"t16": "session-operator-new"},
                         "a stale reservation must never clobber an operator rebind")
        self.assertEqual(fleetd.read_pending(), [])

    def test_register_force_retires_the_pending_reservation(self):
        first = self.spawn_args(request_id="spawn-rebind", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = "session-99999999-9999-9999-9999-999999999999"
        log = self.home / "sessions" / "ws" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        with mock.patch.object(sys, "argv", ["fleetd.py", "register", "t16", session_id, "--force"]), \
                contextlib.redirect_stdout(io.StringIO()):
            fleetd.main()
        self.assertEqual(self.read_targets()["t16"], session_id)
        self.assertEqual(fleetd.read_pending(), [], "an operator rebind retires the spawn reservation")

    def test_post_create_failure_keeps_the_created_session_alias(self):
        session_id = "session-55555555-5555-5555-5555-555555555555"
        args = self.spawn_args(request_id="spawn-prompt-fail", reuse_session_id=session_id)
        self.delayed_result({
            "id": "spawn-prompt-fail", "alias": "t16", "ok": False,
            "code": "spawn/prompt-failed", "message": "prompt timed out", "sessionId": session_id,
        })
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        self.assertEqual(self.read_targets(), {"t16": session_id},
                         "a post-create failure must keep the created worker addressable")

    def test_parallel_appends_keep_every_request_line(self):
        tools_dir = self.home / "tools"
        tools_dir.mkdir()
        (tools_dir / "fleetd.py").write_bytes(pathlib.Path(fleetd.__file__).read_bytes())
        child = self.home / "child_append.py"
        child.write_text(
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import fleetd\n"
            "fleetd.append_spawn_request(json.loads(sys.argv[2]))\n",
            encoding="utf-8",
        )
        env = dict(os.environ, DSH_HOME=str(self.home), FLEET_HOME=str(self.home / "fleetcord"))
        procs = []
        for index in range(4):
            request = {
                "id": "spawn-c%d" % index,
                "alias": "t1%d" % index,
                "prompt": "任务书" * 3000,
                "sessionId": "session-c%d" % index,
            }
            procs.append(subprocess.Popen(
                [sys.executable, str(child), str(tools_dir), json.dumps(request, ensure_ascii=False)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        self.assertEqual([proc.wait(timeout=60) for proc in procs], [0, 0, 0, 0])
        queue = self.home / "fleetcord" / "spawn-queue.jsonl"
        lines = [json.loads(line) for line in queue.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(sorted(item["id"] for item in lines), ["spawn-c0", "spawn-c1", "spawn-c2", "spawn-c3"])

    def test_rebind_during_the_wait_survives_a_late_success(self):
        session_id = "session-66666666-6666-6666-6666-666666666666"
        log = self.home / "sessions" / "ws" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        args = self.spawn_args(request_id="spawn-wait-ok", timeout=2.0, poll=0.01,
                               reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-wait-ok", "ok": True, "sessionId": session_id}, delay=0.4)
        codes = {}
        out = io.StringIO()
        err = io.StringIO()

        def run():
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                codes["code"] = fleetd.command_spawn(args)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.wait_for_reservation(), "the spawn must reserve the alias before waiting")
        fleetd.register_alias("t16", "session-operator-new", force=True)
        fleetd.drop_pending_alias("t16")
        thread.join(20)
        self.assertEqual(codes.get("code"), 3, "an unbound Session must not exit as a successful spawn")
        self.assertIn("rebound", err.getvalue())
        self.assertNotIn("next:  fleetd send t16", out.getvalue())
        self.assertEqual(self.read_targets(), {"t16": "session-operator-new"},
                         "a late success must not overwrite an operator rebind")

    def test_rebound_alias_json_reports_not_bound(self):
        session_id = "session-88888888-8888-8888-8888-888888888888"
        log = self.home / "sessions" / "ws" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        args = self.spawn_args(request_id="spawn-wait-json", timeout=2.0, poll=0.01,
                               reuse_session_id=session_id, json=True)
        self.delayed_result({"id": "spawn-wait-json", "ok": True, "sessionId": session_id}, delay=0.4)
        codes = {}
        out = io.StringIO()

        def run():
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(out):
                codes["code"] = fleetd.command_spawn(args)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.wait_for_reservation(), "the spawn must reserve the alias before waiting")
        fleetd.register_alias("t16", "session-operator-json", force=True)
        fleetd.drop_pending_alias("t16")
        thread.join(20)
        self.assertEqual(codes.get("code"), 3)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["ok"], False)
        self.assertEqual(payload["code"], "spawn/alias-not-bound")
        self.assertEqual(payload["sessionId"], session_id)
        self.assertEqual(self.read_targets(), {"t16": "session-operator-json"})

    def test_rebind_during_the_wait_survives_a_late_expired(self):
        session_id = "session-77777777-7777-7777-7777-777777777777"
        args = self.spawn_args(request_id="spawn-wait-exp", timeout=2.0, poll=0.01,
                               reuse_session_id=session_id)
        self.delayed_result({
            "id": "spawn-wait-exp", "alias": "t16", "ok": False,
            "code": "spawn/expired", "message": "late", "sessionId": session_id,
        }, delay=0.4)
        codes = {}

        def run():
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                codes["code"] = fleetd.command_spawn(args)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(self.wait_for_reservation(), "the spawn must reserve the alias before waiting")
        fleetd.register_alias("t16", "session-operator-new", force=True)
        fleetd.drop_pending_alias("t16")
        thread.join(20)
        self.assertEqual(codes.get("code"), 3)
        self.assertEqual(self.read_targets(), {"t16": "session-operator-new"},
                         "a late expired result must not clear an operator rebind")

    def test_post_create_failure_binds_the_actual_session_id(self):
        reserved = "session-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        actual = "session-bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        args = self.spawn_args(request_id="spawn-actual", reuse_session_id=reserved)
        self.delayed_result({
            "id": "spawn-actual", "alias": "t16", "ok": False,
            "code": "spawn/prompt-failed", "message": "prompt timed out", "sessionId": actual,
        })
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        self.assertEqual(self.read_targets(), {"t16": actual},
                         "the alias must point at the Session create returned")
        self.assertEqual(fleetd.read_pending(), [])
        retry = self.spawn_args(request_id="spawn-actual-2", timeout=0.1, poll=0.01,
                                reuse_session_id=actual)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(retry), 4,
                             "the retry must not be rejected by its own alias")

    def test_prompt_and_title_limits_count_utf16_units_like_the_host(self):
        emoji = "😀"
        self.assertEqual(fleetd._utf16_len(emoji), 2)
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home), "t",
                                       emoji * (fleetd.MAX_SPAWN_PROMPT // 2 + 1))
        with self.assertRaises(SystemExit):
            fleetd.build_spawn_request("t16", str(self.home),
                                       emoji * (fleetd.MAX_SPAWN_TITLE // 2 + 1), "p")

    def test_find_session_file_accepts_both_session_id_spellings(self):
        bare = "aaaaaaaa-1111-2222-3333-444444444444"
        log = self.home / "sessions" / "ws" / bare / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        self.assertIsNotNone(fleetd.find_session_file("session-" + bare))
        prefixed = "session-bbbbbbbb-1111-2222-3333-444444444444"
        log2 = self.home / "sessions" / "ws" / prefixed / "session.v4.jsonl.zstd"
        log2.parent.mkdir(parents=True)
        log2.write_bytes(b"")
        self.assertIsNotNone(fleetd.find_session_file(prefixed[8:]))

    def test_dry_run_allows_a_retry_of_the_same_reserved_session(self):
        session_id = "session-33333333-3333-3333-3333-333333333333"
        self.write_targets({"t16": session_id})
        args = self.spawn_args(dry_run=True, reuse_session_id=session_id)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fleetd.command_spawn(args), 0)
        self.assertIn("dry-run", out.getvalue())

    def test_pending_write_failure_rolls_back_the_reservation(self):
        args = self.spawn_args(request_id="spawn-pending-fail")
        with mock.patch.object(fleetd, "upsert_pending", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fleetd.command_spawn(args)
        self.assertEqual(self.read_targets(), {}, "an untracked reservation must not stay in targets")

    def test_queue_failure_keeps_an_operator_rebind(self):
        args = self.spawn_args(request_id="spawn-queue-fail-rebind")

        def boom(_request):
            fleetd.register_alias("t16", "session-operator-new", force=True)
            raise OSError("disk full")

        with mock.patch.object(fleetd, "append_spawn_request", side_effect=boom):
            with self.assertRaises(OSError):
                fleetd.command_spawn(args)
        self.assertEqual(self.read_targets(), {"t16": "session-operator-new"})

    def test_cwd_conflict_rolls_back_the_reservation(self):
        args = self.spawn_args(request_id="spawn-cwd-conflict")
        self.delayed_result({
            "id": "spawn-cwd-conflict", "alias": "t16", "ok": False,
            "code": "spawn/cwd-conflict", "message": "Session is rooted elsewhere",
            "sessionId": "session-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
        })
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        self.assertEqual(self.read_targets(), {}, "a cwd conflict creates no new Session; drop the alias")
        self.assertEqual(fleetd.read_pending(), [])

    def test_timeout_retry_command_quotes_the_title(self):
        args = self.spawn_args(request_id="spawn-quote", title="T16 新子对话", timeout=0.1, poll=0.01)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 4)
        line = [item for item in err.getvalue().splitlines() if "retry (idempotent)" in item][0]
        tokens = shlex.split(line.split("retry (idempotent): ", 1)[1])
        self.assertIn("T16 新子对话", tokens)

    def test_force_rename_settles_the_old_alias_pending(self):
        first = self.spawn_args(request_id="spawn-rename", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = self.read_targets()["t16"]
        log = self.home / "sessions" / "ws" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"")
        with mock.patch.object(sys, "argv", ["fleetd.py", "register", "t17", session_id, "--force"]), \
                contextlib.redirect_stdout(io.StringIO()):
            fleetd.main()
        self.assertEqual(self.read_targets(), {"t17": session_id})
        self.assertEqual(fleetd.read_pending(), [], "the --force rename settles the old alias reservation")
        fleetd.reconcile_spawn_pending()
        self.assertEqual(self.read_targets(), {"t17": session_id}, "the old alias must not come back")

    def test_queue_write_failure_rolls_back_the_reservation(self):
        args = self.spawn_args(request_id="spawn-disk-full")
        with mock.patch.object(fleetd, "append_spawn_request", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fleetd.command_spawn(args)
        self.assertEqual(self.read_targets(), {}, "a queue write failure must not leave a dangling alias")

    def test_unaddressable_session_exits_5(self):
        args = self.spawn_args(request_id="spawn-test-unaddr")
        self.delayed_result({
            "id": "spawn-test-unaddr",
            "ok": True,
            "sessionId": "session-44444444-4444-4444-4444-444444444444",
        })
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=False), \
                contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 5)
        self.assertIn("did not appear", err.getvalue())
        self.assertEqual(list(self.read_targets()), ["t16"], "a created Session keeps its alias for manual registration")

    def test_concurrent_spawn_of_the_same_alias_queues_once(self):
        tools_dir = self.home / "tools"
        tools_dir.mkdir()
        (tools_dir / "fleetd.py").write_bytes(pathlib.Path(fleetd.__file__).read_bytes())
        env = dict(os.environ, DSH_HOME=str(self.home), FLEET_HOME=str(self.home / "fleetcord"))
        command = [sys.executable, str(tools_dir / "fleetd.py"), "spawn", "t16",
                   "--cwd", str(self.home), "--title", "T16 抢别名", "--prompt", "干活",
                   "--timeout", "2", "--address-timeout", "0.2", "--poll", "0.01",
                   "--request-id", "spawn-race"]
        procs = [subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for _ in range(2)]
        outcomes = [(proc.wait(timeout=60), proc.stderr.read().decode("utf-8", "replace")) for proc in procs]
        self.assertEqual(sorted(code for code, _ in outcomes), [1, 4],
                         "one waits for the host, the other is refused before any session exists")
        queue = self.home / "fleetcord" / "spawn-queue.jsonl"
        queued = [line for line in queue.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(queued), 1, "only the winner may ask the host to create a Session")
        refused = [text for code, text in outcomes if code == 1][0]
        self.assertIn("already points to", refused)


if __name__ == "__main__":
    unittest.main()
