"""Unit tests for the T180 lifecycle rules: card contract, `fleetd gc`, silence net.

Run:  python -m pytest tools/tests -q

Everything is offline: state.json + real zstd session logs in a temporary home.
`gc` decisions are pure functions of state + file mtimes, so the windows can be
exercised with a fixed `now` instead of sleeping.
"""
import argparse
import contextlib
import datetime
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
import fleet_lifecycle as lifecycle  # noqa: E402

NOW = datetime.datetime(2026, 12, 1, 10, 0, 0, tzinfo=datetime.timezone.utc)


def iso_minutes_ago(minutes, now=NOW):
    return (now - datetime.timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


def card(task_id="T01", status="running", worker="session-w1", **extra):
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
        "reportedAt": iso_minutes_ago(10),
        "updatedAt": iso_minutes_ago(10),
    }
    base.update(extra)
    return base


class LifecycleBase(unittest.TestCase):
    def setUp(self):
        self._saved = {name: getattr(fleetd, name) for name in
                       ("HOME", "SESSIONS", "TARGETS_FILE", "SPAWN_PENDING")}
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        fleetd.HOME = str(self.root / "dsh-fleet")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.SPAWN_PENDING = str(self.root / "spawn-pending.jsonl")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)
        self.addCleanup(self._restore)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)

    # -- fixtures ---------------------------------------------------------
    def write_state(self, tasks, commander="session-commander"):
        with open(fleetd.state_path(), "w", encoding="utf-8", newline="\n") as handle:
            json.dump({
                "version": 2,
                "commanderSessionId": commander,
                "briefings": {},
                "tasks": tasks,
                "hiddenSessions": [],
                "updatedAt": iso_minutes_ago(0),
            }, handle, ensure_ascii=False, indent=2)

    def read_state(self):
        with open(fleetd.state_path(), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def state_bytes(self):
        with open(fleetd.state_path(), "rb") as handle:
            return handle.read()

    def write_targets(self, targets):
        pathlib.Path(fleetd.TARGETS_FILE).write_text(json.dumps(targets), encoding="utf-8")

    def write_session(self, session_id, events, age_minutes=10, workspace="--test--"):
        path = os.path.join(fleetd.SESSIONS, workspace, session_id, "session.v4.jsonl.zstd")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            for event in events:
                payload = json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n"
                handle.write(zstd.ZstdCompressor().compress(payload))
        stamp = time.time() - age_minutes * 60
        os.utime(path, (stamp, stamp))
        return path

    @staticmethod
    def turn_end(minutes_ago=10):
        return {"type": "turn/end", "seq": 9,
                "time": int((time.time() - minutes_ago * 60) * 1000),
                "data": {"turn": 1, "reason": "end"}}

    # -- command wrappers -------------------------------------------------
    def gc(self, **overrides):
        values = dict(apply=False, dry_run=True, archive_hours=None, stale_minutes=None,
                      paused_hours=None, archive_paused=False, task=None, json=False,
                      now=NOW.isoformat())
        values.update(overrides)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_gc(argparse.Namespace(**values))
        return code, out.getvalue(), err.getvalue()

    def gc_plan(self, **overrides):
        code, out, err = self.gc(json=True, **overrides)
        return code, json.loads(out)

    def sweep(self, **overrides):
        values = dict(json=True, apply=False, task=None, session=None,
                      minutes=3, strikes=2, nudge=True)
        values.update(overrides)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_sweep(argparse.Namespace(**values))
        return code, json.loads(out.getvalue()), err.getvalue()

    def relay_queue(self):
        path = fleetd.relay_queue_path()
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def report(self, **overrides):
        values = dict(task="T07", status="running", title=None, acceptance=None,
                      note=None, evidence=None, worker=None, round_number=None,
                      reporter=None, force=False, dry_run=False, strict_evidence=False,
                      strict=False, owner=None, next_action=None, object=None,
                      depends_on=None, decision_json=None, json=False)
        values.update(overrides)
        return fleetd.command_report(argparse.Namespace(**values))


class ReportContractTests(LifecycleBase):
    def test_missing_next_action_warns_and_dry_run_writes_nothing(self):
        self.write_state([card("T07")])
        before = self.state_bytes()
        code = self.report(dry_run=True, task="T07", status="running",
                           reporter="session-commander", owner="lead")
        self.assertEqual(code, 0)
        code = self.report(dry_run=False, task="T07", status="running",
                           reporter="session-commander", note="x")
        self.assertEqual(code, 0)
        state = self.read_state()
        self.assertNotEqual(before, self.state_bytes())
        self.assertNotIn("next_action", state["tasks"][0])

    def test_warning_names_the_missing_field(self):
        self.write_state([card("T07")])
        result = fleetd.apply_report(task_id="T07", status="running",
                                     reporter="session-commander")
        joined = " ".join(result["warnings"])
        self.assertIn("next_action", joined)
        self.assertIn("待补充下一步", joined)

    def test_strict_refuses_to_write_an_incomplete_card(self):
        self.write_state([card("T07")])
        before = self.state_bytes()
        code = self.report(task="T07", status="running", reporter="session-commander",
                           strict=True, owner="lead")
        self.assertEqual(code, 1, "strict must exit 1 before touching state")
        self.assertEqual(before, self.state_bytes())

    def test_strict_accepts_a_complete_card(self):
        self.write_state([])
        code = self.report(task="T08", status="running", reporter="session-commander",
                           owner="lead", next_action="等 lead 验收", strict=True)
        self.assertEqual(code, 0)
        task = self.read_state()["tasks"][0]
        self.assertEqual(task["owner"], "lead")
        self.assertEqual(task["next_action"], "等 lead 验收")
        self.assertIn("updatedAt", task)

    def test_owner_must_be_an_alias_and_next_action_one_line(self):
        self.write_state([card("T07")])
        code = self.report(task="T07", status="running", reporter="session-commander",
                           owner="session-12345678-aaaa-bbbb")
        self.assertEqual(code, 1)
        code = self.report(task="T07", status="running", reporter="session-commander",
                           next_action="第一行\n第二行")
        self.assertEqual(code, 1)

    def test_objects_are_stored_as_kind_value_pairs(self):
        self.write_state([card("T07")])
        code = self.report(task="T07", status="running", reporter="session-commander",
                           owner="t07", next_action="等评审", object=["mr=784!1199", "head=abc123"])
        self.assertEqual(code, 0)
        task = self.read_state()["tasks"][0]
        self.assertEqual(task["objects"], ["mr=784!1199", "head=abc123"])


class GcTests(LifecycleBase):
    """Converged T180 rule set: `gc` only archives passed cards.

    T180 first shipped a five-state lifecycle (stale mark, external-object
    probes, missing-next_action hints). The converged rule set kept only
    "archive passed cards older than the window", so these assertions were
    rewritten to the shipped behaviour instead of being deleted. Dry-run still
    exits 2 while a card is archivable.
    """

    def test_dry_run_lists_archive_plan_without_writing(self):
        self.write_state([card("T01", status="passed", updatedAt=iso_minutes_ago(30 * 60))])
        before = self.state_bytes()
        code, payload = self.gc_plan()
        self.assertEqual(code, 2, "drift must be exit 2")
        self.assertTrue(payload["dryRun"])
        self.assertEqual([entry["taskId"] for entry in payload["plan"]], ["T01"])
        self.assertIn("passed", payload["plan"][0]["reason"])
        self.assertEqual(payload["archived"], [])
        self.assertEqual(before, self.state_bytes(), "dry-run must never write state")

    def test_apply_archives_and_is_idempotent(self):
        self.write_state([card("T01", status="passed", updatedAt=iso_minutes_ago(30 * 60))])
        code, payload = self.gc_plan(apply=True)
        self.assertEqual(code, 0)
        self.assertEqual(payload["archived"], ["T01"])
        task = self.read_state()["tasks"][0]
        self.assertIn("archivedAt", task)
        code, payload = self.gc_plan()
        self.assertEqual(code, 0, "an archived card leaves the working set")
        self.assertEqual(payload["plan"], [])

    def test_running_card_is_not_staled_by_converged_gc(self):
        self.write_state([card("T02", status="running", updatedAt=iso_minutes_ago(90))])
        self.write_session("session-w1", [self.turn_end()], age_minutes=120)
        code, payload = self.gc_plan()
        self.assertEqual(code, 0)
        self.assertEqual(payload["plan"], [], "gc no longer writes a stale mark")
        self.assertNotIn("stale", self.read_state()["tasks"][0])

    def test_worker_activity_after_the_card_update_keeps_it_fresh(self):
        self.write_state([card("T02", status="running", updatedAt=iso_minutes_ago(90))])
        # The session log was written 5 minutes ago: the worker is active.
        self.write_session("session-w1", [self.turn_end()], age_minutes=5)
        code, payload = self.gc_plan()
        self.assertEqual(code, 0)
        self.assertEqual(payload["plan"], [])

    def test_external_objects_do_not_drive_gc(self):
        self.write_state([card("T10", status="running", updatedAt=iso_minutes_ago(90),
                               workspace=str(TOOLS.parent), objects=["head=0000000000"])])
        self.write_session("session-w1", [self.turn_end(minutes_ago=120)], age_minutes=120)
        code, payload = self.gc_plan()
        self.assertEqual(code, 0, "converged gc does not probe external objects")
        self.assertEqual(payload["plan"], [])
        self.assertNotIn("objectsChangedAt", self.read_state()["tasks"][0])

    def test_gc_leaves_a_legacy_stale_mark_alone(self):
        self.write_state([card("T02", status="running", updatedAt=iso_minutes_ago(90),
                               stale=True, staleSince=iso_minutes_ago(60),
                               staleReason="old")])
        self.write_session("session-w1", [self.turn_end()], age_minutes=2)
        code, payload = self.gc_plan()
        self.assertEqual(code, 0)
        self.assertEqual(payload["plan"], [])
        self.assertIs(self.read_state()["tasks"][0].get("stale"), True,
                      "gc is archive-only; it never rewrites the stale mark")

    def test_paused_cards_are_not_archived(self):
        self.write_state([card("T03", status="paused", updatedAt=iso_minutes_ago(72 * 60))])
        code, payload = self.gc_plan()
        self.assertEqual(code, 0, "a paused card is advisory only")
        self.assertEqual(payload["plan"], [])
        code, payload = self.gc_plan(apply=True, archive_paused=True)
        self.assertEqual(code, 0)
        self.assertEqual(payload["archived"], [],
                         "converged gc only archives passed cards")

    def test_archived_cards_are_out_of_scope(self):
        self.write_state([
            card("T04", status="running", updatedAt=iso_minutes_ago(120), archivedAt=iso_minutes_ago(1)),
            card("T05", status="running", updatedAt=iso_minutes_ago(2), next_action=""),
        ])
        code, payload = self.gc_plan()
        self.assertEqual(payload["plan"], [], "archived cards are out of scope")
        self.assertEqual(code, 0)
        self.assertNotIn("missingNextAction", payload,
                         "the next_action hint belongs to the card view, not gc")

    def test_broken_state_exits_3(self):
        pathlib.Path(fleetd.state_path()).write_text("{not json", encoding="utf-8")
        code, out, err = self.gc()
        self.assertEqual(code, 3)
        self.assertIn("error", err)


class SilenceTests(LifecycleBase):
    def seed_silent_card(self, age_minutes=30):
        self.write_state([card("T09", status="running", updatedAt=iso_minutes_ago(age_minutes))])
        self.write_session("session-w1", [self.turn_end()], age_minutes=age_minutes + 1)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})

    def test_one_sighting_only_records_a_strike(self):
        self.seed_silent_card()
        code, payload, _err = self.sweep()
        self.assertEqual(code, 0)
        silence = payload["silence"]
        self.assertEqual(len(silence["silent"]), 1)
        self.assertEqual(silence["nudged"], [])
        self.assertEqual(silence["waiting"][0]["count"], 1)
        self.assertEqual(self.relay_queue(), [], "first sighting must not send anything")

    def test_second_sighting_nudges_worker_and_lead(self):
        self.seed_silent_card()
        self.sweep()
        code, payload, _err = self.sweep()
        silence = payload["silence"]
        self.assertEqual(len(silence["nudged"]), 1)
        queued = self.relay_queue()
        self.assertEqual(len(queued), 2, "one nudge to the worker, one notice to lead")
        by_session = {entry["sessionId"]: entry for entry in queued}
        self.assertIn("session-w1", by_session)
        self.assertIn("session-commander", by_session)
        self.assertIn("请立刻执行", by_session["session-w1"]["text"])
        self.assertIn("tools/fleetd.py report", by_session["session-w1"]["text"])
        self.assertIn("T09", by_session["session-w1"]["text"])
        self.assertIn("w1 未上报", by_session["session-commander"]["text"])
        # A third pass must not repeat the same turn-end nudge.
        self.sweep()
        self.assertEqual(len(self.relay_queue()), 2, "one epoch gets exactly one nudge")

    def test_no_nudge_flag_counts_strikes_but_sends_nothing(self):
        self.seed_silent_card()
        self.sweep(nudge=False)
        code, payload, _err = self.sweep(nudge=False)
        self.assertEqual(payload["silence"]["nudged"], [])
        self.assertEqual(self.relay_queue(), [])
        self.assertTrue(payload["silence"]["skipped"])

    def test_threshold_is_three_minutes_and_new_activity_resets(self):
        self.write_state([card("T09", status="running", updatedAt=iso_minutes_ago(1))])
        self.write_session("session-w1", [self.turn_end(minutes_ago=1)], age_minutes=1)
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [], "a 1m-old turn is not silent yet")
        # A new turn-end (new epoch) restarts the strike counter: two sightings
        # are needed again before the nudge.
        self.write_session("session-w1", [self.turn_end(minutes_ago=30)], age_minutes=30)
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["nudged"], [])
        self.assertEqual(payload["silence"]["waiting"][0]["count"], 1)
        _code, payload, _err = self.sweep()
        self.assertEqual(len(payload["silence"]["nudged"]), 1)

    def test_patrol_runs_the_same_net(self):
        self.seed_silent_card()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            first = fleetd.patrol_once(notify=True)
        self.assertEqual(first["silence"]["nudged"], [])
        with contextlib.redirect_stdout(out):
            second = fleetd.patrol_once(notify=True)
        self.assertEqual(len(second["silence"]["nudged"]), 1)
        self.assertEqual(len(self.relay_queue()), 2)


