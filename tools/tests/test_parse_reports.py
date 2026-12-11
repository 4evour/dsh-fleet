"""Unit tests for the fleetd report parser + incremental session scanner.

Run:  python -m unittest discover -s tools/tests -p "test_*.py" -v
"""
import datetime
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import zstandard as zstd

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402

SAMPLE_REPORT = "\n".join([
    "**汇报 · T01 修复登录回调 401** · `未通过 · 已自动返工` · 14:35:12",
    "- **结论**：回调仍 401，根因定位到 cookie path 配置。",
    "- **验收**：✅ 复现脚本可稳定触发；❌ 回调成功后仍跳 /login；❌ 缺少回归用例",
    "- **证据**：src/auth/callback.ts +12 −4 · pnpm test 退出码 1 · 第 2 轮",
    "- **下一步**：已把 2 条问题发回 worker（第 3 轮），预计 3 分钟；超时自动换人。",
    "- **会话**：session-worker-1",
])


def block(status_text):
    return "\n".join([
        "**汇报 · T07 收尾** · `%s` · 10:00:00" % status_text,
        "- **验收**：✅ 构建通过",
    ])


def report(task_id="T01", title="任务", status="rework", round_number=2,
           worker=None, passed=0, failed=1):
    return {
        "taskId": task_id,
        "title": title,
        "status": status,
        "round": round_number,
        "workerSessionId": worker,
        "conclusion": "",
        "nextStep": "",
        "acceptance": {"passed": passed, "failed": failed},
    }


def event(text, seq, time_ms, kind="assistant/message"):
    return {
        "type": kind,
        "seq": seq,
        "time": time_ms,
        "data": {"message": {"content": [{"type": "text", "text": text}]}},
    }


