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
        fleetd.HOME = str(self.root / "fleetcord")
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
                           owner="session-00000000-aaaa-bbbb")
        self.assertEqual(code, 1)
        code = self.report(task="T07", status="running", reporter="session-commander",
                           next_action="第一行\n第二行")
        self.assertEqual(code, 1)

    def test_objects_are_stored_as_kind_value_pairs(self):
        self.write_state([card("T07")])
        code = self.report(task="T07", status="running", reporter="session-commander",
                           owner="t07", next_action="等评审", object=["mr=acme/api!12", "head=abc123"])
        self.assertEqual(code, 0)
        task = self.read_state()["tasks"][0]
        self.assertEqual(task["objects"], ["mr=acme/api!12", "head=abc123"])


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

    def test_patrol_dry_run_does_not_write_the_silence_ledger(self):
        self.seed_silent_card()
        fleetd.patrol_once(notify=True)          # one real sighting -> ledger exists
        path = pathlib.Path(lifecycle.silence_ledger_path(fleetd))
        before = path.read_bytes()
        fleetd.patrol_once(notify=False)         # dry-run
        fleetd.patrol_once(notify=False)         # second dry-run must be a no-op too
        self.assertEqual(path.read_bytes(), before,
                         "patrol --dry-run must not increment/persist silence.json")
        self.assertEqual(self.relay_queue(), [])

    def test_patrol_task_filter_limits_the_silence_net(self):
        self.write_state([card("T01", worker="session-w1"),
                          card("T02", worker="session-w2")])
        self.write_session("session-w1", [self.turn_end(minutes_ago=10)], age_minutes=10)
        self.write_session("session-w2", [self.turn_end(minutes_ago=10)], age_minutes=10)
        self.write_targets({"w1": "session-w1", "w2": "session-w2"})
        first = fleetd.patrol_once(notify=True, task_filter={"T01"})
        self.assertEqual([item["taskId"] for item in first["silence"]["silent"]], ["T01"])
        second = fleetd.patrol_once(notify=True, task_filter={"T01"})
        self.assertEqual([item["taskId"] for item in second["silence"]["nudged"]], ["T01"])
        self.assertNotIn("T02", [item["taskId"] for item in second["silence"]["observed"]])
        silence_notices = [entry for entry in self.relay_queue()
                           if entry.get("source") == "fleet-silence"]
        self.assertTrue(silence_notices)
        self.assertTrue(all("T02" not in entry["text"] for entry in silence_notices))


if __name__ == "__main__":
    unittest.main()