class SilentWorkerCardUpdateTests(LifecycleBase):
    """T365: a card written after the worker's turn ended counts as reported."""

    def silence_observations(self):
        path = pathlib.Path(fleetd.HOME) / lifecycle.SILENCE_FILE
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8")).get("observations", {})

    def seed_unreported_card(self, task_id="T20"):
        """30m-old card + a turn that ended 30m ago: would alert without a report."""
        self.write_state([card(task_id, status="running",
                               updatedAt=iso_minutes_ago(30))])
        self.write_session("session-w1", [self.turn_end(minutes_ago=30)],
                           age_minutes=30)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})

    def test_1_lead_report_after_turn_end_is_not_silent(self):
        self.seed_unreported_card("T20")
        # Build a real 2-strike history first, so this also proves the clear.
        self.sweep(nudge=False)
        _code, payload, _err = self.sweep(nudge=False)
        self.assertEqual([item["taskId"] for item in payload["silence"]["silent"]],
                         ["T20"])
        self.assertIn("T20", " ".join(self.silence_observations()))

        code = self.report(task="T20", status="running", reporter="session-commander",
                           owner="lead", acceptance="5/6", note="lead 代写卡",
                           next_action="等 lead 验收")
        self.assertEqual(code, 0)
        self.assertNotIn("T20", " ".join(self.silence_observations()),
                         "report must clear the stale strikes immediately")
        authority = fleetd.load_report_authority()
        self.assertIn("T20", authority)
        self.assertIn("reportedAt", authority["T20"])

        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [],
                         "a lead-written card after turn/end is reported")
        self.assertEqual([item["taskId"] for item in payload["silence"]["reported"]],
                         ["T20"])
        self.assertEqual(payload["silence"]["nudged"], [])
        self.assertEqual(
            [entry for entry in self.relay_queue() if entry.get("source") == "fleet-silence"],
            [], "no silent-worker nudge/alert may be queued")

    def test_2_worker_own_report_after_turn_end_is_not_silent(self):
        self.seed_unreported_card("T21")
        code = self.report(task="T21", status="running", reporter="session-w1",
                           owner="w1", acceptance="5/6",
                           note="worker 自己写卡", next_action="等 lead 验收")
        self.assertEqual(code, 0)
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [])
        self.assertEqual([item["taskId"] for item in payload["silence"]["reported"]],
                         ["T21"])
        self.assertEqual(
            [entry for entry in self.relay_queue() if entry.get("source") == "fleet-silence"],
            [], "the worker's own card must not be nudged as silent")

    def test_3_no_card_update_after_turn_end_still_alerts(self):
        self.seed_unreported_card("T23")
        self.sweep()
        _code, payload, _err = self.sweep()
        self.assertEqual([item["taskId"] for item in payload["silence"]["silent"]],
                         ["T23"], "a genuinely silent turn must still alert")
        self.assertEqual(len(payload["silence"]["nudged"]), 1)
        self.assertEqual(payload["silence"]["reported"], [])
        queued = {entry["sessionId"]: entry for entry in self.relay_queue()}
        lead_text = queued["session-commander"]["text"]
        self.assertIn("判定依据", lead_text)
        self.assertIn("卡片最后更新", lead_text)
        self.assertIn("本轮首次回合结束", lead_text)
        self.assertIn("未在本轮首次回合结束后更新", lead_text)
        self.assertIn("容差 60s", lead_text)
        self.assertIn("判定依据", queued["session-w1"]["text"])

    def test_4_force_report_after_turn_end_is_not_silent(self):
        self.write_state([card("T22", status="passed", updatedAt=iso_minutes_ago(30))])
        self.write_session("session-w1", [self.turn_end(minutes_ago=30)],
                           age_minutes=30)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})
        code = self.report(task="T22", status="running", reporter="session-commander",
                           owner="lead", force=True, acceptance="5/6",
                           note="--force 代写卡", next_action="等 lead 验收")
        self.assertEqual(code, 0, "force is required to revive a terminal card")
        authority = fleetd.load_report_authority()
        self.assertIn("T22", authority)
        self.assertEqual(authority["T22"]["reportedAt"],
                         self.read_state()["tasks"][0]["updatedAt"],
                         "force must still re-anchor report authority")
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [])
        self.assertEqual([item["taskId"] for item in payload["silence"]["reported"]],
                         ["T22"])
        self.assertEqual(payload["silence"]["nudged"], [])

    def test_5_report_once_in_the_round_covers_later_turn_ends(self):
        # A worker that keeps ending turns after the lead already reported the
        # round must not be re-alerted for every later turn/end in that round.
        now = time.time()

        def iso_at(minutes_ago):
            return datetime.datetime.fromtimestamp(
                now - minutes_ago * 60).astimezone().isoformat(timespec="seconds")

        first_end = int((now - 40 * 60) * 1000)
        later_end = int((now - 10 * 60) * 1000)
        self.write_state([card(
            "T24", status="running", round=1,
            roundStartedAt=iso_at(50), updatedAt=iso_at(20), reportedAt=iso_at(20))])
        self.write_session("session-w1", [
            {"type": "turn/end", "seq": 1, "time": first_end, "data": {"turn": 1}},
            {"type": "turn/start", "seq": 2, "time": first_end + 1000, "data": {"turn": 2}},
            {"type": "turn/end", "seq": 3, "time": later_end, "data": {"turn": 2}},
        ], age_minutes=10)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [],
                         "the round was reported after its first turn/end")
        self.assertEqual([item["taskId"] for item in payload["silence"]["reported"]],
                         ["T24"])
        self.assertEqual(payload["silence"]["nudged"], [])

    def test_6_a_new_round_rearms_the_net(self):
        # The previous round's report must NOT silence the new round.
        now = time.time()

        def iso_at(minutes_ago):
            return datetime.datetime.fromtimestamp(
                now - minutes_ago * 60).astimezone().isoformat(timespec="seconds")

        self.write_state([card(
            "T25", status="running", round=2,
            roundStartedAt=iso_at(5), updatedAt=iso_at(20),
            reportedAt=iso_at(20))])
        self.write_session("session-w1", [self.turn_end(minutes_ago=4)],
                           age_minutes=4)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})
        self.sweep()
        _code, payload, _err = self.sweep()
        self.assertEqual([item["taskId"] for item in payload["silence"]["silent"]],
                         ["T25"], "a new round starts unreported even if the old one was")
        self.assertEqual(len(payload["silence"]["nudged"]), 1)

    def test_7_any_writer_after_turn_end_clears_existing_strikes(self):
        # Scenario ① uses `report`; this covers the parser/beat path (anyone
        # successfully updating the card) and proves the strike ledger is cleared
        # without sending another reminder.
        now = time.time()

        def iso_at(minutes_ago):
            return datetime.datetime.fromtimestamp(
                now - minutes_ago * 60).astimezone().isoformat(timespec="seconds")

        first_end = int((now - 40 * 60) * 1000)
        self.write_state([card(
            "T26", status="running", round=1,
            roundStartedAt=iso_at(50), updatedAt=iso_at(50), reportedAt=iso_at(50))])
        self.write_session("session-w1", [
            {"type": "turn/end", "seq": 1, "time": first_end, "data": {"turn": 1}},
        ], age_minutes=40)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})
        self.sweep(nudge=False)
        _code, payload, _err = self.sweep(nudge=False)
        self.assertEqual([item["taskId"] for item in payload["silence"]["silent"]],
                         ["T26"])
        self.assertIn("T26", " ".join(self.silence_observations()))

        state = self.read_state()
        state["tasks"][0]["lastBeatAt"] = iso_at(5)
        state["tasks"][0]["lastBeatNote"] = "lead beat: 已上报"
        self.write_state(state["tasks"])
        _code, payload, _err = self.sweep()
        self.assertEqual(payload["silence"]["silent"], [])
        self.assertEqual([item["taskId"] for item in payload["silence"]["reported"]],
                         ["T26"])
        self.assertEqual([item["taskId"] for item in payload["silence"]["cleared"]],
                         ["T26"])
        self.assertNotIn("T26", " ".join(self.silence_observations()))
        self.assertEqual(
            [entry for entry in self.relay_queue() if entry.get("source") == "fleet-silence"],
            [])