class TempHomeMixin(unittest.TestCase):
    def setUp(self):
        self._saved = (fleetd.HOME, fleetd.SESSIONS)
        self.tmp = tempfile.TemporaryDirectory()
        fleetd.HOME = os.path.join(self.tmp.name, "fleetcord")
        fleetd.SESSIONS = os.path.join(self.tmp.name, "sessions")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(fleetd.SESSIONS, exist_ok=True)

    def tearDown(self):
        fleetd.HOME, fleetd.SESSIONS = self._saved
        self.tmp.cleanup()

    def session_path(self, session_id, workspace="--test--"):
        return os.path.join(fleetd.SESSIONS, workspace, session_id, "session.v4.jsonl.zstd")

    def write_session(self, session_id, events, workspace="--test--", raw_frames=None):
        path = self.session_path(session_id, workspace)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        frames = raw_frames if raw_frames is not None else [self.frame(item) for item in events]
        with open(path, "wb") as handle:
            for frame in frames:
                handle.write(frame)
        return path

    def make_session_dir(self, session_id, workspace="--test--"):
        path = self.session_path(session_id, workspace)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "ab").close()

    def append_session(self, path, events=None, raw=b""):
        with open(path, "ab") as handle:
            if events:
                for item in events:
                    handle.write(self.frame(item))
            handle.write(raw)

    @staticmethod
    def frame(item):
        payload = json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n"
        return zstd.ZstdCompressor().compress(payload)

    def read_state(self):
        with open(os.path.join(fleetd.HOME, "state.json"), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def read_offsets(self):
        with open(os.path.join(fleetd.HOME, "parse-offsets.json"), "r", encoding="utf-8") as handle:
            return json.load(handle)


class ParseReportsTests(unittest.TestCase):
    def test_host_sample_report(self):
        reports = fleetd.parse_reports(SAMPLE_REPORT)
        self.assertEqual(len(reports), 1)
        parsed = reports[0]
        self.assertEqual(parsed["taskId"], "T01")
        self.assertEqual(parsed["title"], "修复登录回调 401")
        self.assertEqual(parsed["status"], "rework")
        self.assertEqual(parsed["round"], 2)
        self.assertEqual(parsed["workerSessionId"], "session-worker-1")
        self.assertEqual(parsed["acceptance"], {"passed": 1, "failed": 2})
        self.assertIn("cookie path", parsed["conclusion"])
        self.assertIn("发回 worker", parsed["nextStep"])
        self.assertEqual(fleetd.parse_reports("普通文本，没有汇报块"), [])

    def test_numbered_markers_and_failure_symbols(self):
        text = "\n".join([
            "**汇报 · T05 修复配置** · `未通过` · 10:00:00",
            "1. **结论**：配置未生效。",
            "2. **验收**：✅ 可复现；✗ 配置仍失败；× 缺少回归",
            "3. **证据**：src/config.ts · 第 4 轮",
        ])
        [parsed] = fleetd.parse_reports(text)
        self.assertEqual(parsed["status"], "rework")
        self.assertEqual(parsed["round"], 4)
        self.assertEqual(parsed["acceptance"], {"passed": 1, "failed": 2})

    def test_incomplete_blocks_are_not_tasks(self):
        truncated = "\n".join([
            "**汇报 · T06 半截** · `未通过` · 10:00:00",
            "- **结论**：正在处理。",
        ])
        self.assertEqual(fleetd.parse_reports(truncated), [])
        # A complete block after a truncated one still parses.
        self.assertEqual(len(fleetd.parse_reports(truncated + "\n\n" + SAMPLE_REPORT)), 1)
        # Prose format: conclusion + next step with no 验收 is complete (0/0).
        prose = "\n".join([
            "**汇报 · T08 文档** · `进行中` · 10:00:00",
            "- **结论**：写到一半。",
            "- **下一步**：继续写。",
        ])
        [parsed] = fleetd.parse_reports(prose)
        self.assertEqual(parsed["acceptance"], {"passed": 0, "failed": 0})
        self.assertEqual(parsed["status"], "running")

    def test_status_mapping_and_negations(self):
        cases = {
            "待拍板": "needs_decision",
            "需要你决定": "needs_decision",
            "需要决策": "needs_decision",
            "失败": "failed",
            "无法通过": "failed",
            "未能通过": "failed",
            "未通过": "rework",
            "返工中": "rework",
            "已自动返工": "rework",
            "已通过": "passed",
            "已通过 · 无需返工": "passed",
            "已通过 · 不需要返工": "passed",
            "已通过 · 无需再次返工": "passed",
            "已通过 · 不必返工": "passed",
            "已通过 · 无需按照新的验收规范重新返工": "passed",
            "已通过 · 无需在合并之前再做一次完整返工": "passed",
            "无需决策，已通过": "passed",
            "无需拍板，已完成": "passed",
            "无需返工但需要你决策": "needs_decision",
            "无需返工需要你决策": "needs_decision",
            "无需决策需要返工": "rework",
            "无需决策但需要返工": "rework",
            "进行中": "running",
            "已完成": "passed",
            "已暂停": "paused",
            "暂停": "paused",
        }
        for status_text, expected in cases.items():
            with self.subTest(status=status_text):
                self.assertEqual(fleetd.parse_reports(block(status_text))[0]["status"], expected)

    def test_v02_numeric_verdict_only_passes_with_a_passed_header(self):
        template = "\n".join([
            "**汇报 · T09 收尾** · `%s` · 10:00:00",
            "- **验收**：4 项通过，0 项未过",
            "- **下一步**：无。",
        ])
        for status_text in ("已完成", "已通过"):
            with self.subTest(status=status_text):
                [parsed] = fleetd.parse_reports(template % status_text)
                self.assertEqual(parsed["status"], "passed")
                self.assertEqual(parsed["acceptance"], {"passed": 4, "failed": 0})
        # A running header must not be promoted to passed by an all-pass verdict.
        self.assertEqual(fleetd.parse_reports(template % "进行中")[0]["status"], "running")
        self.assertEqual(fleetd.parse_reports(template % "待拍板")[0]["status"], "needs_decision")

    def test_numeric_counts_win_over_symbols_and_bare_uuid_worker(self):
        text = "\n".join([
            "**汇报 · T12 子 agent 全量重扫** · `进行中` · 14:50:00",
            "- **验收**：1 项通过，2 项未过（会话说要查的 5 项里只完成了启动） ✅ ✅",
            "- **下一步**：等它回执 · 第 3 轮",
            "- **会话**：b56c5f75-d91b-41fc-87ca-8d703b5df15e",
        ])
        [parsed] = fleetd.parse_reports(text)
        self.assertEqual(parsed["acceptance"], {"passed": 1, "failed": 2})
        self.assertEqual(parsed["workerSessionId"], "b56c5f75-d91b-41fc-87ca-8d703b5df15e")
        # 下一步 must not provide the round; only 证据/验收 may.
        self.assertIsNone(parsed["round"])

    def test_multiple_blocks_and_round_from_evidence_only(self):
        text = "\n".join([
            "**汇报 · T02 补测试** · `已通过 · 无需返工` · 10:00:00",
            "- **结论**：完成。",
            "- **验收**：✅ 全绿",
            "",
            "**汇报 · T03 上线** · `需要你拍板` · 10:05:00",
            "- **结论**：等待授权。",
            "- **验收**：✅ 构建通过",
        ])
        reports = fleetd.parse_reports(text)
        self.assertEqual([item["status"] for item in reports], ["passed", "needs_decision"])
        no_round = "\n".join([
            "**汇报 · T08 修文档** · `未通过` · 10:15:00",
            "- **验收**：✅ 一版",
            "- **证据**：docs/a.md +1 −1",
            "- **下一步**：下一轮（第 3 轮）继续。",
        ])
        self.assertIsNone(fleetd.parse_reports(no_round)[0]["round"])


class UpsertTests(TempHomeMixin):
    def test_worker_binding_round_and_workspace(self):
        self.make_session_dir("session-old")
        self.make_session_dir("session-worker-9")
        existing = [{
            "id": "T01", "title": "旧标题", "workspace": "/work/w",
            "workerSessionId": "session-old", "reporterSessionId": "session-commander",
            "status": "running", "round": 3, "updatedAt": "2026-01-01T00:00:00.000Z",
        }]
        # A block for an OLDER round belongs to the previous worker: it is
        # quarantined outright (applying it would let a stale report complete or
        # rebind the round the operator just re-spawned).
        stats = {}
        [task] = fleetd.upsert_reports(
            existing, [report(title="新标题", status="passed", round_number=2, passed=2, failed=0)],
            "session-commander", "2026-02-02T00:00:00.000Z", stats=stats,
        )
        self.assertEqual(task["title"], "旧标题")
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["workspace"], "/work/w")
        self.assertEqual(task["workerSessionId"], "session-old")
        self.assertEqual(task["reporterSessionId"], "session-commander")
        self.assertEqual(task["round"], 3)
        self.assertEqual(stats.get("skipped_stale_round"), 1,
                         "the older-round block is counted as quarantined")

        [bound] = fleetd.upsert_reports(
            [], [report(task_id="T09", status="running", round_number=1,
                        worker="session-worker-9", passed=0, failed=0)],
            "session-commander", "2026-02-02T00:00:00.000Z",
        )
        self.assertEqual(bound["workerSessionId"], "session-worker-9")
        self.assertEqual(bound["reporterSessionId"], "session-commander")

    def test_worker_binding_is_normalized_to_the_session_directory_spelling(self):
        bare = "aaaaaaaa-1111-2222-3333-444444444444"
        self.make_session_dir(bare)
        [task] = fleetd.upsert_reports(
            [], [report(task_id="T10", status="running", worker="session-" + bare)],
            "session-commander", "2026-02-02T00:00:00.000Z",
        )
        self.assertEqual(task["workerSessionId"], bare)

    def test_seq_guard_is_per_reporter(self):
        tasks = fleetd.upsert_reports([], [report(round_number=2)], "session-a",
                                      "2026-01-01T00:00:00.000Z", 10)
        self.assertEqual(tasks[0]["round"], 2)
        tasks = fleetd.upsert_reports(tasks, [report(round_number=1)], "session-a",
                                      "2026-01-01T00:00:01.000Z", 5)
        self.assertEqual(tasks[0]["round"], 2, "a stale event from the same reporter must not roll back")
        # A different reporter's seq is not comparable: its report must still apply.
        tasks = fleetd.upsert_reports(tasks, [report(round_number=3, status="passed")],
                                      "session-b", "2026-01-01T00:00:02.000Z", 4)
        self.assertEqual((tasks[0]["round"], tasks[0]["status"]), (3, "passed"))
        self.assertEqual(tasks[0]["reporterSessionId"], "session-b")
        tasks = fleetd.upsert_reports(tasks, [report(round_number=4)], "session-a",
                                      "2026-01-01T00:00:03.000Z", 11)
        self.assertEqual(tasks[0]["round"], 4)

    def test_round_defaults_to_one_and_never_regresses(self):
        [task] = fleetd.upsert_reports([], [report(round_number=None)], "s", "2026-01-01T00:00:00.000Z")
        self.assertEqual(task["round"], 1)
        [kept] = fleetd.upsert_reports([task], [report(round_number=None)], "s",
                                       "2026-01-01T00:00:01.000Z")
        self.assertEqual(kept["round"], 1)


