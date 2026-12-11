"""Tests for the read-only GitLab tracker adapter.

Covers the two head-safety contracts:
  * `latest_review` only trusts a review note whose SHA is the current MR head;
  * `head_relation` reports `unknown` when the remote head was never fetched,
    instead of misreading git's exit 128 as "diverged".
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from fleet_adapters import gitlab  # noqa: E402
import fleet_events  # noqa: E402


def review_body(verdict="打回", sha=None, blocking=1):
    lines = [
        "## Code Review " + verdict,
        "",
        "| 项 | 数量 |",
        "| --- | --- |",
        "| 阻塞 | %d |" % blocking,
        "| 建议 | 2 |",
    ]
    if sha:
        lines.append("Git 提交：`%s`" % sha)
    return "\n".join(lines)


class LatestReviewTests(unittest.TestCase):
    def _latest(self, head, notes):
        mr = {"sha": head}
        with mock.patch.object(gitlab, "fetch_mr", return_value=mr), \
                mock.patch.object(gitlab, "fetch_notes", return_value=notes):
            return gitlab.latest_review("acme/api", "12", "token", "https://gitlab.example.com")

    def test_review_for_the_current_head_is_used(self):
        head = "a" * 40
        verdict, returned = self._latest(head, [{
            "id": 1, "body": review_body(sha=head[:8]), "created_at": "2026-01-01T10:00:00Z",
        }])
        self.assertEqual(returned, head)
        self.assertEqual(verdict["value"], "打回")
        self.assertEqual(verdict["blocking"], 1)
        self.assertEqual(verdict["head_sha"], head)
        self.assertFalse(verdict["stale"])
        self.assertEqual(verdict["current_head"], head)

    def test_old_head_review_is_not_reported_for_a_new_head(self):
        old_head, new_head = "a" * 40, "b" * 40
        verdict, returned = self._latest(new_head, [{
            "id": 2, "body": review_body(sha=old_head), "created_at": "2026-01-01T10:00:00Z",
        }])
        self.assertEqual(returned, new_head)
        self.assertEqual(verdict["value"], "unknown", "an old-head review must not approve/reject a new head")
        self.assertTrue(verdict["stale"])
        self.assertEqual(verdict["head_sha"], old_head)
        self.assertEqual(verdict["current_head"], new_head)
        self.assertIn("another commit", verdict["reason"])

    def test_review_without_a_sha_is_unknown_and_stale(self):
        head = "c" * 40
        verdict, _returned = self._latest(head, [{
            "id": 3, "body": review_body(sha=None), "created_at": "2026-01-01T10:00:00Z",
        }])
        self.assertEqual(verdict["value"], "unknown")
        self.assertTrue(verdict["stale"])
        self.assertEqual(verdict["head_sha"], "")
        self.assertIn("no SHA", verdict["reason"])

    def test_no_review_note_is_unknown_but_not_stale(self):
        verdict, _returned = self._latest("d" * 40, [])
        self.assertEqual(verdict["value"], "unknown")
        self.assertFalse(verdict["stale"])

    def test_latest_old_head_review_does_not_fall_back_to_an_earlier_note(self):
        """P1-2 回归：最新评论审的是旧 head 时，不能退回更早的当前-head 评论当结论。"""
        current, older = "a" * 40, "b" * 40
        verdict, returned = self._latest(current, [
            {"id": 5, "body": review_body(verdict="通过", sha=current, blocking=0),
             "created_at": "2026-01-01T09:00:00Z"},
            {"id": 6, "body": review_body(verdict="打回", sha=older, blocking=2),
             "created_at": "2026-01-01T10:00:00Z"},
        ])
        self.assertEqual(returned, current)
        self.assertEqual(verdict["value"], "unknown", "旧 head 的打回不得当成当前结论")
        self.assertTrue(verdict["stale"])
        self.assertEqual(verdict["head_sha"], older)
        self.assertEqual(verdict["current_head"], current)


class ReviewEventTests(unittest.TestCase):
    def test_review_event_carries_the_reviewed_head(self):
        obj = "mr:acme/api!12"
        head = "e" * 40
        state = {"objects": {obj: {
            "verdict": "通过", "blocking": 0, "note_id": 1, "pipeline": "success",
            "head": head, "head_rel": "same", "local_head": head,
        }}}
        facts = {
            "object": obj, "kind": "mr",
            "verdict": {"value": "打回", "blocking": 1, "note_id": 2,
                        "head_sha": head, "stale": False},
            "pipeline": {"status": "success"},
            "remote_head": head, "head_rel": "same", "local_head": head,
        }
        events = fleet_events.diff_facts(state, facts)
        self.assertEqual([event["kind"] for event in events], ["review"])
        self.assertIn("评审 head " + head[:8], events[0]["evidence"])
        self.assertEqual(state["objects"][obj]["verdict_head"], head)

    def test_review_event_flags_a_verdict_for_an_old_head(self):
        obj = "mr:acme/api!12"
        current, old = "e" * 40, "f" * 40
        state = {"objects": {obj: {
            "verdict": "unknown", "blocking": 0, "note_id": None,
            "pipeline": "success", "head": current, "head_rel": "same",
            "local_head": current,
        }}}
        facts = {
            "object": obj, "kind": "mr",
            "verdict": {"value": "打回", "blocking": 1, "note_id": 2,
                        "head_sha": old, "stale": False},
            "pipeline": {"status": "success"},
            "remote_head": current, "head_rel": "same", "local_head": current,
        }
        events = fleet_events.diff_facts(state, facts)
        self.assertEqual([event["kind"] for event in events], ["review"])
        self.assertIn("评审覆盖旧 head " + old[:8], events[0]["evidence"])


class HeadRelationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = self._tmp.name
        self._git("init", "-b", "main")
        self._git("config", "user.name", "t204")
        self._git("config", "user.email", "t204@example.com")
        Path(self.repo, "a.txt").write_text("a", encoding="utf-8")
        self._git("add", "a.txt")
        self._git("commit", "-m", "one")
        self.head = self.rev("HEAD")

    def _git(self, *args, check=True):
        return subprocess.run(["git", "-C", self.repo, *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", check=check)

    def rev(self, spec):
        return self._git("rev-parse", spec).stdout.strip()

    def test_same_head(self):
        self.assertEqual(gitlab.head_relation(self.repo, self.head)["head_rel"], "same")

    def test_unfetched_head_is_unknown_not_diverged(self):
        missing = "f" * 40
        result = gitlab.head_relation(self.repo, missing)
        self.assertEqual(result["head_rel"], "unknown")
        self.assertIn("not fetched", result["error"])

    def test_existing_non_ancestor_head_is_diverged(self):
        self._git("checkout", "--orphan", "side")
        self._git("commit", "--allow-empty", "-m", "side")
        side = self.rev("HEAD")
        self._git("checkout", "main")
        result = gitlab.head_relation(self.repo, side)
        self.assertEqual(result["head_rel"], "diverged", result)


if __name__ == "__main__":
    unittest.main()