class StalledWorkerTests(LifecycleBase):
    """T369: a worker silent mid-turn is marked ⚠stalled and the lead told once.

    The mark is a field pair (`stalledAt`/`stalledReason`) — never a status — so
    every existing status consumer keeps working. `turn/end` stays with the
    silent-worker net: one incident must not alert twice.
    """

    NOW_MS = int(NOW.timestamp() * 1000)

    def stalled_events(self, minutes_ago, last="assistant/message"):
        return [
            {"type": "turn/start", "seq": 1,
             "time": self.NOW_MS - int((minutes_ago + 5) * 60000)},
            {"type": last, "seq": 2,
             "time": self.NOW_MS - int(minutes_ago * 60000)},
        ]

    def seed(self, task_id="T30", status="running", minutes_ago=12,
             last="assistant/message", **extra):
        self.write_state([card(task_id, status=status, **extra)])
        self.write_session("session-w1", self.stalled_events(minutes_ago, last),
                           age_minutes=minutes_ago)
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})

    def detect(self, minutes=None):
        fleetd._SESSION_TAIL_CACHE.clear()
        return lifecycle.detect_stalled_workers(
            fleetd, self.read_state()["tasks"], minutes=minutes, now=NOW)

    def mark(self, minutes=None):
        items, _skipped = self.detect(minutes=minutes)
        result = fleetd.apply_stalled_marks(
            items, notify=True, commander="session-commander", minutes=minutes, now=NOW)
        return items, result

    def test_silent_past_threshold_is_a_stall(self):
        self.seed(minutes_ago=12)
        items, _skipped = self.detect()
        self.assertEqual([item["taskId"] for item in items], ["T30"])
        item = items[0]
        self.assertEqual(item["status"], "running")
        self.assertAlmostEqual(item["ageMinutes"], 12.0, places=1)
        self.assertEqual(item["lastEvent"], "assistant/message")
        self.assertEqual(item["stalledAt"], item["lastActivityAt"])
        self.assertEqual(item["key"],
                         "STALL:T30:1:%d" % item["lastActivityMs"])

    def test_below_threshold_is_not_a_stall(self):
        self.seed(minutes_ago=2)
        items, _skipped = self.detect()
        self.assertEqual(items, [])

    def test_turn_end_is_left_to_the_silent_worker_net(self):
        self.seed(minutes_ago=30, last="turn/end")
        items, skipped = self.detect()
        self.assertEqual(items, [], "turn/end must not be double-alerted as a stall")
        self.assertTrue(any("turn/end" in entry["reason"] for entry in skipped))

    def test_only_running_queued_dispatched_are_in_scope(self):
        self.write_state([
            card("T31", status="running"),
            card("T32", status="queued"),
            card("T33", status="dispatched"),
            card("T34", status="verifying"),
            card("T35", status="needs_decision"),
            card("T36", status="blocked"),
            card("T37", status="running", archivedAt=iso_minutes_ago(1)),
            card("T38", status="running", worker=""),
        ])
        self.write_session("session-w1", self.stalled_events(12), age_minutes=12)
        items, _skipped = self.detect()
        self.assertEqual([item["taskId"] for item in items], ["T31", "T32", "T33"])

    def test_a_live_tool_call_is_not_stalled(self):
        self.seed(minutes_ago=1, last="tool/call")
        items, _skipped = self.detect()
        self.assertEqual(items, [], "a long command that keeps emitting events is alive")

    def test_mark_notify_once_then_clear_on_recovery(self):
        self.seed(minutes_ago=12)
        items, result = self.mark()
        self.assertEqual([item["taskId"] for item in items], ["T30"])
        self.assertEqual([entry["taskId"] for entry in result["notified"]], ["T30"])
        card = self.read_state()["tasks"][0]
        self.assertEqual(card["status"], "running",
                         "stalled is an observability field, never a new status")
        self.assertEqual(card["stalledAt"], items[0]["lastActivityAt"])
        self.assertIn("assistant/message", card["stalledReason"])
        self.assertIn("阈值 10", card["stalledReason"])
        self.assertEqual(card["stalledNotifyKey"], items[0]["key"])
        queued = [entry for entry in self.relay_queue()
                  if entry.get("source") == "fleet-stalled"]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["sessionId"], "session-commander")
        self.assertIn("T30", queued[0]["text"])
        self.assertIn("停摆", queued[0]["text"])

        # Repeated pass over the same epoch: mark confirmed, nothing re-sent.
        _items, second = self.mark()
        self.assertEqual(second["notified"], [])
        self.assertEqual(len([entry for entry in self.relay_queue()
                              if entry.get("source") == "fleet-stalled"]), 1)

        # A new session event is the recovery signal: fields cleared, no alert.
        self.write_session("session-w1", [
            {"type": "turn/start", "seq": 1,
             "time": self.NOW_MS - int(20 * 60000)},
            {"type": "tool/call", "seq": 2,
             "time": self.NOW_MS - int(1 * 60000)},
        ], age_minutes=1)
        items, result = self.mark()
        self.assertEqual(items, [])
        self.assertEqual(result["cleared"], ["T30"])
        card = self.read_state()["tasks"][0]
        self.assertNotIn("stalledAt", card)
        self.assertNotIn("stalledReason", card)
        self.assertEqual(card["status"], "running")
        self.assertNotIn("T30", [entry["taskId"] for entry in result["notified"]])
        self.assertEqual(len([entry for entry in self.relay_queue()
                              if entry.get("source") == "fleet-stalled"]), 1)

    def test_patrol_marks_but_does_not_double_alert_a_block_notice(self):
        # patrol already sends a `fleet-block` notice for this exact epoch; the
        # stalled path must mark the card and stay quiet, or the lead sees two
        # messages for one incident.
        self.seed(minutes_ago=12)
        first = fleetd.patrol_once(notify=True, now=NOW)
        self.assertEqual([item["taskId"] for item in first["stalled"]["detected"]],
                         ["T30"])
        self.assertEqual([entry["taskId"] for entry in first["stalled"]["marked"]],
                         ["T30"])
        self.assertEqual(len(self.relay_queue()), 1,
                         "one incident -> exactly one lead notification")
        self.assertEqual(self.relay_queue()[0]["source"], "fleet-block")
        self.assertTrue(any("blocked notice already told the lead" in entry["reason"]
                            for entry in first["stalled"]["skipped"]))

        second = fleetd.patrol_once(notify=True, now=NOW)
        self.assertEqual(second["stalled"]["notified"], [])
        self.assertEqual(len(self.relay_queue()), 1, "a repeated patrol must not re-send")
        card = self.read_state()["tasks"][0]
        self.assertEqual(card["status"], "running")
        self.assertEqual(card["stalledAt"], first["stalled"]["detected"][0]["stalledAt"])

    def test_a_stalled_notice_blocks_a_later_block_notice_and_reminder(self):
        # The same epoch must yield one message no matter which command saw it
        # first: sweep --apply tells the lead, patrol must then stay quiet.
        self.seed(minutes_ago=12)
        items, _skipped = self.detect()
        result = fleetd.apply_stalled_marks(
            items, notify=True, commander="session-commander", now=NOW)
        self.assertEqual([entry["taskId"] for entry in result["notified"]], ["T30"])
        self.assertEqual(len([entry for entry in self.relay_queue()
                              if entry.get("source") == "fleet-stalled"]), 1)

        payload = fleetd.patrol_once(notify=True, now=NOW)
        self.assertEqual(len(self.relay_queue()), 1,
                         "one incident, one lead message even across commands")
        self.assertEqual(payload["blockNotified"][0]["state"], "duplicate")
        self.assertEqual(payload["reminded"], [])