class ReportSourceGuardTests(TempHomeMixin):
    """N2: the parser must not overwrite cards written by `fleetd report`."""

    PAIR = "\n".join([
        "**汇报 · T01 命令行卡** · `未通过` · 10:00:00",
        "- **验收**：❌ 仍未过",
        "",
        "**汇报 · T02 旧卡** · `通过` · 10:00:01",
        "- **验收**：✅ 完成",
    ])

    def seed_commander(self, tasks=None):
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump({
                "version": 2,
                "commanderSessionId": "session-commander",
                "briefings": {},
                "tasks": list(tasks or []),
                "hiddenSessions": [],
                "updatedAt": "2026-01-01T00:00:00.000Z",
            }, handle)

    def test_parser_skips_fleetd_report_tasks_but_updates_legacy_ones(self):
        self.seed_commander()
        fleetd.apply_report(task_id="T01", status="passed", title="命令行卡", acceptance="2/2")
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(self.PAIR, 10, 1795576415985)])

        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["skipped_report_source"], 1)
        self.assertEqual(result["reports"], 2)

        state = self.read_state()
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["T01"]["status"], "passed")
        self.assertEqual(by_id["T01"]["title"], "命令行卡")
        self.assertEqual(by_id["T01"]["acceptance"], {"passed": 2, "failed": 0})
        self.assertEqual(by_id["T01"]["source"], "fleetd-report")
        # Another card in the same message is parsed as before (legacy path).
        self.assertEqual(by_id["T02"]["status"], "passed")
        self.assertNotIn("source", by_id["T02"])

    def test_parser_reports_zero_skip_for_legacy_tasks(self):
        self.seed_commander()
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["skipped_report_source"], 0)
        self.assertEqual(self.read_state()["tasks"][0]["id"], "T01")

    def test_parser_card_cap_never_evicts_a_report_card(self):
        # 200 legacy cards fill the parser's card cap. `fleetd report` then adds
        # one card; the parser's next pass must not slice the whole table back to
        # 200 and silently drop the report card (which sorts last by id).
        legacy = [
            {"id": "T%03d" % number, "title": "legacy", "workspace": "",
             "workerSessionId": "", "reporterSessionId": "session-commander",
             "status": "running", "round": 1,
             "updatedAt": "2026-01-01T00:00:00.000Z",
             "acceptance": {"passed": 0, "failed": 0}}
            for number in range(1, 201)
        ]
        self.seed_commander(legacy)
        fleetd.apply_report(task_id="T201", status="running", title="命令行卡")
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])

        result = fleetd.scan_once(all_files=True)
        self.assertTrue(result["state_written"])
        state = self.read_state()
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertIn("T201", by_id, "the parser's 200-card cap must not evict a report card")
        self.assertEqual(by_id["T201"]["source"], "fleetd-report")
        self.assertEqual(by_id["T201"]["title"], "命令行卡")
        # The legacy card from the chat report is still parsed as before.
        self.assertEqual(by_id["T01"]["status"], "rework")
        self.assertEqual(len(by_id), 201, "200 parsed cards + 1 report card both stay")

        # The host's state POST rebuilds cards from its whitelist and drops
        # `source`; the sidecar-owned ledger must protect the card just the same
        # on the next parser pass.
        state = self.read_state()
        for task in state["tasks"]:
            if task["id"] == "T201":
                task.pop("source", None)
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        self.append_session(self.session_path("session-reporter"),
                            [event(SAMPLE_REPORT, 11, 1795576416985)])
        again = fleetd.scan_once(all_files=True)
        self.assertTrue(again["state_written"])
        by_id = {task["id"]: task for task in self.read_state()["tasks"]}
        self.assertIn("T201", by_id, "the ledger must also protect a report card from the cap")
        self.assertEqual(len(by_id), 201)

    def test_parser_still_skips_after_host_drops_unknown_task_fields(self):
        # Simulate POST /fleet/api/state: the host rebuilds each task from its
        # whitelist, so source/note/evidence/reportedAt disappear while
        # updatedAt is preserved. report-authority.json must still win.
        self.seed_commander()
        fleetd.apply_report(task_id="T01", status="passed", title="命令行卡", acceptance="2/2")
        state = self.read_state()
        task = state["tasks"][0]
        keep = ("id", "title", "workspace", "workerSessionId", "reporterSessionId",
                "status", "round", "updatedAt", "acceptance")
        state["tasks"] = [{key: task[key] for key in keep if key in task}]
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])

        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["skipped_report_source"], 1)
        kept = self.read_state()["tasks"][0]
        self.assertEqual((kept["status"], kept["title"]), ("passed", "命令行卡"))
        self.assertNotIn("source", kept)
        self.assertEqual(kept["acceptance"], {"passed": 2, "failed": 0})

    def test_stale_client_snapshot_does_not_keep_report_authority(self):
        # The client POSTs a task list cached up to 5 s earlier. If that stale
        # card replaces the report-written one, its updatedAt is older than the
        # ledger's reportedAt; authority must then end so chat reports apply.
        stale = {
            "id": "T01", "title": "旧卡", "workspace": "", "workerSessionId": "",
            "reporterSessionId": "session-commander", "status": "running", "round": 1,
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "acceptance": {"passed": 0, "failed": 0},
        }
        self.seed_commander([stale])
        fleetd.apply_report(task_id="T01", status="passed", title="命令行卡", acceptance="2/2")
        state = self.read_state()
        state["tasks"] = [dict(stale)]
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])

        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["skipped_report_source"], 0)
        kept = self.read_state()["tasks"][0]
        self.assertEqual(kept["status"], "rework")
        self.assertEqual(kept["title"], "修复登录回调 401")

    def test_overwrite_reported_switch_restores_the_legacy_writer(self):
        # Rollback path: `parse-reports --overwrite-reported` ignores both the
        # source field and the sidecar ledger.
        self.seed_commander()
        fleetd.apply_report(task_id="T01", status="passed", title="命令行卡", acceptance="2/2")
        self.make_session_dir("session-reporter")
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        result = fleetd.scan_once(all_files=True, respect_reported=False)
        self.assertEqual(result["skipped_report_source"], 0)
        kept = self.read_state()["tasks"][0]
        self.assertEqual(kept["status"], "rework")
        self.assertEqual(kept["title"], "修复登录回调 401")


