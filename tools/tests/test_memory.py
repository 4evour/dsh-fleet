"""工作区总览 / 接班简报 / 现在该做的三件事（T181 收敛版）的测试。

Run:  python -m unittest discover -s tools/tests -p "test_*.py" -v

契约（docs/orchestrator-protocol.md §11）：
  * `overview`：每工作区一行（正在做什么 / 是否需要你 / 下一步）+ 跨工作区待办 ≤5，
    全文 ≤800 字；--json 分组即结构；--write 覆盖 state\\overview.md；
  * `brief`：≤1200 字，含当前在忙 / 各工作区 / 待决策 / 硬规矩；
  * `next`：只列 3 条「问用户 / 派卡」，不排队、不做依赖图；
  * 卡片只加 workspace 与 waiting_on（report 可写、可清空、经 authority 镜像）。
"""
import argparse
import json
import os
import pathlib
import sys
import tempfile
import unittest

import zstandard as zstd

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


def iso_ms(minutes_ago):
    import datetime
    stamp = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=minutes_ago)
    return stamp.astimezone(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_ms(minutes_ago=0):
    import datetime
    stamp = datetime.datetime.now().astimezone() - datetime.timedelta(minutes=minutes_ago)
    return int(stamp.timestamp() * 1000)


class WorkspaceViewTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._saved = {name: getattr(fleetd, name)
                       for name in ("HOME", "SESSIONS", "TARGETS_FILE", "FLEET_WORKSPACE")}
        fleetd.HOME = str(self.root / "fleetcord")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.FLEET_WORKSPACE = str(self.root / "workspace")
        fleetd._SESSION_TAIL_CACHE.clear()
        self.addCleanup(self._restore)
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(os.path.join(fleetd.FLEET_WORKSPACE, "state", "fleet_watch"), exist_ok=True)
        # 工作区登记表（T179 维护，overview 只借名字）
        registry = {"workspaces": [
            {"name": "web 前端", "path": "D:\\work\\repo-a",
             "mrs": [{"project": "acme/web", "iid": "12"}]},
            {"name": "api 后端", "path": "D:\\work\\repo-b",
             "mrs": [{"project": "acme/api", "iid": "34"}]},
        ]}
        (pathlib.Path(fleetd.FLEET_WORKSPACE) / "state" / "fleet_watch" / "targets.json").write_text(
            json.dumps(registry, ensure_ascii=False), encoding="utf-8")

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)
        fleetd._SESSION_TAIL_CACHE.clear()

    # -- fixtures ---------------------------------------------------------
    def seed_targets(self, mapping):
        with open(fleetd.TARGETS_FILE, "w", encoding="utf-8") as handle:
            json.dump(mapping, handle)

    def write_session(self, session_id, events, workspace_dir="--D-work-repo-a--"):
        directory = pathlib.Path(fleetd.SESSIONS) / workspace_dir / session_id
        directory.mkdir(parents=True, exist_ok=True)
        payload = b"".join(json.dumps(event).encode("utf-8") + b"\n" for event in events)
        (directory / "session.v4.jsonl.zstd").write_bytes(zstd.ZstdCompressor().compress(payload))

    def write_mr_facts(self, mrs):
        path = pathlib.Path(fleetd.FLEET_WORKSPACE) / "state" / "fleet_watch" / "state.json"
        path.write_text(json.dumps({"version": 1, "mrs": mrs}), encoding="utf-8")

    def seed_state(self, tasks, commander="session-commander"):
        state = {"version": 2, "commanderSessionId": commander, "briefings": {},
                 "tasks": list(tasks), "hiddenSessions": [], "updatedAt": iso_ms(1)}
        with open(os.path.join(fleetd.HOME, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        return state

    def read_state(self):
        with open(os.path.join(fleetd.HOME, "state.json"), "r", encoding="utf-8") as handle:
            return json.load(handle)

    def build_cards(self):
        """覆盖 overview 的四种「是否需要你」：问你 / 派 / 等环境 / 在跑。"""
        worker = "session-" + "a" * 32
        backend_worker = "session-" + "b" * 32
        self.seed_targets({"t1": worker, "t2": backend_worker})
        self.write_session(worker, [{"type": "turn/start", "time": now_ms(60)},
                                    {"type": "turn/end", "time": now_ms(30)}])
        self.write_session(backend_worker, [{"type": "turn/start", "time": now_ms(5)}],
                           workspace_dir="--D-work-repo-b--")
        self.write_mr_facts({"frontend": {
            "title": "feat(search): icon search support (#123)",
            "pipeline": "success",
            "latest_review": {"verdict": "打回", "blocking": 1, "suggestions": 2,
                              "created_at": iso_ms(90),
                              "url": "https://gitlab.example.com/acme/web/-/merge_requests/12#note_1"},
        }})
        return [
            # 前端：等你回话（needs_decision + waiting_on=user）
            {"id": "T02", "title": "!12 B1 验收口径", "status": "needs_decision", "round": 1,
             "workerSessionId": "", "workspace": "D:\\work\\repo-a", "waiting_on": "user",
             "updatedAt": iso_ms(100), "acceptance": {"passed": 0, "failed": 0},
             "note": "推荐 C（两者都做）：先脚本取证再人工复核。备选 A 人工清单 / B 纯自动化。"},
            # 前端：等你派（MR 打回 + worker turn/end）
            {"id": "T03", "title": "#123 推送分支并开 MR", "status": "verifying", "round": 2,
             "workerSessionId": worker, "workspace": "D:\\work\\repo-a",
             "updatedAt": iso_ms(80), "acceptance": {"passed": 1, "failed": 1},
             "note": "评审 12 打回，B1 未决"},
            # 后端：等 dev（paused + waiting_on=dev）
            {"id": "T04", "title": "!34 dev 环境验收", "status": "paused", "round": 1,
             "workerSessionId": "", "workspace": "D:\\work\\repo-b", "waiting_on": "dev",
             "updatedAt": iso_ms(120), "acceptance": {"passed": 0, "failed": 0}},
            # 后端：在跑
            {"id": "T05", "title": "!34 beta 环境验收", "status": "running", "round": 1,
             "workerSessionId": backend_worker, "workspace": "D:\\work\\repo-b",
             "updatedAt": iso_ms(4), "acceptance": {"passed": 0, "failed": 0}},
            # 已通过：不出现
            {"id": "T06", "title": "已通过的卡", "status": "passed", "round": 1,
             "workerSessionId": "", "workspace": "D:\\work\\repo-a",
             "updatedAt": iso_ms(300), "acceptance": {"passed": 3, "failed": 0}},
            # 僵尸：已归档但未终态
            {"id": "T07", "title": "僵尸卡", "status": "running", "round": 1,
             "workerSessionId": "", "archivedAt": iso_ms(500), "updatedAt": iso_ms(500),
             "acceptance": {"passed": 0, "failed": 0}},
        ]

    def view(self):
        state = fleetd._decode_state(fleetd._read_state_bytes())
        return fleetd.collect_workspace_view(state)


class OverviewTests(WorkspaceViewTestBase):
    def test_one_row_per_workspace_and_actions(self):
        self.seed_state(self.build_cards())
        view = self.view()
        names = [row["name"] for row in view["workspaces"]]
        self.assertIn("web 前端", names)
        self.assertIn("api 后端", names)
        by_name = {row["name"]: row for row in view["workspaces"]}
        front = by_name["web 前端"]
        self.assertTrue(front["needsYou"], "前端有「等你回话」的卡，必须标 是")
        self.assertIn("T02", front["cards"])
        self.assertIn("T03", front["cards"])
        back = by_name["api 后端"]
        self.assertFalse(back["needsYou"], "后端只有等环境/在跑，不该要人")
        self.assertIn("dev", back["needsYouWhy"] + back["next"])
        # 已通过的不进任何工作区，僵尸单独计数
        all_cards = [cid for row in view["workspaces"] for cid in row["cards"]]
        self.assertNotIn("T06", all_cards)
        self.assertEqual(view["counts"]["zombies"], 1)

    def test_todos_ask_user_first_then_dispatch(self):
        self.seed_state(self.build_cards())
        view = self.view()
        kinds = [todo["kind"] for todo in view["todos"]]
        self.assertEqual(kinds[:2], ["ask_user", "dispatch"])
        self.assertLessEqual(len(view["todos"]), fleetd.OVERVIEW_TODO_LIMIT)
        self.assertEqual(view["todos"][0]["taskId"], "T02")

    def test_text_budget_and_table_shape(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_overview(self.view())
        self.assertLessEqual(len(text), fleetd.OVERVIEW_TEXT_BUDGET)
        self.assertIn("| 工作区 | 正在做什么 | 是否需要你 | 下一步 |", text)
        self.assertIn("跨工作区待办", text)
        self.assertIn("web 前端", text)
        self.assertIn("等你回话", text)

    def test_json_payload(self):
        self.seed_state(self.build_cards())
        payload = fleetd.overview_payload(self.view())
        for key in ("workspaces", "todos", "counts", "cards", "generatedAt"):
            self.assertIn(key, payload)
        self.assertTrue(any(row["needsYou"] for row in payload["workspaces"]))
        card = next(item for item in payload["cards"] if item["taskId"] == "T02")
        self.assertEqual(card["action"], "ask_user")
        self.assertEqual(card["workspace"], "D:\\work\\repo-a")

    def test_write_overwrites_overview_md(self):
        self.seed_state(self.build_cards())
        args = argparse.Namespace(json=False, write=True)
        self.assertEqual(fleetd.command_overview(args), 0)
        path = pathlib.Path(fleetd.overview_path())
        self.assertTrue(path.exists())
        content = path.read_text(encoding="utf-8")
        self.assertIn("# 工作区总览", content)
        self.assertIn("跨工作区待办", content)
        self.assertEqual(fleetd.command_overview(args), 0)
        self.assertEqual(path.read_text(encoding="utf-8").count("# 工作区总览"), 1)

    def test_missing_state_does_not_crash(self):
        view = self.view()
        self.assertEqual(view["counts"]["cards"], 0)
        self.assertIn("0 个工作区", fleetd.render_overview(view))


class NextTests(WorkspaceViewTestBase):
    def test_next_lists_three_max_and_ask_user_first(self):
        self.seed_state(self.build_cards())
        view = self.view()
        rows = fleetd.collect_next(view, fleetd.NEXT_LIMIT)
        self.assertLessEqual(len(rows), fleetd.NEXT_LIMIT)
        self.assertEqual(rows[0]["action"], "ask_user")
        self.assertEqual(rows[0]["taskId"], "T02")
        self.assertTrue(any(row["action"] == "dispatch" for row in rows))

    def test_limit(self):
        self.seed_state(self.build_cards())
        view = self.view()
        self.assertEqual(len(fleetd.collect_next(view, 0)), 0)
        self.assertLessEqual(len(fleetd.collect_next(view, 1)), 1)


class BriefTests(WorkspaceViewTestBase):
    def test_brief_budget_and_sections(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_brief(self.view())
        self.assertLessEqual(len(text), fleetd.BRIEF_TEXT_BUDGET)
        for marker in ("当前在忙", "各工作区", "待决策", "硬规矩", "现在做"):
            self.assertIn(marker, text)
        self.assertIn("推送前", text)                # 推送前先测试/评审
        self.assertIn("部署/发布", text)             # 部署只由总监工决定
        self.assertIn("派发任务书", text)            # 任务书要素

    def test_brief_shows_recommendation_from_note(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_brief(self.view())
        self.assertIn("推荐 C", text)


class FieldTests(WorkspaceViewTestBase):
    def test_workspace_and_waiting_on_roundtrip(self):
        self.seed_state([{"id": "T9", "title": "前置", "status": "passed", "round": 1,
                          "workerSessionId": "", "acceptance": {"passed": 1, "failed": 0}}])
        result = fleetd.apply_report(
            task_id="T10", status="needs_decision", title="待拍板",
            workspace=fleetd.normalize_workspace("D:\\work\\repo-a"),
            waiting_on=fleetd.normalize_waiting_on("用户"),
            reporter="session-commander")
        task = result["task"]
        self.assertEqual(task["workspace"], "D:\\work\\repo-a")
        self.assertEqual(task["waiting_on"], "user")
        stored = next(card for card in self.read_state()["tasks"] if card["id"] == "T10")
        self.assertEqual(stored["waiting_on"], "user")
        # authority 镜像：宿主重建卡片后还能还原
        authority = fleetd.load_report_authority()
        self.assertEqual(authority["T10"]["workspace"], "D:\\work\\repo-a")
        self.assertEqual(authority["T10"]["waiting_on"], "user")
        # 清空写法
        cleared = fleetd.apply_report(task_id="T10", status="needs_decision",
                                      waiting_on="", reporter="session-commander")
        self.assertNotIn("waiting_on", cleared["task"])

    def test_waiting_on_validation(self):
        self.assertEqual(fleetd.normalize_waiting_on("无"), "")
        self.assertEqual(fleetd.normalize_waiting_on("none"), "")
        self.assertEqual(fleetd.normalize_waiting_on("prod"), "prod")
        with self.assertRaises(fleetd.ReportError):
            fleetd.normalize_waiting_on("someday")
        with self.assertRaises(fleetd.ReportError):
            fleetd.normalize_workspace("x" * 200)

    def test_workspace_decoded_from_session_dir(self):
        self.seed_state(self.build_cards())
        view = self.view()
        card = next(item for item in view["cards"] if item["taskId"] == "T03")
        self.assertEqual(card["workspacePath"], "D:\\work\\repo-a")
        # 没有 workspace 也没有会话的卡退回「未标注工作区」，不能崩
        self.assertEqual(fleetd.decode_workspace_dir("--demo-drill--"), "demo-drill")


if __name__ == "__main__":
    unittest.main()