class StalledViewTests(LifecycleBase):
    """T369: `ls` / `digest` / `next` render the card mark as ⚠stalled(<age>)."""

    def setUp(self):
        super().setUp()
        self._saved_workspace = fleetd.FLEET_WORKSPACE
        self.addCleanup(self._restore_workspace)
        fleetd.FLEET_WORKSPACE = os.path.join(self._tmp.name, "workspace")
        os.makedirs(os.path.join(fleetd.FLEET_WORKSPACE, "state", "fleet_watch"))
        fleetd._SESSION_TAIL_CACHE.clear()
        self.addCleanup(fleetd._SESSION_TAIL_CACHE.clear)

    def _restore_workspace(self):
        fleetd.FLEET_WORKSPACE = self._saved_workspace
        fleetd._SESSION_TAIL_CACHE.clear()

    def seed_marked_card(self):
        self.write_state([card(
            "T30", status="running", stalledAt=iso_minutes_ago(12),
            stalledReason="worker 会话自 %s 起无新事件（最后事件=assistant/message，停摆阈值 10 分钟）"
                          % iso_minutes_ago(12))])
        self.write_targets({"lead": "session-commander", "w1": "session-w1"})
        return self.read_state()

    def test_ls_row_and_text_show_the_stalled_label(self):
        state = self.seed_marked_card()
        row = fleetd.build_ls_row(state["tasks"][0], now=NOW)
        self.assertTrue(row["stalled"])
        self.assertEqual(row["stalledAt"], iso_minutes_ago(12))
        self.assertEqual(row["stalledLabel"], "⚠stalled(12m)")
        self.assertIn("⚠stalled(12m)", fleetd._ls_status_text(row))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fleetd.print_ls([{"key": "fleet", "label": "Fleet 自身", "cards": [row]}],
                            flat=True)
        self.assertIn("⚠stalled(12m)", out.getvalue())
        self.assertIn("running ⚠stalled(12m)", out.getvalue())

    def test_digest_lists_the_marked_card(self):
        state = self.seed_marked_card()
        payload = fleetd.collect_digest(state, iso_minutes_ago(30), now=NOW)
        self.assertEqual([item["taskId"] for item in payload["stalled"]], ["T30"])
        self.assertEqual(payload["counts"]["stalled"], 1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fleetd.print_digest(payload)
        self.assertIn("停摆 1", out.getvalue())
        self.assertIn("⚠stalled(12m)", out.getvalue())

    def test_next_puts_a_stalled_worker_first(self):
        self.write_state([card(
            "T30", status="running", stalledAt=iso_minutes_ago(12),
            stalledReason="worker 会话无新事件（停摆阈值 10 分钟）",
            next_action=None)])
        self.write_session("session-w1", [
            {"type": "turn/start", "seq": 1,
             "time": int(NOW.timestamp() * 1000) - 20 * 60000},
            {"type": "assistant/message", "seq": 2,
             "time": int(NOW.timestamp() * 1000) - 12 * 60000},
        ], age_minutes=12)
        view = fleetd.collect_workspace_view(self.read_state(), now=NOW)
        view_card = next(item for item in view["cards"] if item["taskId"] == "T30")
        self.assertTrue(view_card["stalled"])
        self.assertEqual(view_card["stalledLabel"], "⚠stalled(12m)")
        rows = fleetd.collect_next(view, fleetd.NEXT_LIMIT)
        self.assertEqual(rows[0]["taskId"], "T30")
        self.assertEqual(rows[0]["action"], "unstick")
        self.assertIn("⚠stalled(12m)", rows[0]["line"])
        self.assertEqual(len(fleetd.collect_next(view, 0)), 0)


if __name__ == "__main__":
    unittest.main()


class NeedsYouTests(unittest.TestCase):
    def test_blocked_card_needs_you(self):
        # ls --by-workspace must agree with overview's ACTION_ASK_USER for blocked.
        self.assertEqual(lifecycle.card_needs_you({"status": "blocked"}), "需要你 · 解阻")
        self.assertNotEqual(lifecycle.card_needs_you({"status": "blocked"}), lifecycle.NOT_NEEDED)
