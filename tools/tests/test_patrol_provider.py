"""P1-5 回归：provider 连续同类 400 -> 「建议停止并重派」+ 可执行命令。

判据：
  * 只看**连续**轮次（中间成功过一轮就清零）；
  * 只对 400 参数类（reasoning_content / context_length / invalid_request）升级；
    429/5xx 是暂时性的，不催换人；
  * 升级行必须带「建议停止并重派」和一条 `fleetd send` 建议命令，但 patrol 不执行它。
"""

import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

try:
    import zstandard
except ImportError:  # pragma: no cover
    zstandard = None


def load_hyphen_tool(filename, module_name):
    spec = importlib.util.spec_from_file_location(module_name, str(TOOLS / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


patrol = load_hyphen_tool("session-patrol.py", "session_patrol_p15")

REASONING_400 = ('400: {"message":"The reasoning_content in the thinking mode '
                 'must be passed back to the API"}')
CONTEXT_400 = '400: maximum context length exceeded'
RATE_429 = '429: too many requests'


class ClassifyTests(unittest.TestCase):
    def test_reasoning_content_is_its_own_class(self):
        self.assertEqual(patrol.classify_provider_error(REASONING_400),
                         "400/reasoning_content")

    def test_other_400_classes_do_not_mix(self):
        self.assertEqual(patrol.classify_provider_error(CONTEXT_400),
                         "400/context_length")
        self.assertEqual(patrol.classify_provider_error("400: invalid request body"),
                         "400/invalid_request")

    def test_transient_errors_are_not_stop_and_redispatch(self):
        self.assertEqual(patrol.classify_provider_error(RATE_429), "429/rate_limit")
        self.assertEqual(patrol.classify_provider_error("503 bad gateway"), "5xx/server")


class RepeatTests(unittest.TestCase):
    def test_two_consecutive_same_400_is_flagged(self):
        hit = patrol.repeated_provider_error([REASONING_400, REASONING_400], 2)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["class"], "400/reasoning_content")
        self.assertEqual(hit["consecutive"], 2)
        self.assertEqual(hit["suggestion"], "停止并重派")

    def test_a_successful_turn_breaks_the_run(self):
        self.assertIsNone(patrol.repeated_provider_error(
            [REASONING_400, None, REASONING_400], 2))

    def test_different_400_classes_do_not_count_together(self):
        self.assertIsNone(patrol.repeated_provider_error(
            [REASONING_400, CONTEXT_400], 2))

    def test_429_repeats_do_not_trigger_stop_and_redispatch(self):
        self.assertIsNone(patrol.repeated_provider_error([RATE_429, RATE_429], 2))

    def test_threshold_is_configurable(self):
        self.assertIsNone(patrol.repeated_provider_error(
            [REASONING_400, REASONING_400], 3))
        self.assertIsNotNone(patrol.repeated_provider_error(
            [REASONING_400] * 3, 3))


class EscalationLineTests(unittest.TestCase):
    def test_provider_line_is_paste_ready_and_has_a_command(self):
        row = {
            "alias": "be-1275", "title": "后端 !1275 缓存清理", "state": "ERRORED",
            "silent_min": 2.0,
            "provider": {"class": "400/reasoning_content", "consecutive": 2,
                         "message": REASONING_400},
        }
        line = patrol.escalation_line(row)
        self.assertIn("【需处理】", line)
        self.assertIn("后端 !1275 缓存清理", line)
        self.assertIn("建议停止并重派", line)
        self.assertIn("fleetd.py send be-1275", line)
        self.assertIn("--queue", line)
        self.assertNotIn("静默 2 分", line)

    def test_plain_errored_row_keeps_the_old_action(self):
        row = {"alias": "cert-1247b", "title": "证书 !1247 重试",
               "state": "ERRORED", "silent_min": 30.0, "provider": None}
        line = patrol.escalation_line(row)
        self.assertIn("重发上一条指令", line)
        self.assertNotIn("建议停止并重派", line)


@unittest.skipIf(zstandard is None, "zstandard not installed")
class InspectAndMainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.sessions = self.root / "sessions"
        self.targets = self.root / "targets.json"
        self.state = self.root / "state.json"
        self.state.write_text(json.dumps({"tasks": []}), encoding="utf-8")
        saved = {name: getattr(patrol, name) for name in
                 ("SESSIONS", "TARGETS_CANDIDATES", "STATE_CANDIDATES")}
        self.addCleanup(lambda: [setattr(patrol, name, value)
                                 for name, value in saved.items()])
        patrol.SESSIONS = str(self.sessions)
        patrol.TARGETS_CANDIDATES = [str(self.targets)]
        patrol.STATE_CANDIDATES = [str(self.state)]

    def _write_session(self, session_id, turn_errors):
        directory = self.sessions / "ws" / session_id
        directory.mkdir(parents=True)
        now = int(time.time() * 1000)
        lines = [
            {"type": "session", "time": now - 5000,
             "data": {"id": session_id, "cwd": "D:\\backend\\.wt-m1"}},
            {"type": "session/title", "time": now - 4000,
             "data": {"title": "后端 !1275 缓存清理"}},
        ]
        for index, message in enumerate(turn_errors, start=1):
            reason = {"kind": "error", "reason": {"kind": "provider"},
                      "error": {"message": message}}
            lines.append({"type": "turn/end", "time": now - 3000 + index,
                          "data": {"reason": reason}})
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in lines)
        (directory / "session.v4.jsonl.zstd").write_bytes(
            zstandard.ZstdCompressor().compress(payload.encode("utf-8")))
        return directory / "session.v4.jsonl.zstd"

    def test_inspect_keeps_per_turn_error_classes_and_cwd(self):
        path = self._write_session("session-aaaaaaaa-1111-2222-3333-444444444444",
                                   [REASONING_400, REASONING_400])
        info = patrol.inspect(str(path))
        self.assertEqual(info["cwd"], "D:\\backend\\.wt-m1")
        self.assertEqual(len(info["turn_errors"]), 2)
        self.assertEqual(info["last_turn_end"], "error")
        hit = patrol.repeated_provider_error(info["turn_errors"], 2)
        self.assertEqual(hit["class"], "400/reasoning_content")

    def test_main_escalates_immediately_even_when_the_error_is_fresh(self):
        session_id = "session-bbbbbbbb-1111-2222-3333-444444444444"
        self._write_session(session_id, [REASONING_400, REASONING_400])
        self.targets.write_text(json.dumps({"be-1275": session_id}), encoding="utf-8")
        out = io.StringIO()
        argv = ["session-patrol.py", "--only", "be-1275", "--escalate"]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(out):
            code = patrol.main()
        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(code, 10, "ERRORED 仍按原约定退 10")
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("建议停止并重派", lines[0])
        self.assertIn("fleetd.py send be-1275", lines[0])


if __name__ == "__main__":
    unittest.main()
