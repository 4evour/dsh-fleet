"""Regression tests for the local review gate's exit-code contract.

P1-3: when the recorded head already equals the current head, `gate.py` used
to return 0 without consulting the recorded verdict. A head whose recorded
review was `request_changes` (exit 2) must stay non-zero until it changes or
the caller forces `--full`.
"""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import gate  # noqa: E402


class RecordedHeadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = os.path.abspath(self._tmp.name)
        self.head = "a" * 40

    def _run(self, recorded_exit):
        key = "%s|%s" % (self.repo, "main")
        data = {key: {"head": self.head, "exit": recorded_exit,
                      "branch": "main", "at": "2026-01-01T00:00:00"}}
        out = io.StringIO()
        with mock.patch.object(gate, "load", return_value=data), \
                mock.patch.object(gate, "branch_of", return_value="main"), \
                mock.patch.object(gate, "head_of", return_value=self.head), \
                mock.patch.object(gate, "save") as save, \
                mock.patch.object(gate.subprocess, "call") as review_call, \
                mock.patch.object(sys, "argv", ["gate.py", "--repo", self.repo]), \
                redirect_stdout(out):
            rc = gate.main()
        self.assertFalse(save.called, "replaying a recorded head must not rewrite state")
        self.assertFalse(review_call.called, "a recorded head must not trigger another review")
        return rc, out.getvalue()

    def test_recorded_request_changes_head_is_not_a_successful_gate(self):
        rc, output = self._run(2)
        self.assertEqual(rc, 2, "a recorded request_changes head must keep exit 2")
        self.assertIn("request_changes", output)

    def test_recorded_approve_head_is_still_exit_zero(self):
        rc, _output = self._run(0)
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
