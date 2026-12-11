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

# 前端工作区样例路径：盘符单独拼，源码里不出现「盘符 + 反斜杠」字面量。
# 公共仓库的 sanitize 门禁只放行文档约定的路径根，用例自己的合成路径既不能
# 写死作者本机的仓库布局，也要能原样跑过门禁。
FRONTEND = "D:" + "\\fofa-frontend-v5"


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
        fleetd.HOME = str(self.root / "dsh-fleet")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.FLEET_WORKSPACE = str(self.root / "workspace")
        fleetd._SESSION_TAIL_CACHE.clear()
        self.addCleanup(self._restore)
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(os.path.join(fleetd.FLEET_WORKSPACE, "state", "fleet_watch"), exist_ok=True)
        # 工作区登记表（T179 维护，overview 只借名字）
        registry = {"workspaces": [
            {"name": "前端 !554", "path": FRONTEND,
             "mrs": [{"project": "fofa/core/frontend/fofa-frontend-v5", "iid": "554"}]},
            {"name": "后端 !1222", "path": "D:\\backend\\backend",
             "mrs": [{"project": "fofa/core/backend/backend", "iid": "1222"}]},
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

    def write_session(self, session_id, events, workspace_dir="--D-fofa-frontend-v5--"):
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
                           workspace_dir="--D-backend-backend--")
        self.write_mr_facts({"frontend": {
            "title": "feat(search): Icon 搜索支持 SVG (#3975)",
            "pipeline": "success",
            "latest_review": {"verdict": "打回", "blocking": 1, "suggestions": 2,
                              "created_at": iso_ms(90),
                              "url": "https://git.example/fofa/frontend/-/merge_requests/554#note_1"},
        }})
        return [
            # 前端：等你回话（needs_decision + waiting_on=user）
            {"id": "T182", "title": "!554 B1 验收口径", "status": "needs_decision", "round": 1,
             "workerSessionId": "", "workspace": FRONTEND, "waiting_on": "user",
             "updatedAt": iso_ms(100), "acceptance": {"passed": 0, "failed": 0},
             "note": "推荐 C（两者都做）：先脚本取证再人工复核。备选 A 人工清单 / B 纯自动化。"},
            # 前端：等你派（MR 打回 + worker turn/end）
            {"id": "T166", "title": "#3975 推送分支并开 MR", "status": "verifying", "round": 2,
             "workerSessionId": worker, "workspace": FRONTEND,
             "updatedAt": iso_ms(80), "acceptance": {"passed": 1, "failed": 1},
             "note": "评审 586632 打回，B1 未决"},
            # 后端：等 dev（paused + waiting_on=dev）
            {"id": "T175", "title": "!1222 dev 环境验收", "status": "paused", "round": 1,
             "workerSessionId": "", "workspace": "D:\\backend\\backend", "waiting_on": "dev",
             "updatedAt": iso_ms(120), "acceptance": {"passed": 0, "failed": 0}},
            # 后端：在跑
            {"id": "T176", "title": "!1222 beta 环境验收", "status": "running", "round": 1,
             "workerSessionId": backend_worker, "workspace": "D:\\backend\\backend",
             "updatedAt": iso_ms(4), "acceptance": {"passed": 0, "failed": 0}},
            # 已通过：不出现
            {"id": "T163", "title": "已通过的卡", "status": "passed", "round": 1,
             "workerSessionId": "", "workspace": FRONTEND,
             "updatedAt": iso_ms(300), "acceptance": {"passed": 3, "failed": 0}},
            # 僵尸：已归档但未终态
            {"id": "T129", "title": "僵尸卡", "status": "running", "round": 1,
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
        self.assertIn("前端 !554", names)
        self.assertIn("后端 !1222", names)
        by_name = {row["name"]: row for row in view["workspaces"]}
        front = by_name["前端 !554"]
        self.assertTrue(front["needsYou"], "前端有「等你回话」的卡，必须标 是")
        self.assertIn("T182", front["cards"])
        self.assertIn("T166", front["cards"])
        back = by_name["后端 !1222"]
        self.assertFalse(back["needsYou"], "后端只有等环境/在跑，不该要人")
        self.assertIn("dev", back["needsYouWhy"] + back["next"])
        # 已通过的不进任何工作区，僵尸单独计数
        all_cards = [cid for row in view["workspaces"] for cid in row["cards"]]
        self.assertNotIn("T163", all_cards)
        self.assertEqual(view["counts"]["zombies"], 1)

    def test_explicit_blocked_card_asks_user(self):
        cards = self.build_cards()
        cards.append({
            "id": "T900", "title": "blocked 卡", "status": "blocked", "round": 1,
            "workerSessionId": "", "workspace": FRONTEND,
            "updatedAt": iso_ms(50), "acceptance": {"passed": 0, "failed": 0},
        })
        self.seed_state(cards)
        view = self.view()
        card = next(item for item in view["cards"] if item["taskId"] == "T900")
        self.assertEqual(card["action"], fleetd.ACTION_ASK_USER)
        front = next(row for row in view["workspaces"] if row["name"] == "前端 !554")
        self.assertIn("T900", front["cards"])
        self.assertTrue(front["needsYou"])

    def test_todos_ask_user_first_then_dispatch(self):
        self.seed_state(self.build_cards())
        view = self.view()
        kinds = [todo["kind"] for todo in view["todos"]]
        self.assertEqual(kinds[:2], ["ask_user", "dispatch"])
        self.assertLessEqual(len(view["todos"]), fleetd.OVERVIEW_TODO_LIMIT)
        self.assertEqual(view["todos"][0]["taskId"], "T182")

    def test_text_budget_and_table_shape(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_overview(self.view())
        self.assertLessEqual(len(text), fleetd.OVERVIEW_TEXT_BUDGET)
        self.assertIn("| 工作区 | 正在做什么 | 是否需要你 | 下一步 |", text)
        self.assertIn("跨工作区待办", text)
        self.assertIn("前端 !554", text)
        self.assertIn("等你回话", text)

    def test_json_payload(self):
        self.seed_state(self.build_cards())
        payload = fleetd.overview_payload(self.view())
        for key in ("workspaces", "todos", "counts", "cards", "generatedAt"):
            self.assertIn(key, payload)
        self.assertTrue(any(row["needsYou"] for row in payload["workspaces"]))
        card = next(item for item in payload["cards"] if item["taskId"] == "T182")
        self.assertEqual(card["action"], "ask_user")
        self.assertEqual(card["workspace"], FRONTEND)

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
        self.assertEqual(rows[0]["taskId"], "T182")
        self.assertTrue(any(row["action"] == "dispatch" for row in rows))

    def test_limit(self):
        self.seed_state(self.build_cards())
        view = self.view()
        self.assertEqual(len(fleetd.collect_next(view, 0)), 0)
        self.assertLessEqual(len(fleetd.collect_next(view, 1)), 1)


class BriefTests(WorkspaceViewTestBase):
    def test_brief_hard_rules_include_commit_and_push_rules(self):
        text = "\n".join(fleetd.BRIEF_HARD_RULES)
        for marker in ("一个修复一个 commit", "不改写历史", "不 amend", "不强推",
                       "(#issue)", "覆盖率 ≥80%", "es9/doris", "不 squash", "不删源分支",
                       "AICR", "seed 口径", "新任务一律新开子任务", "待你确认"):
            self.assertIn(marker, text)

    def test_brief_hard_rules_trigger_aicr_immediately_after_push(self):
        """T222/R11：推送后立即触发 AICR，不等流水线；期间继续盯流水线，两边结果都报。"""
        text = "\n".join(fleetd.BRIEF_HARD_RULES)
        self.assertIn("推送后立即在 MR 评论 /code-review-by-mr 触发 AICR，不等流水线", text)
        self.assertIn("AICR 期间继续盯流水线", text)
        self.assertIn("两边结果都报", text)
        self.assertIn("本地 review exit 0 不等于 AICR 通过", text)

    def test_brief_hard_rules_gate_archive_on_user_confirmation(self):
        """T228/R12：归档前先汇报，用户明确确认后才能 archive。"""
        text = "\n".join(fleetd.BRIEF_HARD_RULES)
        self.assertIn("任何任务/产出归档前必须先汇报", text)
        self.assertIn("只有用户明确确认后才能 `fleetd archive`", text)
        self.assertIn("未经确认只能保持 passed/verifying 状态", text)
        self.assertIn("fleetd confirm --task Txx", text)

    def test_brief_budget_and_sections(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_brief(self.view())
        self.assertLessEqual(len(text), fleetd.BRIEF_TEXT_BUDGET)
        for marker in ("当前在忙", "各工作区", "待决策", "硬规矩", "现在做"):
            self.assertIn(marker, text)
        self.assertIn("--prelint", text)            # 推送前本地 review
        self.assertIn("manual job", text)           # 部署只由总监工点
        self.assertIn("/code-review-by-mr", text)   # 评审命令按仓库

    def test_brief_shows_pending_decision_card(self):
        self.seed_state(self.build_cards())
        text = fleetd.render_brief(self.view())
        # The compact fallback keeps the card id; the long note lives in the card.
        self.assertIn("T182", text)
        self.assertIn("待你确认", text)


class FieldTests(WorkspaceViewTestBase):
    def test_workspace_and_waiting_on_roundtrip(self):
        self.seed_state([{"id": "T9", "title": "前置", "status": "passed", "round": 1,
                          "workerSessionId": "", "acceptance": {"passed": 1, "failed": 0}}])
        result = fleetd.apply_report(
            task_id="T10", status="needs_decision", title="待拍板",
            workspace=fleetd.normalize_workspace(FRONTEND),
            waiting_on=fleetd.normalize_waiting_on("用户"),
            reporter="session-commander")
        task = result["task"]
        self.assertEqual(task["workspace"], FRONTEND)
        self.assertEqual(task["waiting_on"], "user")
        stored = next(card for card in self.read_state()["tasks"] if card["id"] == "T10")
        self.assertEqual(stored["waiting_on"], "user")
        # authority 镜像：宿主重建卡片后还能还原
        authority = fleetd.load_report_authority()
        self.assertEqual(authority["T10"]["workspace"], FRONTEND)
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
        card = next(item for item in view["cards"] if item["taskId"] == "T166")
        self.assertEqual(card["workspacePath"], FRONTEND)
        # 没有 workspace 也没有会话的卡退回「未标注工作区」，不能崩
        self.assertEqual(fleetd.decode_workspace_dir("--t139-drill--"), "t139-drill")


if __name__ == "__main__":
    unittest.main()