class ApplyReportEventsTests(TempHomeMixin):
    def test_authority_ledger_is_loaded_once_per_apply(self):
        events = [
            {"sessionId": "session-a", "seq": 1, "timeMs": 1795576415000,
             "reports": [report(task_id="T01")]},
            {"sessionId": "session-b", "seq": 2, "timeMs": 1795576416000,
             "reports": [report(task_id="T02")]},
        ]
        with mock.patch.object(fleetd, "load_report_authority",
                               wraps=fleetd.load_report_authority) as loader:
            result = fleetd.apply_report_events(events)
        self.assertTrue(result["written"])
        self.assertEqual(loader.call_count, 1)


class ScannerTests(TempHomeMixin):
    def test_incremental_scan_writes_once_then_is_quiet(self):
        self.make_session_dir("session-worker-1")
        path = self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["events"], 1)
        self.assertEqual(result["reports"], 1)
        self.assertTrue(result["state_written"])
        state = self.read_state()
        [task] = state["tasks"]
        self.assertEqual(task["id"], "T01")
        self.assertEqual(task["reporterSessionId"], "session-reporter")
        self.assertEqual(task["workerSessionId"], "session-worker-1")
        self.assertEqual(task["updatedAt"], "2026-11-25T03:13:35.985Z")
        self.assertEqual(task["lastEventSeqBySession"], {"session-reporter": 10})

        # A second scan with no new bytes must not rewrite state.json.
        state_path = os.path.join(fleetd.HOME, "state.json")
        before = os.stat(state_path)
        with open(state_path, "rb") as handle:
            before_bytes = handle.read()
        again = fleetd.scan_once(all_files=True)
        self.assertFalse(again["state_written"])
        self.assertFalse(again["offsets_saved"])
        after = os.stat(state_path)
        with open(state_path, "rb") as handle:
            self.assertEqual(handle.read(), before_bytes)
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

        # A newly appended frame is parsed without re-reading the old one.
        passed_report = "\n".join([
            "**汇报 · T01 修复登录回调 401** · `已通过` · 14:36:00",
            "- **验收**：1 项通过，0 项未过",
        ])
        self.append_session(path, [event(passed_report, 11, 1795576416985)])
        third = fleetd.scan_once(all_files=True)
        self.assertEqual(third["events"], 1)
        self.assertEqual(len(self.read_state()["tasks"]), 1)
        self.assertEqual(self.read_state()["tasks"][0]["status"], "passed")

    def test_offset_not_on_frame_boundary_triggers_full_reread(self):
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        fleetd.scan_once(all_files=True)
        offsets = self.read_offsets()
        [record] = offsets["sessions"].values()
        record["offset"] = 3  # inside the first frame header
        record["size"] = -1  # defeat the size/mtime fast path
        record["mtime_ns"] = 0
        self.save_offsets_raw(offsets)
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["events"], 1, "a bad offset must fall back to a full reread")
        self.assertEqual(len(self.read_state()["tasks"]), 1)

    def test_partial_trailing_frame_waits_until_complete(self):
        frame = self.frame(event(SAMPLE_REPORT, 10, 1795576415985))
        cut = len(frame) // 2
        path = self.write_session("session-reporter", [], raw_frames=[frame[:cut]])
        first = fleetd.scan_once(all_files=True)
        self.assertEqual(first["events"], 0)
        self.assertFalse(os.path.exists(os.path.join(fleetd.HOME, "state.json")))
        self.append_session(path, raw=frame[cut:])
        second = fleetd.scan_once(all_files=True)
        self.assertEqual(second["events"], 1)
        self.assertEqual(len(self.read_state()["tasks"]), 1)

    def test_garbled_lines_and_wrong_event_types_are_ignored(self):
        report_frame = self.frame(event(SAMPLE_REPORT, 10, 1795576415985))
        garbled = zstd.ZstdCompressor().compress(b'{"type":"assistant/message", broken\n')
        user_turn = self.frame(event(SAMPLE_REPORT.replace("T01", "T99"), 11,
                                     1795576415986, kind="user/message"))
        self.write_session("session-reporter", [], raw_frames=[garbled, user_turn, report_frame])
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["events"], 1)
        self.assertEqual([task["id"] for task in self.read_state()["tasks"]], ["T01"])

    def test_truncated_report_block_never_creates_a_task(self):
        half = "\n".join([
            "**汇报 · T06 半截** · `未通过` · 10:00:00",
            "- **结论**：正在处理。",
        ])
        self.write_session("session-reporter", [event(half, 10, 1795576415985)])
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["reports"], 0)
        self.assertFalse(result["state_written"])

    def test_seq_rollback_end_to_end(self):
        first_text = "\n".join([
            "**汇报 · T01 任务** · `未通过` · 10:00:00",
            "- **验收**：1 项通过，1 项未过",
            "- **证据**：第 2 轮",
        ])
        path = self.write_session("session-reporter", [event(first_text, 10, 1795576415985)])
        fleetd.scan_once(all_files=True)
        self.assertEqual(self.read_state()["tasks"][0]["round"], 2)
        stale = first_text.replace("第 2 轮", "第 1 轮")
        self.append_session(path, [event(stale, 5, 1795576425985)])
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["events"], 1, "the stale event is read ...")
        [task] = self.read_state()["tasks"]
        self.assertEqual(task["round"], 2, "... but its seq must not roll the task back")

    def test_line_split_across_frames_is_reassembled(self):
        line = json.dumps(event(SAMPLE_REPORT, 10, 1795576415985),
                          ensure_ascii=False).encode("utf-8") + b"\n"
        cut = len(line) // 2
        first = zstd.ZstdCompressor().compress(line[:cut])
        second = zstd.ZstdCompressor().compress(line[cut:])
        path = self.write_session("session-reporter", [], raw_frames=[first])
        first_scan = fleetd.scan_once(all_files=True)
        self.assertEqual(first_scan["events"], 0, "an incomplete JSON line is kept pending")
        record = list(self.read_offsets()["sessions"].values())[0]
        self.assertNotEqual(record["pending"], "")
        self.append_session(path, raw=second)
        second_scan = fleetd.scan_once(all_files=True)
        self.assertEqual(second_scan["events"], 1)
        self.assertEqual([task["id"] for task in self.read_state()["tasks"]], ["T01"])

    def test_corrupt_offsets_file_falls_back_to_full_reread(self):
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        with open(os.path.join(fleetd.HOME, "parse-offsets.json"), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        result = fleetd.scan_once(all_files=True)
        self.assertEqual(result["events"], 1)
        self.assertEqual(len(self.read_state()["tasks"]), 1)

    def test_state_other_fields_are_preserved(self):
        os.makedirs(fleetd.HOME, exist_ok=True)
        seed = {
            "version": 2,
            "commanderSessionId": "session-commander",
            "briefings": {"session-commander": {"version": "abc", "injectedAt": "2026-01-01T00:00:00.000Z"}},
            "tasks": [],
            "hiddenSessions": ["session-hidden"],
            "updatedAt": "2026-01-01T00:00:00.000Z",
            "operatorNote": "keep me",
        }
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(seed, handle)
        self.write_session("session-reporter", [event(SAMPLE_REPORT, 10, 1795576415985)])
        fleetd.scan_once(all_files=True)
        state = self.read_state()
        self.assertEqual(state["commanderSessionId"], "session-commander")
        self.assertEqual(state["briefings"], seed["briefings"])
        self.assertEqual(state["hiddenSessions"], ["session-hidden"])
        self.assertEqual(state["operatorNote"], "keep me")
        self.assertEqual(len(state["tasks"]), 1)

    def test_since_filter_ignores_old_files_and_old_events(self):
        # Old file mtime: never opened by the default "today" scan.
        old = self.write_session("session-old", [event(SAMPLE_REPORT, 10, 1795576415985)])
        old_time = datetime.datetime(2020, 1, 1, 12, 0, 0).timestamp()
        os.utime(old, (old_time, old_time))
        result = fleetd.scan_once(since_date=datetime.date.today())
        self.assertEqual(result["session_files"], 0)
        self.assertFalse(result["state_written"])
        # File touched today but the event is from 2020: filter by event time,
        # otherwise a long-lived session would resurrect stale reports.
        old_event = int(datetime.datetime(2020, 1, 1, 12, 0, 0).timestamp() * 1000)
        self.write_session("session-touched-today", [event(SAMPLE_REPORT, 10, old_event)])
        result = fleetd.scan_once(since_date=datetime.date.today())
        self.assertEqual(result["events"], 0)
        self.assertFalse(result["state_written"])

    def save_offsets_raw(self, offsets):
        with open(os.path.join(fleetd.HOME, "parse-offsets.json"), "w", encoding="utf-8") as handle:
            json.dump(offsets, handle)

    def test_iso_from_ms_matches_javascript(self):
        self.assertEqual(fleetd.iso_from_ms(1795576415985), "2026-11-25T03:13:35.985Z")
        self.assertEqual(fleetd.iso_from_ms(0), "1970-01-01T00:00:00.000Z")


class LockTests(TempHomeMixin):
    def test_lock_is_exclusive_and_released(self):
        lock_file = fleetd.parse_lock_path()
        with fleetd.file_lock(lock_file, timeout=1):
            self.assertTrue(os.path.exists(lock_file))
        # Re-acquiring after release must work (a leaked OS lock would hang).
        with fleetd.file_lock(lock_file, timeout=1):
            pass


if __name__ == "__main__":
    unittest.main()
