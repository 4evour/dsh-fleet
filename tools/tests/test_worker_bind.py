"""Tests for worker binding: `spawn --task` writes the card, `backfill-worker` repairs old cards.

Run:  python -m pytest tools/tests/test_worker_bind.py -q

The bug this locks down: `spawn` created a Session and registered the alias, but
`workerSessionId` only landed on a card when the worker's own report carried
`--worker`. Every spawned card therefore stayed unbound and a card click opened
the reporter (the commander) instead of the child Session.
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import shlex
import shutil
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

COMMANDER = "session-commander"
WORKER_ONE = "session-worker-one"
WORKER_TWO = "session-worker-two"


class WorkerBindTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "dsh-fleet"
        self.home.mkdir()
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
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
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SESSIONS = str(self.sessions)
        self.addCleanup(self._restore)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    # -- fixtures ---------------------------------------------------------
    def add_session(self, session_id, workspace="--D-dsh-fleet--"):
        log = self.sessions / workspace / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")

    def write_state(self, tasks, commander=COMMANDER):
        payload = {"version": 2, "commanderSessionId": commander, "briefings": {},
                   "tasks": tasks, "hiddenSessions": [], "updatedAt": "2026-01-01T00:00:00.000Z"}
        pathlib.Path(fleetd.HOME).mkdir(parents=True, exist_ok=True)
        (pathlib.Path(fleetd.HOME) / "state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_state(self):
        return json.loads((pathlib.Path(fleetd.HOME) / "state.json").read_text(encoding="utf-8"))

    def card(self, task_id):
        return next((task for task in self.read_state()["tasks"] if task["id"] == task_id), None)

    def write_targets(self, targets):
        pathlib.Path(fleetd.TARGETS_FILE).write_text(
            json.dumps(targets, ensure_ascii=False), encoding="utf-8")

    def spawn_args(self, **overrides):
        values = dict(
            alias="t333", cwd=str(self.root), title="T333 修复 worker 绑定", prompt="开始干活",
            prompt_file=None, reuse_session_id=None, request_id="spawn-bind", task="T333",
            no_report_clause=False, timeout=2.0, address_timeout=1.0, poll=0.01,
            force=False, dry_run=False, json=False,
        )
        values.update(overrides)
        return argparse.Namespace(**values)

    def delayed_result(self, record, delay=0.2):
        def write():
            with open(fleetd.SPAWN_RESULT, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        timer = threading.Timer(delay, write)
        timer.daemon = True
        timer.start()
        return timer

    def run_spawn(self, session_id=WORKER_ONE, **overrides):
        args = self.spawn_args(**overrides)
        self.delayed_result({"id": args.request_id, "ok": True, "sessionId": session_id,
                             "title": args.title})
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_spawn(args)
        return code, out.getvalue(), err.getvalue()


class SpawnCardBindTests(WorkerBindTestBase):
    def setUp(self):
        super().setUp()
        self.add_session(WORKER_ONE)
        self.write_state([
            {"id": "T001", "title": "T001", "status": "passed",
             "workerSessionId": "session-9", "acceptance": {"passed": 1, "failed": 0}},
        ])
        self.write_targets({"lead": COMMANDER, "commander": COMMANDER})

    def test_spawn_creates_and_binds_the_card(self):
        code, out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        self.assertIn("card:  created T333", out)
        card = self.card("T333")
        self.assertIsNotNone(card, "spawn must create the card it was told about")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["title"], "T333 修复 worker 绑定")
        self.assertEqual(card["workspace"], str(self.root))
        self.assertEqual(card["reporterSessionId"], COMMANDER)
        self.assertEqual(card["acceptance"], {"passed": 0, "failed": 0})
        self.assertEqual(card["round"], 1)
        self.assertEqual(card["source"], "fleetd-spawn")
        authority = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(authority, {},
                         "a fresh spawn card carries no report, so it must not be"
                         " report-owned (a chat summary may still land on it)")

    def test_spawn_respects_an_explicit_task_id_over_the_alias(self):
        code, _out, err = self.run_spawn(alias="t900", task="T901")
        self.assertEqual(code, 0, err)
        self.assertIsNone(self.card("T900"), "the alias must not invent a second card")
        self.assertEqual(self.card("T901")["workerSessionId"], WORKER_ONE)

    def test_repeated_spawn_updates_one_card_and_keeps_the_report(self):
        fleetd.apply_report(
            "T333", "verifying", title="T333 修复 worker 绑定",
            acceptance="3/5", note="worker 已交付第一版", reporter=COMMANDER,
            evidence=[str(self.root)], workspace=str(self.root),
        )
        self.add_session(WORKER_TWO)
        first, _out, err = self.run_spawn(session_id=WORKER_ONE, alias="t333a",
                                          request_id="spawn-bind-1")
        self.assertEqual(first, 0, err)
        second, out, err = self.run_spawn(session_id=WORKER_TWO, alias="t333b",
                                          request_id="spawn-bind-2")
        self.assertEqual(second, 0, err)
        self.assertIn("card:  updated T333", out)
        cards = [task for task in self.read_state()["tasks"] if task["id"] == "T333"]
        self.assertEqual(len(cards), 1, "a second spawn must not duplicate the card")
        card = cards[0]
        self.assertEqual(card["workerSessionId"], WORKER_TWO)
        self.assertEqual(card["status"], "running", "a re-spawn means a running round")
        self.assertEqual(card["note"], "worker 已交付第一版", "note is report-owned")
        self.assertEqual(card["acceptance"], {"passed": 3, "failed": 2}, "acceptance is report-owned")
        self.assertTrue(card["evidence"], "evidence is report-owned")
        self.assertEqual(card["source"], "fleetd-report", "source stays report-owned")

    def test_title_only_task_mention_never_rebinds_an_existing_card(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T123", "title": "T123 老任务", "status": "passed",
            "workerSessionId": "session-old-worker", "reporterSessionId": COMMANDER,
            "acceptance": {"passed": 5, "failed": 0}, "note": "已交付",
            "archivedAt": "2026-01-02T00:00:00.000Z",
            "userConfirmedAt": "2026-01-02T00:00:00.000Z",
            "round": 3,
            "updatedAt": "2026-01-02T00:00:00.000Z",
        }])
        code, out, err = self.run_spawn(alias="helper", task=None,
                                        title="帮 T123 补测试", prompt="干活")
        self.assertEqual(code, 0, err)
        self.assertIn("pass --task T123 to bind it", err)
        card = self.card("T123")
        self.assertEqual(card["workerSessionId"], "session-old-worker",
                         "a title mention must not steal the card")
        self.assertEqual(card["status"], "passed", "a title mention must not revive it")
        self.assertEqual(card["round"], 3)
        self.assertEqual(card["archivedAt"], "2026-01-02T00:00:00.000Z")
        self.assertEqual(card["note"], "已交付")
        self.assertIsNone(self.card("T900"), "no card is invented for the alias either")
        # The report clause still names T123: the worker reports to the right card.
        self.assertIn("T123", out + err)

    def test_respawn_clears_the_previous_rounds_waiting_on(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 待拍板", "status": "needs_decision",
            "workerSessionId": "", "reporterSessionId": COMMANDER,
            "waiting_on": "user", "round": 2,
            "updatedAt": "2026-01-02T00:00:00.000Z",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertNotIn("waiting_on", card,
                         "a new round is not waiting on the previous question")
        self.assertEqual(card["status"], "running")

    def test_partial_failure_still_binds_the_created_session(self):
        # `spawn/prompt-failed` means create() worked and the Session exists, so
        # the card must be bound even though the spawn exits 3.
        session_id = "session-prompt-failed-worker"
        self.add_session(session_id)
        args = self.spawn_args(request_id="spawn-prompt-fail", timeout=5.0,
                               reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-prompt-fail", "ok": False,
                             "code": "spawn/prompt-failed", "message": "prompt timed out",
                             "sessionId": session_id})
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 3)
        card = self.card("T333")
        self.assertIsNotNone(card, "a post-create failure still owns a real Session")
        self.assertEqual(card["workerSessionId"], session_id)
        self.assertIn("--task T333", err.getvalue(),
                      "the failure hint must keep the card selection")

    def test_not_addressable_retry_names_the_session_the_host_created(self):
        reserved = "session-reserved-by-cli"
        actual = "session-created-by-host"
        args = self.spawn_args(request_id="spawn-id-swap", reuse_session_id=reserved)
        self.delayed_result({"id": "spawn-id-swap", "ok": True, "sessionId": actual})
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=False), \
                contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 5)
        self.assertIn("--reuse-session-id " + actual, err.getvalue(),
                      "the recovery hint must replay the Session the host created")
        self.assertNotIn("--reuse-session-id " + reserved, err.getvalue())

    def test_rejected_binding_leaves_every_card_field_untouched(self):
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333 老标题", "status": "passed",
            "workerSessionId": WORKER_TWO, "reporterSessionId": "session-old-reporter",
            "workspace": "D:/old-workspace", "round": 2,
            "note": "老结论", "updatedAt": "2026-01-02T00:00:00.000Z",
        }], commander=WORKER_ONE)
        before = dict(self.card("T333"))
        info = {}
        task, _before, changed = fleetd.spawn_card_update(
            {"tasks": self.read_state()["tasks"]}, "T333", WORKER_ONE,
            title="T333 新标题", workspace="D:/new-workspace", reporter=WORKER_ONE,
            now_iso="2026-05-05T00:00:00.000Z", commander=WORKER_ONE, info=info)
        self.assertEqual(changed, [], "a rejected binding must not write anything")
        self.assertEqual(info.get("workerRejected"), "worker-is-commander")
        self.assertEqual(task, before, "every field stays as it was")

    def test_rejected_binding_does_not_create_a_card(self):
        self.add_session(WORKER_ONE)
        self.write_state([], commander=WORKER_ONE)
        info = {}
        task, before, changed = fleetd.spawn_card_update(
            {"tasks": []}, "T333", WORKER_ONE, title="T333 新卡", workspace="D:/w",
            reporter=WORKER_ONE, now_iso="2026-05-05T00:00:00.000Z",
            commander=WORKER_ONE, info=info)
        self.assertIsNone(before)
        self.assertEqual(changed, [], "no card is created when the binding is invalid")
        self.assertEqual(info.get("workerRejected"), "worker-is-commander")
        self.assertEqual(task.get("status"), None)

    def test_rejected_binding_does_not_open_a_new_round(self):
        # The "new Session" is the commander itself, so the host would clear the
        # binding (worker == commander). The card names another worker and an old
        # round: it must keep status/round/worker, not become a running next round.
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333 老轮次", "status": "passed",
            "workerSessionId": WORKER_TWO, "reporterSessionId": "session-old-reporter",
            "acceptance": {"passed": 2, "failed": 0}, "note": "老结论", "round": 2,
            "updatedAt": "2026-01-02T00:00:00.000Z",
        }], commander=WORKER_ONE)
        args = self.spawn_args(request_id="spawn-cmdr-self", reuse_session_id=WORKER_ONE,
                               timeout=5.0)
        self.delayed_result({"id": "spawn-cmdr-self", "ok": True, "sessionId": WORKER_ONE})
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 0)
        card = self.card("T333")
        self.assertEqual(card["status"], "passed", "a rejected bind must not revive the card")
        self.assertEqual(card["round"], 2, "a rejected bind must not open a new round")
        self.assertEqual(card["workerSessionId"], WORKER_TWO)
        self.assertEqual(card["note"], "老结论")
        self.assertIn("keeps its existing worker", err.getvalue(),
                      "the kept worker must be named, not reported as no worker")
        self.assertIn(WORKER_TWO, err.getvalue())
        self.assertIn("worker-is", err.getvalue())

    def test_alias_rebind_still_binds_the_card(self):
        # The host created the Session and its log exists, but the alias was
        # grabbed by an operator meanwhile. The card binding does not depend on
        # the alias, so the Session must still land on its card.
        session_id = "session-rebind-worker"
        self.add_session(session_id)
        args = self.spawn_args(request_id="spawn-rebind-card", timeout=5.0,
                               reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-rebind-card", "ok": True, "sessionId": session_id})
        real_bind_alias = fleetd.bind_alias

        def fake_bind_alias(alias, sid, expected=None):
            return False          # someone else took the alias

        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                mock.patch.object(fleetd, "bind_alias", side_effect=fake_bind_alias), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_spawn(args)
        self.assertEqual(code, 3, "an unbound alias is still a failed spawn")
        self.assertEqual(real_bind_alias, fleetd.bind_alias)
        card = self.card("T333")
        self.assertIsNotNone(card, "the created Session must still get its card")
        self.assertEqual(card["workerSessionId"], session_id)

    def test_respawn_keeps_report_authority_after_the_host_dropped_source(self):
        # apply_report -> card is report-owned. The host then drops `source`, so
        # only the ledger proves it (reportedAt == the OLD updatedAt). A re-spawn
        # must re-anchor, or the card silently loses its report ownership.
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 报告卡", reporter=COMMANDER,
                            acceptance="2/2", note="done", evidence=[str(self.root)],
                            workspace=str(self.root))
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("source", None)
        self.write_state(tasks)
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(entry.get("reportedAt"), card["updatedAt"],
                         "the re-spawn must re-anchor a source-less report card")
        self.assertTrue(fleetd.report_authority_covers(entry, card))
        # A later chat block must still be skipped for this card.
        stats = {}
        chat = {"taskId": "T333", "title": "chat overwrite", "status": "failed",
                "round": 9, "workerSessionId": None,
                "acceptance": {"passed": 0, "failed": 9}}
        fleetd.upsert_reports([card], [chat], "session-chatter",
                              "2099-01-01T00:00:00.000Z", stats=stats)
        self.assertEqual(stats.get("skipped_report_source"), 1)

    def test_evidence_does_not_grant_report_authority_to_a_spawn_card(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 待汇报", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        ok, message = fleetd.attach_task_evidence("T333", [str(self.root)])
        self.assertTrue(ok, message)
        self.assertEqual(fleetd.load_report_authority(), {},
                         "attaching evidence must not claim report authority")
        stats = {}
        chat = {"taskId": "T333", "title": "chat summary", "status": "passed",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 1, "failed": 0}}
        out = fleetd.upsert_reports(self.read_state()["tasks"], [chat],
                                    "session-chatter", "2099-01-01T00:00:00.000Z",
                                    stats=stats)
        card = next(task for task in out if task["id"] == "T333")
        self.assertEqual(card["title"], "chat summary", "the chat report still lands")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)

    def test_invalid_task_is_a_usage_error_not_a_traceback(self):
        args = self.spawn_args(task="not a task!!")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 1)
        self.assertIn("invalid task id", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        json_args = self.spawn_args(task="not a task!!", json=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fleetd.command_spawn(json_args), 1)
        self.assertEqual(json.loads(out.getvalue())["code"], "usage/bad-task")

    def test_chat_report_keeps_the_fleetd_ownership_marker(self):
        # A chat summary updates a spawn card but must not erase "fleetd wrote
        # it": the 200-card cap protects such cards, and losing the marker could
        # evict a live card once the table is full.
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        chat = {"taskId": "T333", "title": "chat summary", "status": "passed",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 1, "failed": 0}}
        tasks = fleetd.upsert_reports(self.read_state()["tasks"], [chat],
                                      "session-chatter", "2026-01-02T00:00:00.000Z")
        self.assertEqual(tasks[0]["source"], "fleetd-spawn",
                         "the chat rebuild must preserve the ownership marker")
        self.assertEqual(tasks[0]["workerSessionId"], WORKER_ONE)

    def test_spawn_card_is_not_evicted_after_a_chat_report_fills_the_cap(self):
        legacy = [
            {"id": "T%03d" % number, "title": "legacy", "workspace": "",
             "workerSessionId": "", "reporterSessionId": "session-chatter",
             "status": "running", "round": 1,
             "updatedAt": "2026-01-01T00:00:00.000Z",
             "acceptance": {"passed": 0, "failed": 0}}
            for number in range(1, 201)
        ]
        spawn_card = {"id": "T999", "title": "spawn card", "workspace": "",
                      "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
                      "source": "fleetd-spawn", "status": "running", "round": 1,
                      "updatedAt": "2026-01-01T00:00:00.000Z",
                      "acceptance": {"passed": 0, "failed": 0}}
        chat = {"taskId": "T999", "title": "chat summary", "status": "running",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 0, "failed": 0}}
        tasks = fleetd.upsert_reports(legacy + [spawn_card], [chat],
                                      "session-chatter", "2026-01-02T00:00:00.000Z")
        by_id = {task["id"]: task for task in tasks}
        self.assertIn("T999", by_id, "a chat-reported spawn card must survive the cap")
        self.assertEqual(len(tasks), 201)

    def test_archive_does_not_make_a_spawn_card_report_owned(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        tasks = self.read_state()["tasks"]
        task = tasks[0]
        fleetd._sync_archive_authority(task, tasks, "2026-01-02T00:00:00.000Z", False, [])
        self.assertEqual(fleetd.load_report_authority(), {},
                         "archiving a spawn card must not create report authority")
        # after a restore, a chat report must still land
        fleetd._sync_archive_authority(task, tasks, "2026-01-03T00:00:00.000Z", True, [])
        self.assertEqual(fleetd.load_report_authority(), {})
        stats = {}
        chat = {"taskId": "T333", "title": "chat summary", "status": "passed",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 1, "failed": 0}}
        out = fleetd.upsert_reports(tasks, [chat], "session-chatter",
                                    "2026-01-04T00:00:00.000Z", stats=stats)
        self.assertEqual(out[0]["title"], "chat summary")
        self.assertFalse(stats.get("skipped_report_source"))

    def test_injected_clause_carries_the_new_round(self):
        # A worker can report before spawn writes the card; the clause must name
        # the new round or its wake-up would reuse the previous round's key.
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "verifying", title="T333 第一轮", reporter=COMMANDER,
                            acceptance="1/2")
        queued = []
        args = self.spawn_args(request_id="spawn-round-clause")

        def capture(request):
            queued.append(request)

        with mock.patch.object(fleetd, "append_spawn_request", side_effect=capture),                 mock.patch.object(fleetd, "wait_spawn_result", return_value=None),                 contextlib.redirect_stdout(io.StringIO()),                 contextlib.redirect_stderr(io.StringIO()):
            fleetd.command_spawn(args)
        self.assertTrue(queued, "the request must be queued")
        prompt = queued[0]["prompt"]
        self.assertIn("--round 2", prompt,
                      "the clause must ask for the round this spawn opens")

    def test_overwrite_reported_drops_the_marker_so_later_scans_land(self):
        # `--overwrite-reported` is the legacy-writer rollback: that pass owns the
        # card, so the report marker must be gone and a later normal scan must be
        # able to update it again.
        report_card = {"id": "T333", "title": "report card", "workspace": "",
                       "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
                       "source": "fleetd-report", "status": "passed", "round": 1,
                       "updatedAt": "2026-01-01T00:00:00.000Z",
                       "acceptance": {"passed": 1, "failed": 0}}
        chat = {"taskId": "T333", "title": "legacy chat", "status": "rework",
                "round": 2, "workerSessionId": None,
                "acceptance": {"passed": 0, "failed": 1}}
        overwritten = fleetd.upsert_reports([report_card], [chat], "session-chatter",
                                            "2026-01-02T00:00:00.000Z",
                                            respect_reported=False)
        self.assertNotIn("source", overwritten[0],
                         "the legacy rollback must drop the report marker")
        again = fleetd.upsert_reports(overwritten, [dict(chat, status="passed")],
                                      "session-chatter", "2026-01-03T00:00:00.000Z")
        self.assertEqual(again[0]["status"], "passed",
                         "a later normal scan must update the card again")

    def test_spawn_marks_a_rebound_chat_card_as_fleetd_written(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "chat card", "status": "running",
            "workerSessionId": "", "reporterSessionId": "session-chatter",
            "round": 1, "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["source"], "fleetd-spawn",
                         "a rebound card must be protected from the 200-card cap")
        # The chat may still report on it: fleetd-spawn is not report-owned.
        stats = {}
        chat = {"taskId": "T333", "title": "chat again", "status": "passed",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 1, "failed": 0}}
        # The spawn opened round 2, so the chat block must name that round
        # (an older-round block is quarantined by design).
        chat["round"] = self.card("T333")["round"]
        out = fleetd.upsert_reports(self.read_state()["tasks"], [chat],
                                    "session-chatter", "2026-02-01T00:00:00.000Z",
                                    stats=stats)
        updated = next(item for item in out if item["id"] == "T333")
        self.assertEqual(updated["title"], "chat again")
        self.assertFalse(stats.get("skipped_report_source"))

    def test_late_report_cannot_regress_or_complete_the_round(self):
        # A report for an OLDER round belongs to the previous worker: it must not
        # move the round back, and it must not complete/rebind the new round.
        self.write_state([{
            "id": "T333", "title": "T333", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 3,
            "acceptance": {"passed": 0, "failed": 2},
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        fleetd.apply_report("T333", "passed", title="T333 旧轮汇报", reporter=COMMANDER,
                            acceptance="1/1", round_number=2)
        card = self.card("T333")
        self.assertEqual(card["round"], 3, "a lower --round must not regress the card")
        self.assertEqual(card["status"], "running",
                         "a stale report must not complete the running round")
        self.assertEqual(card["acceptance"], {"passed": 0, "failed": 2})
        self.assertEqual(card["title"], "T333 旧轮汇报",
                         "informational fields still land")

    def test_in_flight_bind_marks_a_source_less_card(self):
        self.add_session(WORKER_ONE)
        # A report landed during the spawn and built a chat card with no source.
        self.write_state([{
            "id": "T333", "title": "T333 迟到的汇报", "status": "passed",
            "workerSessionId": "", "reporterSessionId": COMMANDER, "round": 1,
            "acceptance": {"passed": 1, "failed": 0},
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["source"], "fleetd-spawn",
                         "an in-flight bind must protect the card from the cap")
        self.assertEqual(card["status"], "passed", "the landed report keeps its status")

    def test_worker_authored_report_keeps_the_binding_and_wakes(self):
        # The worker writes its report inside its own session: the emitter IS the
        # bound worker. Blanking worker==reporter would drop the binding and the
        # commander wake, so the card keeps its previous reporter instead.
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        block = {"taskId": "T333", "title": "worker 汇报", "status": "passed",
                 "round": 1, "workerSessionId": None,
                 "acceptance": {"passed": 2, "failed": 0}}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [block],
                                       WORKER_ONE, "2026-01-02T00:00:00.000Z")
        self.assertEqual(card["workerSessionId"], WORKER_ONE,
                         "the binding must survive a worker-authored report")
        self.assertEqual(card["reporterSessionId"], COMMANDER,
                         "the reporter stays whoever reported before, so the"
                         " host sanitizer keeps the binding")
        self.assertEqual(card["status"], "passed")

    def test_explicit_report_reporter_does_not_break_the_binding(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        fleetd.apply_report("T333", "passed", title="worker 汇报", reporter=WORKER_ONE,
                            acceptance="2/2")
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["reporterSessionId"], COMMANDER,
                         "a self-reported worker must not become its own reporter")

    def test_stale_chat_round_does_not_regress_a_spawn_card(self):
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 2,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        block = {"taskId": "T333", "title": "旧汇报", "status": "passed",
                 "round": 1, "workerSessionId": None,
                 "acceptance": {"passed": 1, "failed": 0}}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [block],
                                       "session-chatter", "2026-01-02T00:00:00.000Z")
        self.assertEqual(card["round"], 2, "a stale block must not roll the round back")

    def test_repair_set_worker_marks_the_card_and_refuses_bad_bindings(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "chat card", "status": "running",
            "workerSessionId": "", "reporterSessionId": WORKER_ONE, "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        import fleet_state_repair
        # Binding the card's own reporter is refused by the host: repair must skip.
        with mock.patch.object(sys, "argv",
                               ["fleet_state_repair.py", "--apply",
                                "--set-worker", "T333=" + WORKER_ONE]), \
                contextlib.redirect_stdout(io.StringIO()):
            fleet_state_repair.main()
        self.assertEqual(self.card("T333")["workerSessionId"], "",
                         "repair must not write a binding the host would clear")

    def test_stale_report_does_not_claim_authority_or_the_wake_key(self):
        self.write_state([{
            "id": "T333", "title": "T333", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "acceptance": {"passed": 0, "failed": 1},
            "archivedAt": "2026-01-01T00:00:00.000Z",
            "userConfirmedAt": "2026-01-01T00:00:00.000Z",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        result = fleetd.apply_report("T333", "passed", title="旧轮汇报",
                                     reporter=COMMANDER, acceptance="1/1",
                                     round_number=1)
        self.assertTrue(result["staleRound"])
        self.assertEqual(result["notify"], {"state": "skipped", "reason": "stale-round"})
        card = self.card("T333")
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["round"], 2)
        self.assertNotIn("source", card, "a stale report must not claim the card")
        self.assertEqual(card["archivedAt"], "2026-01-01T00:00:00.000Z",
                         "a stale report must not clear lifecycle marks")
        self.assertEqual(card["userConfirmedAt"], "2026-01-01T00:00:00.000Z")
        self.assertEqual(fleetd.load_report_authority(), {})
        # The current round's chat report must still land.
        stats = {}
        chat = {"taskId": "T333", "title": "本轮汇报", "status": "passed",
                "round": 2, "workerSessionId": None,
                "acceptance": {"passed": 2, "failed": 0}}
        out = fleetd.upsert_reports([card], [chat], "session-chatter",
                                    "2026-03-01T00:00:00.000Z", stats=stats)
        self.assertEqual(out[0]["title"], "本轮汇报")
        self.assertFalse(stats.get("skipped_report_source"))

    def test_retry_clause_asks_for_the_current_round(self):
        # A partial failure already bound the card at round 1; replaying the
        # printed retry must not tell the worker to report round 2.
        session_id = "session-partial-retry"
        self.add_session(session_id)
        args = self.spawn_args(request_id="spawn-partial", timeout=5.0,
                               reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-partial", "ok": False,
                             "code": "spawn/prompt-failed", "message": "prompt timed out",
                             "sessionId": session_id})
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        self.assertEqual(self.card("T333")["round"], 1)

        queued = []
        retry = self.spawn_args(request_id="spawn-partial-retry", timeout=5.0,
                                reuse_session_id=session_id)
        with mock.patch.object(fleetd, "append_spawn_request", side_effect=queued.append), \
                mock.patch.object(fleetd, "wait_spawn_result",
                                  return_value={"ok": True, "sessionId": session_id}), \
                mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            fleetd.command_spawn(retry)
        self.assertTrue(queued)
        self.assertIn("--round 1", queued[0]["prompt"],
                      "a retry of the bound Session stays in the current round")
        self.assertNotIn("--round 2", queued[0]["prompt"])

    def test_fast_new_worker_reporting_first_takes_over_the_old_binding(self):
        # The card still names the PREVIOUS worker (round 2 is ours: the report
        # used the injected round before spawn wrote the card). bind_spawn_card
        # must adopt the new Session and keep the report's status/acceptance.
        # The caller states that pre-spawn worker explicitly -- that is the proof
        # the bind is allowed to replace it (an overlapping spawn that saw an
        # unbound card passes None and must keep the worker it finds).
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333 新轮", "status": "verifying",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "acceptance": {"passed": 1, "failed": 0}, "note": "worker 先汇报",
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }])
        result = fleetd.bind_spawn_card("T333", WORKER_TWO, title="T333 新轮",
                                        workspace=str(self.root),
                                        spawn_started_at="2020-01-01T00:00:00.000Z",
                                        target_round=2,
                                        retry_previous_worker=WORKER_ONE)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_TWO,
                         "the new worker's own round takes over the binding")
        self.assertEqual(card["status"], "verifying", "the landed report keeps its status")
        self.assertEqual(card["round"], 2)
        self.assertEqual(card["note"], "worker 先汇报")
        self.assertEqual(card["acceptance"], {"passed": 1, "failed": 0})
        self.assertTrue(result.get("written"))

    def test_success_path_bind_receives_the_injected_round(self):
        # A FRESH spawn opens a new round; a retry (reuse-session-id) does not.
        # The clause round and the binder must agree on that decision.
        def run_and_capture(session_id, reuse):
            self.add_session(session_id)
            self.write_state([{
                "id": "T333", "title": "T333 旧轮", "status": "running",
                "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 1,
                "acceptance": {"passed": 0, "failed": 0},
                "updatedAt": "2026-01-01T00:00:00.000Z",
            }])
            seen = {}
            real = fleetd.apply_spawn_card_binding

            def spy(*args, **kwargs):
                seen.update(kwargs)
                return real(*args, **kwargs)

            request_id = "spawn-round-" + session_id[-4:]
            args = self.spawn_args(request_id=request_id, timeout=5.0,
                                   reuse_session_id=reuse, force=True)
            self.delayed_result({"id": request_id, "ok": True, "sessionId": session_id})
            with mock.patch.object(fleetd, "apply_spawn_card_binding", side_effect=spy), \
                    mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(fleetd.command_spawn(args), 0)
            return seen.get("target_round")

        self.assertEqual(run_and_capture(WORKER_TWO, None), 2,
                         "a fresh spawn opens round N+1")
        self.assertEqual(run_and_capture("session-fresh-worker", None), 2)
        # A retry of a DIFFERENT session keeps the card in the current round.
        self.assertEqual(run_and_capture("session-retry-worker", "session-retry-worker"), 1,
                         "a retry must not open a round the binder will not advance")

    def test_stale_report_keeps_the_authority_anchor_on_a_source_less_card(self):
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 报告卡", reporter=COMMANDER,
                            acceptance="2/2", note="done", evidence=[str(self.root)],
                            round_number=2)
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("source", None)
        self.write_state(tasks)
        card_before = self.card("T333")
        entry_before = fleetd.load_report_authority().get("T333") or {}
        self.assertTrue(fleetd.report_authority_covers(entry_before, card_before))

        fleetd.apply_report("T333", "passed", title="旧轮标题", reporter=COMMANDER,
                            round_number=1)
        card = self.card("T333")
        self.assertEqual(card["updatedAt"], card_before["updatedAt"],
                         "a stale report must not break reportedAt == updatedAt")
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertTrue(fleetd.report_authority_covers(entry, card),
                        "the card stays recognised as report-owned")
        self.assertEqual(card["title"], "旧轮标题", "informational fields still land")

    def test_self_reported_worker_with_explicit_session_line_keeps_the_binding(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        # The parser's 会话 line names the emitter itself.
        block = {"taskId": "T333", "title": "worker 汇报", "status": "passed",
                 "round": 1, "workerSessionId": WORKER_ONE,
                 "acceptance": {"passed": 2, "failed": 0}}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [block],
                                       WORKER_ONE, "2026-01-02T00:00:00.000Z")
        self.assertEqual(card["workerSessionId"], WORKER_ONE,
                         "the explicit 会话 line must not blank the binding")
        self.assertEqual(card["reporterSessionId"], COMMANDER)

    def test_reused_prompt_gets_the_new_round(self):
        # A reused prompt already carries the clause; the new round must replace
        # the old one instead of leaving the worker on a past round.
        old_prompt = fleetd.report_clause("T333", 1) + "\n\n干活"
        refreshed = fleetd.inject_report_clause(old_prompt, "T333", 2)
        self.assertIn("--round 2", refreshed)
        self.assertNotIn("--round 1", refreshed)
        self.assertEqual(refreshed.count(fleetd.REPORT_CLAUSE_MARK), 1,
                         "the clause must not be duplicated")
        self.assertIn("干活", refreshed)

    def test_round_less_block_older_than_the_round_start_is_stale(self):
        self.write_state([{
            "id": "T333", "title": "T333 新轮", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "roundStartedAt": "2026-02-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 2},
            "updatedAt": "2026-02-01T00:00:00.000Z",
        }])
        block = {"taskId": "T333", "title": "上一轮汇报", "status": "passed",
                 "round": None, "workerSessionId": None,
                 "acceptance": {"passed": 9, "failed": 0}}
        stats = {}
        cmd = "session-chatter"
        out = fleetd.upsert_reports(self.read_state()["tasks"], [block], cmd,
                                    "2026-01-31T00:00:00.000Z", stats=stats)
        self.assertEqual(out[0]["status"], "running",
                         "a round-less block from before the round start is stale")
        self.assertEqual(stats.get("skipped_stale_round"), 1)

    def test_scan_result_and_print_carry_the_quarantine_counter(self):
        result = {"session_files": 1, "files_read": 1, "events": 2, "reports": 1,
                  "state_written": False, "offsets_saved": False,
                  "skipped_report_source": 0, "skipped_stale_round": 3,
                  "tasks": [], "updated_task_ids": []}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fleetd._print_scan_result(result)
        self.assertIn("skipped_stale_round=3", out.getvalue())

    def test_repair_reports_a_failed_authority_reanchor(self):
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 报告卡", reporter=COMMANDER,
                            acceptance="1/1", note="done")
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("source", None)
        self.write_state(tasks)
        import fleet_state_repair
        with mock.patch.object(fleetd, "write_report_authority",
                               side_effect=OSError("disk full")), \
                mock.patch.object(sys, "argv",
                                  ["fleet_state_repair.py", "--apply",
                                   "--set-worker", "T333=" + WORKER_ONE]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = fleet_state_repair.main()
        self.assertEqual(code, 1, "a failed re-anchor is a partial repair")
        self.assertIn("report-authority.json", err.getvalue())

    def test_round_start_survives_a_chat_rebuild(self):
        self.write_state([{
            "id": "T333", "title": "T333 新轮", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "roundStartedAt": "2026-02-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
            "updatedAt": "2026-02-01T00:00:00.000Z",
        }])
        chat = {"taskId": "T333", "title": "本轮汇报", "status": "verifying",
                "round": 2, "workerSessionId": None,
                "acceptance": {"passed": 1, "failed": 0}}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [chat],
                                       "session-chatter", "2026-02-02T00:00:00.000Z")
        self.assertEqual(card["roundStartedAt"], "2026-02-01T00:00:00.000Z",
                         "the round start must survive a chat rebuild")
        # And a round-less block from before it is still quarantined.
        stale = {"taskId": "T333", "title": "上一轮", "status": "passed",
                 "round": None, "workerSessionId": None,
                 "acceptance": {"passed": 9, "failed": 0}}
        stats = {}
        [kept] = fleetd.upsert_reports([card], [stale], "session-chatter",
                                       "2026-01-31T00:00:00.000Z", stats=stats)
        self.assertEqual(kept["status"], "verifying")
        self.assertEqual(stats.get("skipped_stale_round"), 1)

    def test_self_reported_worker_can_still_be_bound(self):
        # The worker reported first, so the card's reporter IS this Session; the
        # bind must keep a different reporter instead of giving up.
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333", "status": "verifying",
            "workerSessionId": "", "reporterSessionId": WORKER_ONE, "round": 2,
            "acceptance": {"passed": 1, "failed": 0},
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }], commander=COMMANDER)
        result = fleetd.bind_spawn_card("T333", WORKER_ONE, title="T333",
                                        workspace=str(self.root),
                                        spawn_started_at="2020-01-01T00:00:00.000Z",
                                        target_round=2)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE,
                         "a self-reported worker must still get its binding")
        self.assertEqual(card["reporterSessionId"], COMMANDER,
                         "the reporter falls back so the host keeps the binding")
        self.assertEqual(card["status"], "verifying")
        self.assertTrue(result.get("workerBound"))

    def test_alias_conflict_json_carries_card_and_retry(self):
        self.add_session(WORKER_ONE)
        args = self.spawn_args(request_id="spawn-alias-json", timeout=5.0,
                               reuse_session_id=WORKER_ONE, json=True)
        self.delayed_result({"id": "spawn-alias-json", "ok": True, "sessionId": WORKER_ONE})
        out = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                mock.patch.object(fleetd, "bind_alias", return_value=False), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        payload = json.loads(out.getvalue())
        self.assertIn("card", payload)
        self.assertEqual(payload["card"]["workerSessionId"], WORKER_ONE)
        self.assertIn("--task T333", payload["retry"])

    def test_retry_leaves_a_card_another_worker_bound_untouched(self):
        # Attempt 1 timed out; another worker then bound the card. reconcile has
        # already dropped spawn-pending, so the retry cannot know the first
        # start -- it must still treat itself as in flight and not steal the card.
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "roundStartedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        toward = self.spawn_args(request_id="spawn-steal", timeout=5.0,
                                 reuse_session_id=WORKER_TWO)
        self.delayed_result({"id": "spawn-steal", "ok": True, "sessionId": WORKER_TWO})
        out = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(toward), 0)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE,
                         "a retry must not steal a card another worker bound")
        self.assertEqual(card["round"], 2, "and must not open a new round")
        self.assertIn("keeps its existing worker", out.getvalue())

    def test_report_advancing_the_round_resets_its_start(self):
        self.write_state([{
            "id": "T333", "title": "T333", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 1,
            "roundStartedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        fleetd.apply_report("T333", "verifying", title="T333 第二轮", reporter=COMMANDER,
                            acceptance="1/2", round_number=2)
        card = self.card("T333")
        self.assertEqual(card["round"], 2)
        self.assertNotEqual(card["roundStartedAt"], "2026-01-01T00:00:00.000Z",
                            "advancing the round must reset its start")
        # A round-less chat block from before the new round stays quarantined on a
        # spawn card (a report card would be skipped as report-owned instead).
        # Drop the report ledger so the card is not skipped as report-owned and
        # the stale-round guard is what gets exercised.
        (pathlib.Path(fleetd.HOME) / "report-authority.json").write_text(
            json.dumps({"version": 1, "tasks": {}}), encoding="utf-8")
        spawn_card = dict(card, source="fleetd-spawn")
        block = {"taskId": "T333", "title": "上一轮", "status": "passed",
                 "round": None, "workerSessionId": None,
                 "acceptance": {"passed": 9, "failed": 0}}
        stats = {}
        [kept] = fleetd.upsert_reports([spawn_card], [block], "session-chatter",
                                       "2026-01-01T00:30:00.000Z", stats=stats)
        self.assertEqual(kept["status"], "verifying")
        self.assertEqual(stats.get("skipped_stale_round"), 1)

    def test_late_round_less_report_from_the_old_worker_is_quarantined(self):
        # The old worker finishes AFTER the new round started, so its event time
        # is later than roundStartedAt: only the worker generation can tell.
        self.write_state([{
            "id": "T333", "title": "T333 新轮", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "roundStartedAt": "2026-02-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 2},
            "updatedAt": "2026-02-01T00:00:00.000Z",
        }])
        block = {"taskId": "T333", "title": "旧 worker 迟到", "status": "passed",
                 "round": None, "workerSessionId": None,
                 "acceptance": {"passed": 9, "failed": 0}}
        stats = {}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [block],
                                       "session-old-worker", "2026-02-02T00:00:00.000Z",
                                       stats=stats)
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["acceptance"], {"passed": 0, "failed": 2})
        self.assertEqual(stats.get("skipped_stale_round"), 1)

    def test_current_worker_round_less_report_still_lands(self):
        self.write_state([{
            "id": "T333", "title": "T333 新轮", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER, "round": 2,
            "roundStartedAt": "2026-02-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
            "updatedAt": "2026-02-01T00:00:00.000Z",
        }])
        block = {"taskId": "T333", "title": "本轮进展", "status": "verifying",
                 "round": None, "workerSessionId": None,
                 "acceptance": {"passed": 1, "failed": 1}}
        [card] = fleetd.upsert_reports(self.read_state()["tasks"], [block],
                                       WORKER_ONE, "2026-02-02T00:00:00.000Z")
        self.assertEqual(card["status"], "verifying")

    def test_repair_refusal_writes_nothing_and_exits_nonzero(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "chat card", "status": "running",
            "workerSessionId": "", "reporterSessionId": WORKER_ONE, "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        before = (pathlib.Path(fleetd.HOME) / "state.json").read_bytes()
        import fleet_state_repair
        with mock.patch.object(sys, "argv",
                               ["fleet_state_repair.py", "--apply",
                                "--set-worker", "T333=" + WORKER_ONE]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = fleet_state_repair.main()
        self.assertEqual(code, 1, "a refused request is not a successful repair")
        self.assertIn("NOT set", err.getvalue())
        self.assertEqual((pathlib.Path(fleetd.HOME) / "state.json").read_bytes(), before,
                         "a refused repair must not rewrite state.json")

    def test_spawn_failure_creates_no_card(self):
        args = self.spawn_args(request_id="spawn-bind-fail")
        self.delayed_result({"id": "spawn-bind-fail", "ok": False,
                             "code": "spawn/create-failed", "message": "boom"})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 3)
        self.assertIsNone(self.card("T333"))

    def test_spawn_without_a_derivable_task_creates_no_card(self):
        code, out, err = self.run_spawn(alias="worker", title="随便一个会话", task=None)
        self.assertEqual(code, 0, err)
        self.assertIn("card:  none", out)
        self.assertIsNone(self.card("T333"))
        self.assertEqual(len(self.read_state()["tasks"]), 1, "only the pre-existing card stays")

    def test_card_write_failure_keeps_a_successful_spawn(self):
        with mock.patch.object(fleetd, "bind_spawn_card",
                               side_effect=fleetd.FleetdError("state.json kept changing")):
            code, out, err = self.run_spawn()
        self.assertEqual(code, 0, "a created Session is a success even when the card cannot be written")
        self.assertIn("was not bound", err)
        self.assertIn("retry (idempotent)", err)
        self.assertIn("--task T333", err,
                      "the recovery hint must keep the card selection")
        self.assertNotIn("report --status running", err,
                         "a full report would reopen a card whose report already landed")
        self.assertIn("card:  T333 NOT bound", out)

    def test_respawn_restores_report_fields_kept_only_by_the_ledger(self):
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 报告卡", reporter=COMMANDER,
                            acceptance="2/2", note="ledger note", evidence=[str(self.root)])
        # Simulate the host's state POST dropping fields it does not know: they
        # survive only in report-authority.json.
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("note", None)
            task.pop("noteAt", None)
            task.pop("evidence", None)
        self.write_state(tasks)
        self.assertNotIn("note", self.card("T333"))
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["note"], "ledger note", "the ledger copy must be restored")
        self.assertTrue(card["evidence"])
        entry = fleetd.load_report_authority()["T333"]
        self.assertEqual(entry.get("note"), "ledger note",
                         "re-anchoring must not drop the last ledger copy")
        self.assertTrue(entry.get("evidence"))

    def test_respawn_clears_the_previous_rounds_lifecycle_marks(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 修复 worker 绑定", "status": "passed",
            "workerSessionId": "", "acceptance": {"passed": 4, "failed": 1},
            "note": "上一轮结论", "evidence": [{"path": "/tmp/round-1.md"}],
            "archivedAt": "2026-01-02T00:00:00.000Z",
            "userConfirmedAt": "2026-01-02T00:00:00.000Z",
            "userConfirmedSource": "fleetd confirm",
            "userConfirmedNote": "old OK",
            "stale": True, "staleSince": "2026-01-02T00:00:00.000Z",
            "staleReason": "no-activity",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        for key in ("archivedAt", "userConfirmedAt", "userConfirmedSource",
                    "userConfirmedNote", "stale", "staleSince", "staleReason"):
            self.assertNotIn(key, card, "%s belongs to the previous round" % key)
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["note"], "上一轮结论")
        self.assertEqual(card["acceptance"], {"passed": 4, "failed": 1})
        self.assertTrue(card["evidence"])
        with self.assertRaises(fleetd.ArchiveConfirmationError):
            fleetd.archive_task("T333")

    def test_spawn_card_update_keeps_a_report_that_landed_first(self):
        state = {"tasks": [{
            "id": "T333", "title": "已交付标题", "status": "passed",
            "workerSessionId": "", "reporterSessionId": COMMANDER,
            "acceptance": {"passed": 3, "failed": 0}, "note": "done",
            "updatedAt": "2026-01-02T00:00:00.000Z",
        }]}
        info = {}
        task, _before, _changed = fleetd.spawn_card_update(
            state, "T333", WORKER_ONE, title="T333 新标题", workspace=str(self.root),
            reporter=COMMANDER, now_iso="2026-01-03T00:00:00.000Z",
            spawn_started_at="2026-01-01T00:00:00.000Z", commander=COMMANDER,
            info=info)
        self.assertIsNone(info.get("workerRejected"))
        self.assertEqual(task["status"], "passed", "a report that landed first wins")
        self.assertEqual(task["title"], "已交付标题")
        self.assertEqual(task["workerSessionId"], WORKER_ONE)
        self.assertEqual(task["note"], "done")
        self.assertEqual(task["acceptance"], {"passed": 3, "failed": 0})

    def test_spawn_bind_only_fills_a_missing_worker_on_a_late_report(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 已交付", "status": "passed",
            "workerSessionId": "", "reporterSessionId": COMMANDER,
            "acceptance": {"passed": 3, "failed": 0}, "note": "done",
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["status"], "passed", "the landed report keeps its status")
        self.assertEqual(card["note"], "done")
        self.assertEqual(card["workerSessionId"], WORKER_ONE, "the missing binding is filled")

    def test_worker_equal_to_reporter_keeps_the_binding_by_swapping_the_reporter(self):
        # The card's own reporter is the new Session; the host would blank
        # worker == reporter, so the bind swaps in the commander and keeps the
        # worker instead of dropping the binding.
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 自汇报", "status": "passed",
            "workerSessionId": "", "reporterSessionId": WORKER_ONE,
            "acceptance": {"passed": 2, "failed": 0}, "note": "worker 自己汇报",
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["reporterSessionId"], COMMANDER,
                         "the reporter moves aside so the host keeps the binding")
        self.assertEqual(card["status"], "passed", "the landed report keeps its status")
        cleaned = [dict(task) for task in self.read_state()["tasks"]]
        fleetd.sanitize_tasks(cleaned, commander=COMMANDER)
        kept = next(task for task in cleaned if task["id"] == "T333")
        self.assertEqual(kept["workerSessionId"], WORKER_ONE,
                         "the swapped binding must survive the host clean pass")

    def test_bound_worker_survives_the_host_sanitize_rule(self):
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card("T333")["workerSessionId"], WORKER_ONE)
        cleaned = [dict(task) for task in self.read_state()["tasks"]]
        fleetd.sanitize_tasks(cleaned, commander=COMMANDER)
        kept = next(task for task in cleaned if task["id"] == "T333")
        self.assertEqual(kept["workerSessionId"], WORKER_ONE,
                         "a legitimate binding must survive the host clean pass")

    def test_in_flight_bind_keeps_the_authority_anchor_on_the_card_timestamp(self):
        # The in-flight path can write (ledger restore) while leaving the card's
        # updatedAt alone. The ledger anchor must then be that same timestamp;
        # anchoring at now_iso would make report_authority_covers false and the
        # card would stop being recognised as fleetd-owned.
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 已交付", reporter=COMMANDER,
                            acceptance="2/2", note="ledger note", evidence=[str(self.root)])
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("note", None)
            task.pop("noteAt", None)
            task["workerSessionId"] = WORKER_ONE
            task["updatedAt"] = "2020-01-01T00:00:00.000Z"
        self.write_state(tasks)
        result = fleetd.bind_spawn_card("T333", WORKER_ONE, title="T333 已交付",
                                        workspace=str(self.root),
                                        spawn_started_at="2019-01-01T00:00:00.000Z")
        card = self.card("T333")
        self.assertEqual(card["note"], "ledger note", "the ledger copy is restored")
        self.assertEqual(card["updatedAt"], "2020-01-01T00:00:00.000Z",
                         "restoring report fields is not activity")
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(entry.get("reportedAt"), card["updatedAt"],
                         "the ledger must describe the card it claims")
        self.assertTrue(fleetd.report_authority_covers(entry, card))
        self.assertTrue(result.get("written"))

        # Even after the host drops `source`, the card stays fleetd-owned.
        stripped = [dict(task) for task in self.read_state()["tasks"]]
        for task in stripped:
            task.pop("source", None)
        stats = {}
        chat = {"taskId": "T333", "title": "chat overwrite", "status": "failed",
                "round": 9, "workerSessionId": None,
                "acceptance": {"passed": 0, "failed": 9}}
        out = fleetd.upsert_reports(stripped, [chat], "session-chatter",
                                    "2099-02-01T00:00:00.000Z", stats=stats)
        kept = next(task for task in out if task["id"] == "T333")
        self.assertEqual(kept["title"], "T333 已交付")
        self.assertEqual(kept["status"], "passed")
        self.assertEqual(stats.get("skipped_report_source"), 1)

    def test_rejected_binding_never_claims_ownership_of_the_card(self):
        # The "new Session" is the commander, so no legal reporter exists: the
        # bind is refused and the card must not gain fleetd ownership either.
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333 老卡", "status": "running",
            "workerSessionId": WORKER_TWO, "reporterSessionId": "session-old-reporter",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }], commander=WORKER_ONE)
        (pathlib.Path(fleetd.HOME) / "report-authority.json").write_text(
            json.dumps({"version": 1, "tasks": {}}), encoding="utf-8")
        info = {}
        task, before, changed = fleetd.spawn_card_update(
            {"tasks": self.read_state()["tasks"]}, "T333", WORKER_ONE,
            title="T333 老卡", workspace=str(self.root), reporter=WORKER_ONE,
            now_iso="2026-05-05T00:00:00.000Z", commander=WORKER_ONE, info=info)
        self.assertEqual(info.get("workerRejected"), "worker-is-commander")
        self.assertEqual(changed, [], "a refused bind writes nothing")
        self.assertEqual(task, before)

    def test_in_flight_bind_reports_the_existing_worker_instead_of_the_new_session(self):
        # A report landed after the spawn started and already bound a DIFFERENT
        # Session. The bind must keep it and say so -- not claim "already bound
        # to <new session>", which would send later work to the wrong Session.
        self.add_session(WORKER_ONE)
        self.add_session(WORKER_TWO)
        self.write_state([{
            "id": "T333", "title": "T333 已绑定", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "updatedAt": "2099-01-01T00:00:00.000Z",
        }])
        (pathlib.Path(fleetd.HOME) / "report-authority.json").write_text(
            json.dumps({"version": 1, "tasks": {}}), encoding="utf-8")
        code, out, err = self.run_spawn(session_id=WORKER_TWO,
                                        reuse_session_id=WORKER_TWO)
        self.assertEqual(code, 0, err)
        self.assertIn("keeps its existing worker", out)
        self.assertNotIn("already bound to " + WORKER_TWO, out)
        self.assertEqual(self.card("T333")["workerSessionId"], WORKER_ONE,
                         "an in-flight report's binding is never stolen")
        self.assertEqual(fleetd.load_report_authority(), {},
                         "keeping a foreign worker must not claim fleetd ownership")

    def test_respawn_advances_the_round_so_the_commander_wake_is_not_deduped(self):
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "verifying", title="T333 第一轮", reporter=COMMANDER,
                            acceptance="1/2")
        first_round = self.card("T333")["round"]
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["round"], first_round + 1,
                         "a re-spawn is a new round")
        self.assertEqual(card["status"], "running")
        # The wake-up is deduped on taskId:round; the new round must be claimable.
        key = "%s:%s" % (card["id"], card["round"])
        self.assertNotEqual(key, "%s:%s" % (card["id"], first_round))
        sent = fleetd.report_notify_key({"id": card["id"], "round": first_round})
        now = fleetd.report_notify_key(card)
        self.assertNotEqual(sent, now, "the new round must not reuse the old wake key")

    def test_report_landing_during_the_spawn_wait_is_not_reset(self):
        self.add_session(WORKER_ONE)
        args = self.spawn_args(request_id="spawn-race", reuse_session_id=WORKER_ONE,
                               timeout=5.0)
        timer = threading.Timer(0.15, lambda: fleetd.apply_report(
            "T333", "passed", title="T333 已交付", acceptance="3/3",
            note="worker 先汇报", reporter=COMMANDER, evidence=[str(self.root)]))
        timer.start()
        self.delayed_result({"id": "spawn-race", "ok": True, "sessionId": WORKER_ONE},
                            delay=1.0)
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = fleetd.command_spawn(args)
        timer.join(5)
        self.assertEqual(code, 0)
        card = self.card("T333")
        self.assertEqual(card["status"], "passed",
                         "a report that landed while the host prompted must not be reset")
        self.assertEqual(card["note"], "worker 先汇报")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)

    def test_repeated_spawn_of_the_same_session_leaves_the_card_unchanged(self):
        first, _out, err = self.run_spawn(request_id="spawn-repeat-1",
                                          reuse_session_id=WORKER_ONE)
        self.assertEqual(first, 0, err)
        second, out, err = self.run_spawn(request_id="spawn-repeat-2",
                                          reuse_session_id=WORKER_ONE)
        self.assertEqual(second, 0, err)
        self.assertIn("already bound", out)
        self.assertEqual(self.card("T333")["status"], "running")

    def test_spawn_card_survives_the_parser_card_cap(self):
        legacy = [
            {"id": "T%03d" % number, "title": "legacy", "workspace": "",
             "workerSessionId": "", "reporterSessionId": "session-chatter",
             "status": "running", "round": 1,
             "updatedAt": "2026-01-01T00:00:00.000Z",
             "acceptance": {"passed": 0, "failed": 0}}
            for number in range(1, 201)
        ]
        spawn_card = {"id": "T999", "title": "spawn card", "workspace": str(self.root),
                      "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
                      "source": "fleetd-spawn", "status": "running", "round": 1,
                      "updatedAt": "2026-01-01T00:00:00.000Z",
                      "acceptance": {"passed": 0, "failed": 0}}
        stats = {}
        tasks = fleetd.upsert_reports(legacy + [spawn_card], [], "session-chatter",
                                      "2026-01-02T00:00:00.000Z", stats=stats)
        by_id = {task["id"]: task for task in tasks}
        self.assertIn("T999", by_id, "the 200-card cap must not evict a spawn card")
        self.assertEqual(by_id["T999"]["workerSessionId"], WORKER_ONE)
        self.assertEqual(len(tasks), 201)

    def test_chat_report_may_update_a_spawn_card_but_keeps_its_worker(self):
        # The spawn card carries no report yet, so a chat block must land (it is
        # the only summary the card would ever get in --no-report-clause mode);
        # the worker binding the spawn wrote has to survive it.
        spawn_card = {"id": "T999", "title": "spawn card", "workspace": "",
                      "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
                      "source": "fleetd-spawn", "status": "running", "round": 1,
                      "updatedAt": "2026-01-01T00:00:00.000Z",
                      "acceptance": {"passed": 0, "failed": 0}}
        chat = {"taskId": "T999", "title": "chat summary", "status": "passed",
                "round": 1, "workerSessionId": None,
                "acceptance": {"passed": 2, "failed": 0}}
        stats = {}
        tasks = fleetd.upsert_reports([spawn_card], [chat], "session-chatter",
                                      "2026-01-02T00:00:00.000Z", stats=stats)
        card = tasks[0]
        self.assertEqual(card["title"], "chat summary", "the chat report must land")
        self.assertEqual(card["status"], "passed")
        self.assertEqual(card["workerSessionId"], WORKER_ONE,
                         "the spawn binding survives the chat report")
        self.assertFalse(stats.get("skipped_report_source"),
                         "a chat report on a spawn card is not skipped")

    def test_respawn_of_a_report_card_reanchors_the_authority(self):
        self.add_session(WORKER_ONE)
        fleetd.apply_report("T333", "passed", title="T333 报告卡", reporter=COMMANDER,
                            acceptance="2/2", note="done", evidence=[str(self.root)])
        code, _out, err = self.run_spawn()
        self.assertEqual(code, 0, err)
        card = self.card("T333")
        self.assertEqual(card["source"], "fleetd-report", "a report card stays report-owned")
        authority = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(authority.get("reportedAt"), card["updatedAt"],
                         "the re-spawn must re-anchor reportedAt on the new updatedAt")

        # The host's state POST may rebuild the card without `source` (it keeps
        # updatedAt); the ledger alone must still protect the new round.
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("source", None)
        self.write_state(tasks)
        stats = {}
        chat = {"taskId": "T333", "title": "chat overwrite", "status": "failed",
                "round": 9, "workerSessionId": None,
                "acceptance": {"passed": 0, "failed": 9}, "conclusion": "", "nextStep": ""}
        out = fleetd.upsert_reports(self.read_state()["tasks"], [chat], "session-chatter",
                                    "2026-02-01T00:00:00.000Z", stats=stats)
        kept = next(task for task in out if task["id"] == "T333")
        self.assertEqual(kept["title"], "T333 修复 worker 绑定")
        self.assertEqual(kept["status"], "running")
        self.assertEqual(kept["workerSessionId"], WORKER_ONE)
        self.assertEqual(stats.get("skipped_report_source"), 1)

    def test_dry_run_announces_the_binding_without_writing_state(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fleetd.command_spawn(self.spawn_args(dry_run=True)), 0)
        self.assertIn("would get workerSessionId", out.getvalue())
        self.assertIsNone(self.card("T333"))
        self.assertFalse(pathlib.Path(fleetd.SPAWN_QUEUE).exists(),
                         "a dry-run must not queue a spawn request")


    def test_timeout_retry_keeps_the_task_binding(self):
        args = self.spawn_args(alias="helper", title="T333 修复绑定",
                               request_id="spawn-retry-task", timeout=0.1, poll=0.01)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 4)
        line = [item for item in err.getvalue().splitlines()
                if "retry (idempotent)" in item][0]
        self.assertIn("--task T333", line,
                      "replaying the printed retry must still bind the card")
        session_id = json.loads(
            pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))["helper"]
        self.assertIn("--reuse-session-id " + session_id, line)
        # Replay the printed command (prompt placeholder filled in) against the
        # fake host and prove the card actually receives the binding.
        tokens = shlex.split(line.split("retry (idempotent): ", 1)[1])
        tokens[tokens.index("--prompt") + 1] = "干活"
        self.assertEqual(tokens[0], "fleetd")
        with mock.patch.object(sys, "argv", ["fleetd.py"] + tokens[1:]), \
                mock.patch.object(fleetd, "wait_spawn_result",
                                  return_value={"ok": True, "sessionId": session_id}), \
                mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            code = fleetd.main()
        self.assertEqual(code, 0)
        card = self.card("T333")
        self.assertIsNotNone(card, "the replayed spawn must create the card")
        self.assertEqual(card["workerSessionId"], session_id)

    def test_timeout_json_carries_the_card_binding_and_retry(self):
        args = self.spawn_args(alias="helper", title="T333 修复绑定",
                               request_id="spawn-retry-json", timeout=0.1, poll=0.01,
                               json=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(args), 4)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["cardBinding"], "T333")
        self.assertIn("--task T333", payload["retry"])

    def test_retry_does_not_reset_a_report_that_landed_before_it(self):
        # Attempt 1 times out; the worker still got the prompt and reported. The
        # report creates a card with no worker. Replaying the printed retry must
        # FILL that binding, not reset the report to a new round.
        self.add_session(WORKER_ONE)
        first = self.spawn_args(request_id="spawn-late-1", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = json.loads(
            pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))["t333"]
        fleetd.apply_report("T333", "passed", title="T333 已交付", reporter=COMMANDER,
                            acceptance="3/3", note="worker 先汇报",
                            evidence=[str(self.root)])
        reported = self.card("T333")
        self.assertEqual(reported["workerSessionId"], "")
        self.assertEqual(reported["status"], "passed")
        self.assertEqual(reported["round"], 1)

        retry = self.spawn_args(request_id="spawn-late-2", timeout=5.0,
                                reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-late-2", "ok": True, "sessionId": session_id})
        with mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(retry), 0)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], session_id,
                         "the retry fills the missing binding")
        self.assertEqual(card["status"], "passed",
                         "the report that landed before the retry keeps its status")
        self.assertEqual(card["round"], 1, "a retry is not a new round")
        self.assertEqual(card["note"], "worker 先汇报")

    def test_retry_after_reconcile_still_keeps_the_landed_report(self):
        # Attempt 1 times out. The worker reports (card: passed, no worker).
        # `main()` then runs reconcile_spawn_pending() on the retry, which sees
        # the session log and DROPS the pending record -- so the retry cannot
        # rely on the stored startedAt. The reuse-session-id intent must still
        # make the bind fill the worker instead of opening a new round.
        self.add_session(WORKER_ONE)
        first = self.spawn_args(request_id="spawn-recon-1", timeout=0.1, poll=0.01)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.command_spawn(first), 4)
        session_id = json.loads(
            pathlib.Path(fleetd.TARGETS_FILE).read_text(encoding="utf-8"))["t333"]
        fleetd.apply_report("T333", "passed", title="T333 已交付", reporter=COMMANDER,
                            acceptance="3/3", note="worker 先汇报",
                            evidence=[str(self.root)])
        # A session log proves delivery, so reconcile drops the pending entry.
        self.add_session(session_id)
        fleetd.reconcile_spawn_pending()
        self.assertEqual(fleetd.read_pending(), [], "precondition: reconcile cleared pending")

        argv = ["fleetd.py", "spawn", "t333", "--cwd", str(self.root),
                "--title", "T333 修复绑定", "--prompt", "干活", "--task", "T333",
                "--reuse-session-id", session_id, "--timeout", "5", "--poll", "0.01"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(fleetd, "wait_spawn_result",
                                  return_value={"ok": True, "sessionId": session_id}), \
                mock.patch.object(fleetd, "wait_session_log", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fleetd.main(), 0)
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], session_id)
        self.assertEqual(card["status"], "passed",
                         "the landed report must survive the retry")
        self.assertEqual(card["round"], 1, "a retry is not a new round")
        self.assertEqual(card["note"], "worker 先汇报")

    def test_repair_reanchors_a_spawn_card_whose_source_was_dropped(self):
        # The host's state POST can drop `source`; only the ledger proves
        # ownership. A repair (--set-worker) bumps updatedAt, so it must decide
        # ownership BEFORE the bump and then re-anchor the card.
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": "", "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1, "note": "spawn note",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        fleetd.remember_report_authority("T333", "2026-01-01T00:00:00.000Z",
                                        self.read_state()["tasks"], [], self.card("T333"))
        tasks = self.read_state()["tasks"]
        for task in tasks:
            task.pop("source", None)          # host dropped it
        self.write_state(tasks)
        self.assertEqual(self.card("T333")["workerSessionId"], "")

        import fleet_state_repair
        with mock.patch.object(sys, "argv",
                               ["fleet_state_repair.py", "--apply",
                                "--set-worker", "T333=" + WORKER_ONE]), \
                contextlib.redirect_stdout(io.StringIO()):
            code = fleet_state_repair.main()
        self.assertEqual(code, 0, "the repair must succeed")
        card = self.card("T333")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertNotEqual(card["updatedAt"], "2026-01-01T00:00:00.000Z",
                            "the repair must have bumped updatedAt")
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(entry.get("reportedAt"), card["updatedAt"],
                         "the repaired source-less card must be re-anchored")
        self.assertTrue(fleetd.report_authority_covers(entry, card))

    def test_not_addressable_prints_a_card_aware_retry(self):
        session_id = "session-unaddressable-worker"
        args = self.spawn_args(request_id="spawn-unaddr-task",
                               reuse_session_id=session_id)
        self.delayed_result({"id": "spawn-unaddr-task", "ok": True, "sessionId": session_id})
        err = io.StringIO()
        with mock.patch.object(fleetd, "wait_session_log", return_value=False), \
                contextlib.redirect_stderr(err):
            self.assertEqual(fleetd.command_spawn(args), 5)
        self.assertIn("--task T333", err.getvalue(),
                      "a created-but-unaddressable Session must keep its card target")
        self.assertIn("fleetd register", err.getvalue())


    def test_restore_reanchor_keeps_ledger_only_workspace_and_waiting_on(self):
        self.write_state([{
            "id": "T333", "title": "T333 报告卡", "status": "passed",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-report", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        # ledger knows workspace/waiting_on; the card lost them to a host POST.
        fleetd.remember_report_authority(
            "T333", "2026-01-01T00:00:00.000Z", self.read_state()["tasks"], [],
            dict(self.card("T333"), workspace="D:/workspace-x", waiting_on="user"))
        tasks = self.read_state()["tasks"]
        task = tasks[0]
        anchor_iso = "2026-03-03T00:00:00.000Z"
        task["updatedAt"] = anchor_iso
        fleetd._sync_archive_authority(task, tasks, anchor_iso, True, [])
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(entry.get("workspace"), "D:/workspace-x",
                         "re-anchoring must not drop the ledger-only workspace")
        self.assertEqual(entry.get("waiting_on"), "user")

    def test_archive_restore_reanchors_a_spawn_card(self):
        self.add_session(WORKER_ONE)
        self.write_state([{
            "id": "T333", "title": "T333 spawn 卡", "status": "running",
            "workerSessionId": WORKER_ONE, "reporterSessionId": COMMANDER,
            "source": "fleetd-spawn", "round": 1,
            "note": "spawn 卡的 note",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }])
        authority = fleetd.load_report_authority()
        fleetd.remember_report_authority("T333", "2026-01-01T00:00:00.000Z",
                                        self.read_state()["tasks"], [], self.card("T333"))
        anchor_iso = "2026-02-02T00:00:00.000Z"
        tasks = self.read_state()["tasks"]
        task = tasks[0]
        task["updatedAt"] = anchor_iso
        fleetd._sync_archive_authority(task, tasks, anchor_iso, True, [])
        entry = fleetd.load_report_authority().get("T333") or {}
        self.assertEqual(entry.get("reportedAt"), anchor_iso,
                         "a restored spawn card must be re-anchored, not left stale")
        self.assertEqual(entry.get("note"), "spawn 卡的 note",
                         "re-anchoring keeps the ledger copy of report fields")
        self.assertTrue(fleetd.report_authority_covers(entry, task))


class BackfillMatchTests(WorkerBindTestBase):
    def test_exact_then_normalized_then_skip(self):
        exact, normalized = fleetd.worker_alias_index({
            "Fleet-Worker": WORKER_ONE, "T169": WORKER_TWO, "lead": COMMANDER,
        })
        self.assertEqual(fleetd.match_worker_alias("Fleet-Worker", exact, normalized),
                         ("Fleet-Worker", WORKER_ONE, "exact", None))
        # NFKC + casefold + punctuation stripped: "t-169" reaches alias "T169".
        self.assertEqual(fleetd.match_worker_alias("t-169", exact, normalized),
                         ("T169", WORKER_TWO, "normalized", None))
        self.assertEqual(fleetd.match_worker_alias("T169 修复绑定", exact, normalized),
                         (None, None, None, "no-alias-match"))
        self.assertEqual(fleetd.match_worker_alias("", exact, normalized),
                         (None, None, None, "empty-title"))

    def test_normalized_collision_with_two_sessions_is_ambiguous(self):
        exact, normalized = fleetd.worker_alias_index({
            "T-169": WORKER_ONE, "t169": WORKER_TWO,
        })
        self.assertEqual(fleetd.match_worker_alias("t 169", exact, normalized),
                         (None, None, None, "ambiguous-alias"))

    def test_two_spellings_of_one_session_are_not_ambiguous(self):
        bare = WORKER_ONE.replace("session-", "", 1)
        exact, normalized = fleetd.worker_alias_index({
            "T169": WORKER_ONE, "t-169": bare,
        })
        alias, session_id, kind, reason = fleetd.match_worker_alias("t 169", exact, normalized)
        self.assertEqual(reason, None, "one Session under two spellings is not ambiguous")
        self.assertEqual(session_id, WORKER_ONE)
        self.assertEqual(kind, "normalized")


class BackfillCommandTests(WorkerBindTestBase):
    def setUp(self):
        super().setUp()
        self.add_session(WORKER_ONE, workspace="--D-workspace-one--")
        self.add_session(WORKER_TWO, workspace="--D-workspace-two--")

    def run_backfill(self, apply=False, json_output=False):
        out = io.StringIO()
        err = io.StringIO()
        args = argparse.Namespace(apply=apply, json=json_output)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_backfill_worker(args)
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_reports_the_plan_without_writing(self):
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": "", "updatedAt": "2026-01-01T00:00:00.000Z"}])
        before = (pathlib.Path(fleetd.HOME) / "state.json").read_bytes()
        code, out, err = self.run_backfill()
        self.assertEqual(code, 0, err)
        self.assertIn("matched: 1", out)
        self.assertIn("dry-run: 将回填 1 张卡", out)
        self.assertEqual((pathlib.Path(fleetd.HOME) / "state.json").read_bytes(), before,
                         "dry-run must not touch state.json")

    def test_apply_fills_only_empty_bindings_and_never_touches_report_fields(self):
        self.write_targets({"t169": WORKER_ONE, "t207": WORKER_TWO})
        self.write_state([
            {"id": "T169", "title": "T169", "status": "passed", "workerSessionId": "",
             "note": "老卡", "acceptance": {"passed": 2, "failed": 1},
             "updatedAt": "2026-01-01T00:00:00.000Z"},
            {"id": "T207", "title": "T207", "status": "running",
             "workerSessionId": "session-keep-me", "updatedAt": "2026-01-02T00:00:00.000Z"},
            {"id": "T300", "title": "没有对应别名", "status": "passed",
             "workerSessionId": "", "updatedAt": "2026-01-03T00:00:00.000Z"},
        ])
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        self.assertIn("applied: 1", out)
        state = self.read_state()
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["T169"]["workerSessionId"], WORKER_ONE)
        self.assertEqual(by_id["T169"]["note"], "老卡")
        self.assertEqual(by_id["T169"]["acceptance"], {"passed": 2, "failed": 1})
        self.assertEqual(by_id["T169"]["updatedAt"], "2026-01-01T00:00:00.000Z",
                         "backfill is not activity: the card timestamp must not change")
        self.assertEqual(by_id["T207"]["workerSessionId"], "session-keep-me",
                         "an existing binding is never overwritten")
        self.assertEqual(by_id["T300"]["workerSessionId"], "")
        self.assertIn("skipped: 1", out)

    def test_backfill_marks_the_cards_it_binds(self):
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": "", "updatedAt": "2026-01-01T00:00:00.000Z"}])
        code, _out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        card = self.card("T169")
        self.assertEqual(card["workerSessionId"], WORKER_ONE)
        self.assertEqual(card["source"], "fleetd-spawn",
                         "a backfilled card must be protected from the 200-card cap")

    def test_apply_is_idempotent(self):
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": "", "updatedAt": "2026-01-01T00:00:00.000Z"}])
        self.run_backfill(apply=True)
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        self.assertIn("matched: 0", out)
        self.assertIn("applied: 0", out)
        self.assertEqual(self.card("T169")["workerSessionId"], WORKER_ONE)

    def test_missing_session_is_skipped_not_written(self):
        self.write_targets({"t404": "session-missing-worker"})
        self.write_state([{"id": "T404", "title": "T404", "status": "running",
                           "workerSessionId": "", "reporterSessionId": COMMANDER}])
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        self.assertIn("session-missing", out)
        self.assertEqual(self.card("T404")["workerSessionId"], "")

    def test_malformed_targets_is_an_environment_error_not_a_traceback(self):
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": ""}])
        pathlib.Path(fleetd.TARGETS_FILE).write_text("{not json", encoding="utf-8")
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 3, "a broken targets.json must exit 3, not raise")
        self.assertIn("not valid JSON", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.card("T169")["workerSessionId"], "")

        json_code, _json_out, json_err = self.run_backfill(apply=True, json_output=True)
        self.assertEqual(json_code, 3)
        self.assertIn("not valid JSON", json_err)

    def test_backfill_uses_the_alias_table_reread_under_the_state_lock(self):
        # `spawn`/`register` rewrite targets.json without touching state.lock, so
        # a snapshot loaded before the lock may be stale. The fresh file wins.
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": "", "updatedAt": "2026-01-01T00:00:00.000Z"}])
        stale = {"t169": WORKER_ONE}
        self.write_targets({"t169": WORKER_TWO})
        result = fleetd.run_worker_backfill(stale, dry_run=True)
        self.assertEqual(result["targetsSnapshotUsed"], "fresh")
        self.assertEqual([entry["workerSessionId"] for entry in result["matched"]],
                         [WORKER_TWO], "the re-pointed alias must win over the snapshot")

    def test_unreadable_sessions_tree_refuses_to_bind(self):
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": "", "updatedAt": "2026-01-01T00:00:00.000Z"}])
        before = (pathlib.Path(fleetd.HOME) / "state.json").read_bytes()
        fleetd.SESSIONS = str(self.root / "missing-sessions")
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 3, "an unscannable sessions tree must not write bindings")
        self.assertIn("UNAVAILABLE", out)
        self.assertIn("refusing", err)
        self.assertEqual((pathlib.Path(fleetd.HOME) / "state.json").read_bytes(), before)
        self.assertEqual(self.card("T169")["workerSessionId"], "")

        payload_code, json_out, _err = self.run_backfill(apply=True, json_output=True)
        self.assertEqual(payload_code, 3)
        payload = json.loads(json_out)
        self.assertFalse(payload["sessionsScanned"])
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["refused"], "session-index-unavailable")
        self.assertEqual(payload["matched"], [])
        self.assertEqual(payload["skipped"][0]["reason"], "session-index-unavailable")

    def test_commander_and_reporter_are_never_bound(self):
        self.write_targets({"commander": COMMANDER, "t500": COMMANDER})
        self.write_state([{"id": "T500", "title": "commander", "status": "running",
                           "workerSessionId": ""}])
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        self.assertIn("worker-is-commander", out)
        self.assertEqual(self.card("T500")["workerSessionId"], "")

    def test_reporter_identity_is_never_bound_as_its_own_worker(self):
        self.add_session(WORKER_TWO)
        self.write_targets({"reporter": WORKER_TWO})
        self.write_state([{"id": "T501", "title": "reporter", "status": "running",
                           "workerSessionId": "", "reporterSessionId": WORKER_TWO}])
        code, out, err = self.run_backfill(apply=True)
        self.assertEqual(code, 0, err)
        self.assertIn("worker-is-reporter", out)
        self.assertEqual(self.card("T501")["workerSessionId"], "")

    def test_json_output_carries_the_plan(self):
        self.write_targets({"t169": WORKER_ONE})
        self.write_state([{"id": "T169", "title": "T169", "status": "passed",
                           "workerSessionId": ""}])
        code, out, err = self.run_backfill(json_output=True)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dryRun"])
        self.assertEqual(payload["before"]["cards"], 1)
        self.assertEqual(payload["matched"][0]["taskId"], "T169")
        self.assertEqual(payload["matched"][0]["workerSessionId"], WORKER_ONE)


class BlackBoxTests(unittest.TestCase):
    """End-to-end in a throwaway FLEET_HOME: real subprocesses, file bridge only."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "dsh-fleet"
        self.home.mkdir()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        shutil.copy2(pathlib.Path(fleetd.__file__), self.tools / "fleetd.py")
        self.env = dict(os.environ, DSH_HOME=str(self.root), FLEET_HOME=str(self.home),
                        PYTHONIOENCODING="utf-8")

    def run_cli(self, *arguments, timeout=90):
        return subprocess.run(
            [sys.executable, str(self.tools / "fleetd.py")] + list(arguments),
            cwd=str(self.root), env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )

    def add_session(self, session_id):
        log = self.root / "sessions" / "--D-dsh-fleet--" / session_id / "session.v4.jsonl.zstd"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")

    def write_state(self, tasks):
        (self.home / "state.json").write_text(json.dumps({
            "version": 2, "commanderSessionId": COMMANDER, "briefings": {},
            "tasks": tasks, "hiddenSessions": [], "updatedAt": "2026-01-01T00:00:00.000Z",
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_spawn_binds_the_card_and_backfill_is_dry_run_first(self):
        session = "session-blackbox-worker"
        self.add_session(session)
        self.write_state([])
        (self.tools / "targets.json").write_text(json.dumps({
            "lead": COMMANDER, "commander": COMMANDER,
        }), encoding="utf-8")
        (self.home / "spawn-result.jsonl").write_text("", encoding="utf-8")

        def fake_host():
            deadline = time.time() + 30
            while time.time() < deadline:
                queue = self.home / "spawn-queue.jsonl"
                if queue.exists():
                    lines = [line for line in queue.read_text(encoding="utf-8").splitlines()
                             if line.strip()]
                    if lines:
                        request = json.loads(lines[-1])
                        with open(self.home / "spawn-result.jsonl", "a", encoding="utf-8") as handle:
                            handle.write(json.dumps({
                                "id": request["id"], "ok": True,
                                "sessionId": request["sessionId"],
                                "title": request["title"],
                            }, ensure_ascii=False) + "\n")
                        return
                time.sleep(0.05)

        host = threading.Thread(target=fake_host, daemon=True)
        host.start()
        spawned = self.run_cli(
            "spawn", "t333", "--cwd", str(self.root), "--title", "T333 黑盒绑定",
            "--prompt", "干活", "--task", "T333", "--reuse-session-id", session,
            "--timeout", "20", "--address-timeout", "5", "--poll", "0.05",
        )
        host.join(30)
        self.assertEqual(spawned.returncode, 0, spawned.stderr)
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        card = next(task for task in state["tasks"] if task["id"] == "T333")
        self.assertEqual(card["workerSessionId"], session)
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["reporterSessionId"], COMMANDER)

        # A second historical card the backfill must fill (and nothing else).
        second = "session-backfill-worker"
        self.add_session(second)
        state["tasks"].append({"id": "T169", "title": "t169", "status": "passed",
                               "workerSessionId": "", "acceptance": {"passed": 4, "failed": 0},
                               "updatedAt": "2025-12-01T00:00:00.000Z"})
        (self.home / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        targets = json.loads((self.tools / "targets.json").read_text(encoding="utf-8"))
        targets["t169"] = second
        (self.tools / "targets.json").write_text(json.dumps(targets), encoding="utf-8")

        dry = self.run_cli("backfill-worker")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("将回填 1 张卡", dry.stdout)
        after_dry = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        t169 = next(task for task in after_dry["tasks"] if task["id"] == "T169")
        self.assertEqual(t169["workerSessionId"], "", "dry-run must not write")

        applied = self.run_cli("backfill-worker", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("applied: 1", applied.stdout)
        after_apply = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        cards = {task["id"]: task for task in after_apply["tasks"]}
        self.assertEqual(cards["T169"]["workerSessionId"], second)
        self.assertEqual(cards["T169"]["updatedAt"], "2025-12-01T00:00:00.000Z")
        self.assertEqual(cards["T169"]["acceptance"], {"passed": 4, "failed": 0})
        self.assertEqual(cards["T333"]["workerSessionId"], session,
                         "the backfill must not disturb a spawn-bound card")


if __name__ == "__main__":
    unittest.main()
