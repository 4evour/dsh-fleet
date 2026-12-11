"""用户要求台账 + 自动审计（T217）的测试。

Run:  python -m unittest tools.tests.test_requirements -v
  （pytest 亦可：python -m pytest tools/tests/test_requirements.py -q）

契约（docs/orchestrator-protocol.md §11.4 / docs/fleet-operator-playbook.md §4.3）：
  * `fleetd req add|list|confirm|landed|audit` 落 `state\\requirements.json`，
    原子写 + `requirements.lock`，不动 state.json；
  * landed 必须带 evidence；confirm 是唯一能把 confirmedByUser 置真的入口；
  * audit 三类清单：未落地 / 已落地但未经用户确认 / 已落地却没有 evidence；
  * brief 末尾「待你确认」段、overview 末尾要求台账一行，全都读同一份审计；
  * BRIEF_HARD_RULES 含「要求先落台账 / 新任务新开子任务 / 待你确认段 / seed 口径」；
  * watch 只在待确认集合变化时推一次（每轮不刷屏）。
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleetd  # noqa: E402


class RequirementsTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self._saved = {name: getattr(fleetd, name)
                       for name in ("HOME", "SESSIONS", "TARGETS_FILE", "FLEET_WORKSPACE")}
        self._saved_req_env = os.environ.pop("FLEET_REQUIREMENTS_FILE", None)
        fleetd.HOME = str(self.root / "dsh-fleet")
        fleetd.SESSIONS = str(self.root / "sessions")
        fleetd.TARGETS_FILE = str(self.root / "targets.json")
        fleetd.FLEET_WORKSPACE = str(self.root / "workspace")
        os.makedirs(fleetd.HOME, exist_ok=True)
        os.makedirs(os.path.join(fleetd.FLEET_WORKSPACE, "state", "fleet_watch"),
                    exist_ok=True)
        self.addCleanup(self._restore)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(fleetd, name, value)
        os.environ.pop("FLEET_REQUIREMENTS_FILE", None)
        if self._saved_req_env is not None:
            os.environ["FLEET_REQUIREMENTS_FILE"] = self._saved_req_env

    # -- helpers ----------------------------------------------------------
    def ledger(self):
        return fleetd.decode_requirements(fleetd._read_requirements_bytes())

    def relay_lines(self):
        path = fleetd.relay_queue_path()
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [line for line in handle.read().splitlines() if line.strip()]

    def run_cli(self, func, **kwargs):
        """Call a command_* handler, returning (exit code, stdout, stderr)."""
        args = argparse.Namespace(**kwargs)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = func(args)
        return code, out.getvalue(), err.getvalue()


class LedgerCommandTests(RequirementsTestBase):
    def test_add_list_confirm_landed_roundtrip(self):
        first = fleetd.add_requirement(quote="用户：心跳汇报每轮都要有",
                                       requirement="每轮汇报要有心跳行", card="t203")
        self.assertEqual(first["id"], "R01")
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["cardId"], "T203")          # 归一成大写
        self.assertEqual(first["evidence"], [])
        self.assertFalse(first["confirmedByUser"])
        self.assertTrue(first["createdAt"])

        second = fleetd.add_requirement(quote="用户：提交按逻辑分批",
                                        requirement="提交按逻辑分批，不 amend")
        self.assertEqual(second["id"], "R02")

        landed = fleetd.land_requirement("r1", ["docs/orchestrator-protocol.md"])
        self.assertEqual(landed["status"], "landed")
        self.assertEqual([item["path"] for item in landed["evidence"]],
                         ["docs/orchestrator-protocol.md"])
        self.assertTrue(landed["landedAt"])
        self.assertFalse(landed["confirmedByUser"], "landed 不等于用户确认")

        confirmed = fleetd.confirm_requirement("R01")
        self.assertTrue(confirmed["confirmedByUser"])
        self.assertTrue(confirmed["confirmedAt"])

        doc = self.ledger()
        self.assertEqual([item["id"] for item in doc["requirements"]], ["R01", "R02"])
        self.assertEqual(doc["version"], fleetd.REQUIREMENTS_VERSION)
        # 落盘位置就是 state\requirements.json，且没有留下 tmp 文件
        self.assertEqual(pathlib.Path(fleetd.requirements_path()).parent, pathlib.Path(fleetd.HOME))
        leftovers = [name for name in os.listdir(fleetd.HOME) if ".tmp-fleetd-" in name]
        self.assertEqual(leftovers, [])

    def test_landed_requires_evidence(self):
        fleetd.add_requirement(quote="用户：证据先行", requirement="落地必须有证据")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.land_requirement("R01", [])
        stored = self.ledger()["requirements"][0]
        self.assertEqual(stored["status"], "pending", "拒写时台账不能变")
        self.assertEqual(stored["evidence"], [])

    def test_landed_status_shortcuts_require_evidence(self):
        fleetd.add_requirement(quote="用户：证据闸门", requirement="landed 不能绕过证据")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.set_requirement_status("R01", "landed")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.add_requirement(quote="用户：直接落地", requirement="直接 add landed 也不行",
                                   status="landed")
        stored = self.ledger()["requirements"]
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["status"], "pending", "拒写时台账不能变")

    def test_duplicate_requirement_text_refused(self):
        fleetd.add_requirement(quote="用户：只记一次", requirement="同一条要求只记一次")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.add_requirement(quote="用户：重复说一遍", requirement="  同一条要求只记一次 ")
        self.assertEqual(len(self.ledger()["requirements"]), 1)

    def test_status_and_id_normalization(self):
        self.assertEqual(fleetd.normalize_requirement_status("已落地"), "landed")
        self.assertEqual(fleetd.normalize_requirement_status("待办"), "pending")
        self.assertEqual(fleetd.normalize_requirement_status("blocked"), "blocked")
        self.assertEqual(fleetd.normalize_requirement_status(""), "pending")
        self.assertEqual(fleetd.normalize_requirement_id("r7"), "R07")
        self.assertEqual(fleetd.normalize_requirement_id("R007"), "R07")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.normalize_requirement_status("someday")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.normalize_requirement_id("req-1")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.add_requirement(quote="", requirement="x")
        with self.assertRaises(fleetd.RequirementError):
            fleetd.add_requirement(quote="q", requirement="x" * (fleetd.REQ_TEXT_LIMIT + 1))
        with self.assertRaises(fleetd.RequirementError):
            fleetd.add_requirement(quote="q", requirement="y", card="not-a-card")

    def test_ledger_does_not_touch_state_json(self):
        state_file = pathlib.Path(fleetd.HOME) / "state.json"
        state_file.write_text('{"version": 2, "tasks": []}', encoding="utf-8")
        before = state_file.read_bytes()
        fleetd.add_requirement(quote="用户：别动卡片表", requirement="台账独立于 state.json")
        self.assertEqual(state_file.read_bytes(), before)
        self.assertTrue((pathlib.Path(fleetd.HOME) / fleetd.REQUIREMENTS_FILE).exists())

    def test_handwritten_file_is_normalized_not_rejected(self):
        payload = {"version": 1, "requirements": [
            {"id": "R1", "sourceQuote": "手写", "requirement": "手写条目",
             "status": "已落地", "evidence": ["docs/checkpoint.md"], "extra": "保留"},
            {"id": "R1", "requirement": "重复 id 丢弃"},
            "not-a-row",
        ]}
        pathlib.Path(fleetd.requirements_path()).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        doc = self.ledger()
        self.assertEqual(len(doc["requirements"]), 1)
        entry = doc["requirements"][0]
        self.assertEqual(entry["status"], "landed")
        self.assertEqual(entry["evidence"][0]["path"], "docs/checkpoint.md")
        self.assertEqual(entry["extra"], "保留", "未知字段要保留，不能吃数据")
        # 再写一次（confirm）不破坏归一化后的结构
        self.assertTrue(fleetd.confirm_requirement("R01")["confirmedByUser"])

    def test_status_command_and_evidence_dedupe(self):
        fleetd.add_requirement(quote="用户：受阻", requirement="受阻的条目也要能记")
        blocked = fleetd.set_requirement_status("R01", "blocked")
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(self.ledger()["requirements"][0]["status"], "blocked")
        self.assertEqual([item["id"] for item in fleetd.load_requirements_audit()["blocked"]],
                         ["R01"])
        code, out, _ = self.run_cli(fleetd.command_req_status, id="R01", status="待落地", json=False)
        self.assertEqual(code, 0)
        self.assertIn("待落地", out)
        # 同一路径重复 --evidence 只记一次
        fleetd.land_requirement("R01", ["docs/a.md", "docs/a.md"])
        stored = self.ledger()["requirements"][0]
        self.assertEqual([item["path"] for item in stored["evidence"]], ["docs/a.md"])

    def test_cli_exit_codes(self):
        code, out, _ = self.run_cli(fleetd.command_req_add, quote="用户：命令行",
                                    requirement="命令行也能加", card="T217",
                                    status=None, evidence=["docs/requirements.md"], json=False)
        self.assertEqual(code, 0)
        self.assertIn("R01", out)

        code, _, _ = self.run_cli(fleetd.command_req_add, quote="q", requirement="r",
                                  card=None, status="nope", evidence=None, json=False)
        self.assertEqual(code, 1, "非法状态必须 exit 1 且不写盘")

        code, _, err = self.run_cli(fleetd.command_req_landed, id="R01", evidence=[], json=False)
        self.assertEqual(code, 1)
        self.assertIn("--evidence", err)

        code, out, _ = self.run_cli(fleetd.command_req_confirm, id="R02", json=False)
        self.assertEqual(code, 1, "不存在的 id 不能假装成功")

        code, out, _ = self.run_cli(fleetd.command_req_list, pending=True, status=None, json=False)
        self.assertEqual(code, 0)
        self.assertIn("R01", out)

        code, out, _ = self.run_cli(fleetd.command_req_audit, json=True)
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["counts"]["total"], 1)

        code, _, _ = self.run_cli(fleetd.command_req)
        self.assertEqual(code, 2, "没有子命令时打帮助并 exit 2")


class AuditTests(RequirementsTestBase):
    def seed(self):
        fleetd.add_requirement(quote="用户：心跳", requirement="每轮汇报有心跳行", card="T203")
        fleetd.add_requirement(quote="用户：确认制", requirement="落地要用户确认", card="T217")
        unconfirmed = fleetd.add_requirement(quote="用户：要证据", requirement="落地必须有证据")
        fleetd.land_requirement("R02", ["docs/orchestrator-protocol.md"])
        fleetd.land_requirement("R03", ["docs/mr-aicr-protocol.md"])
        return unconfirmed

    def test_audit_lists_three_buckets(self):
        self.seed()
        # R04：手写成 landed 但没有 evidence —— 审计必须点名
        pathlib.Path(fleetd.requirements_path()).write_text(json.dumps({
            "version": 1,
            "requirements": self.ledger()["requirements"] + [{
                "id": "R04", "sourceQuote": "手写", "requirement": "落地了但没证据",
                "status": "landed", "evidence": [], "confirmedByUser": False,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        audit = fleetd.load_requirements_audit()
        self.assertEqual(audit["counts"]["total"], 4)
        self.assertEqual([item["id"] for item in audit["pending"]], ["R01"])
        self.assertEqual([item["id"] for item in audit["landedUnconfirmed"]], ["R02", "R03", "R04"])
        self.assertEqual([item["id"] for item in audit["noEvidence"]], ["R04"])
        line = fleetd.requirements_audit_line(audit)
        self.assertIn("未落地 1", line)
        self.assertIn("已落地待确认 3", line)
        self.assertIn("无证据 1", line)

    def test_confirm_clears_pending_confirmation(self):
        self.seed()
        fleetd.confirm_requirement("R03")
        audit = fleetd.load_requirements_audit()
        self.assertNotIn("R03", [item["id"] for item in audit["landedUnconfirmed"]])
        self.assertEqual([item["id"] for item in audit["confirmed"]], ["R03"])

    def test_all_confirmed_yields_empty_line(self):
        fleetd.add_requirement(quote="用户：一条", requirement="唯一要求")
        fleetd.land_requirement("R01", ["docs/requirements.md"])
        fleetd.confirm_requirement("R01")
        audit = fleetd.load_requirements_audit()
        self.assertEqual(fleetd.requirements_audit_line(audit), "")
        self.assertEqual(fleetd.requirements_audit_notice(audit), "")

    def test_broken_ledger_is_tolerated_by_readers(self):
        pathlib.Path(fleetd.requirements_path()).write_text("{not json", encoding="utf-8")
        audit = fleetd.load_requirements_audit()
        self.assertEqual(audit["counts"]["total"], 0)
        self.assertIn("JSON", audit["error"])
        # brief/overview 不能因为台账坏了就崩
        view = fleetd.collect_workspace_view(fleetd.empty_state())
        self.assertIn("⑦ 待你确认：无", fleetd.render_brief(view))
        self.assertNotIn("要求台账", fleetd.render_overview(view))


class BriefOverviewTests(RequirementsTestBase):
    def seed_view(self):
        fleetd.add_requirement(quote="用户：心跳", requirement="每轮汇报有心跳行", card="T203")
        fleetd.land_requirement("R01", ["docs/fleet-operator-playbook.md"])
        state = fleetd.empty_state()
        state["tasks"] = [{
            "id": "T217", "title": "要求台账", "status": "passed", "round": 1,
            "workerSessionId": "", "acceptance": {"passed": 3, "failed": 0},
            "workspace": "D:\\dsh-fleet",
        }]
        return fleetd.collect_workspace_view(state)

    def test_brief_has_pending_confirmation_section(self):
        view = self.seed_view()
        text = fleetd.render_brief(view)
        self.assertIn("⑦ 待你确认", text)
        self.assertIn("要求台账", text)
        self.assertIn("R01", text)
        self.assertLessEqual(len(text), fleetd.BRIEF_TEXT_BUDGET)
        # 段必须在全文末尾（每轮汇报的固定收尾）
        tail = text.splitlines()[-1]
        self.assertTrue(tail.startswith("⑦ 待你确认"), tail)

    def test_brief_says_none_without_ledger(self):
        view = fleetd.collect_workspace_view(fleetd.empty_state())
        self.assertIn("⑦ 待你确认：无", fleetd.render_brief(view))

    def test_overview_has_requirements_line(self):
        view = self.seed_view()
        text = fleetd.render_overview(view)
        self.assertIn("待你确认（要求台账）", text)
        self.assertIn("R01", text)
        self.assertLessEqual(len(text), fleetd.OVERVIEW_TEXT_BUDGET)

    def test_overview_json_carries_audit(self):
        view = self.seed_view()
        payload = fleetd.overview_payload(view)
        self.assertEqual(payload["requirements"]["counts"]["total"], 1)
        self.assertEqual([item["id"] for item in payload["requirements"]["landedUnconfirmed"]],
                         ["R01"])
        self.assertEqual(payload["requirements"]["noEvidence"], [])

    def test_brief_hard_rules_include_new_t217_rules(self):
        text = "\n".join(fleetd.BRIEF_HARD_RULES)
        for marker in ("fleetd req add", "只口头答应不建条目",
                       "新开子任务", "不抽走正在跑的 worker", "fleetd interject",
                       "待你确认", "fleetd req confirm",
                       "seed 口径", "不新增行", "manifest.json", "运行期注入"):
            self.assertIn(marker, text)


class WatchOnlyOnChangeTests(RequirementsTestBase):
    def args(self, dry_run=False, notify=None):
        return argparse.Namespace(notify=notify, dry_run=dry_run)

    def test_pushes_once_per_changed_confirmation_set(self):
        errors = []
        state = {"commanderSessionId": "session-commander"}
        self.assertEqual(fleetd._watch_requirements_audit(
            self.args(), state, errors, fleetd._now_local())["state"], "clear")

        fleetd.add_requirement(quote="用户：心跳", requirement="每轮汇报有心跳行")
        fleetd.land_requirement("R01", ["docs/requirements.md"])
        first = fleetd._watch_requirements_audit(self.args(), state, errors, fleetd._now_local())
        self.assertEqual(first["state"], "pushed")
        self.assertIn("要求台账", first["text"])
        self.assertEqual(len(self.relay_lines()), 1)

        # 同一集合：静默（不刷屏），也不重复入队
        second = fleetd._watch_requirements_audit(self.args(), state, errors, fleetd._now_local())
        self.assertEqual(second["state"], "unchanged")
        self.assertIsNone(second["messageId"])
        self.assertEqual(len(self.relay_lines()), 1)

        # 集合变了：再推一次
        fleetd.add_requirement(quote="用户：第二条", requirement="新要求也要进台账")
        third = fleetd._watch_requirements_audit(self.args(), state, errors, fleetd._now_local())
        self.assertEqual(third["state"], "pushed")
        self.assertEqual(len(self.relay_lines()), 2)

        # 全部确认后：清签名，不推「无」
        fleetd.confirm_requirement("R01")
        fleetd.land_requirement("R02", ["docs/requirements.md"])
        fleetd.confirm_requirement("R02")
        cleared = fleetd._watch_requirements_audit(self.args(), state, errors, fleetd._now_local())
        self.assertEqual(cleared["state"], "clear")
        self.assertEqual(len(self.relay_lines()), 2)
        self.assertEqual(errors, [])

    def test_dry_run_never_writes(self):
        fleetd.add_requirement(quote="用户：干跑", requirement="干跑不落盘")
        fleetd.land_requirement("R01", ["docs/requirements.md"])
        result = fleetd._watch_requirements_audit(
            self.args(dry_run=True), {"commanderSessionId": "s"}, [],
            fleetd._now_local())
        self.assertEqual(result["state"], "would-push")
        self.assertEqual(self.relay_lines(), [])
        self.assertFalse(os.path.exists(fleetd.requirements_audit_ledger_path()))

    def test_no_target_is_not_an_error(self):
        fleetd.add_requirement(quote="用户：无人可推", requirement="没有 commander 时静默")
        fleetd.land_requirement("R01", ["docs/requirements.md"])
        errors = []
        result = fleetd._watch_requirements_audit(self.args(), {}, errors, fleetd._now_local())
        self.assertEqual(result["state"], "no-target")
        self.assertEqual(errors, [])
        self.assertEqual(self.relay_lines(), [])

    def test_notify_alias_is_enqueued_as_session_id(self):
        """The relay host only understands session ids; never enqueue "lead"."""
        # 合成 session id：故意不写成 UUID 形状，源码里不出现任何真实会话标识。
        lead_session = "session-synthetic-lead"
        pathlib.Path(fleetd.TARGETS_FILE).write_text(json.dumps({
            "lead": lead_session,
        }), encoding="utf-8")
        fleetd.add_requirement(quote="用户：别名要解析", requirement="心跳别名必须落成 session id")
        fleetd.land_requirement("R01", ["docs/requirements.md"])
        errors = []
        result = fleetd._watch_requirements_audit(
            self.args(notify="lead"), {"commanderSessionId": "session-other"},
            errors, fleetd._now_local())
        self.assertEqual(result["state"], "pushed")
        record = json.loads(self.relay_lines()[0])
        self.assertEqual(record["sessionId"], lead_session)
        self.assertEqual(errors, [])


class BackfillTests(RequirementsTestBase):
    """T217 回填（+T222 的 R11）：11 条历史要求必须可重放、幂等、不替用户确认。"""

    def test_backfill_is_idempotent_and_complete(self):
        import requirements_backfill as backfill

        added, skipped = backfill.apply()
        self.assertEqual(len(added), 11)
        self.assertEqual(skipped, [])
        again, skipped_again = backfill.apply()
        self.assertEqual((again, len(skipped_again)), ([], 11), "第二次跑必须什么都不加")

        doc = self.ledger()
        entries = doc["requirements"]
        self.assertEqual([item["id"] for item in entries],
                         ["R%02d" % index for index in range(1, 12)])
        for entry in entries:
            self.assertIn(entry["status"], ("landed", "pending", "blocked"))
            self.assertFalse(entry["confirmedByUser"], "回填不能替用户确认")
            if entry["status"] == "landed":
                self.assertTrue(entry["evidence"], "%s 已落地却没有证据" % entry["id"])
            for item in entry["evidence"]:
                target = pathlib.Path(TOOLS).parent / item["path"]
                self.assertTrue(target.exists(), "证据路径不存在：%s" % item["path"])

        audit = fleetd.load_requirements_audit()
        self.assertEqual(audit["counts"]["total"], 11)
        self.assertEqual(audit["counts"]["landedUnconfirmed"], 10)
        self.assertEqual(audit["counts"]["pending"], 1)
        self.assertEqual(audit["counts"]["noEvidence"], 0)

    def test_backfill_contains_aicr_trigger_requirement(self):
        """R11（T222）：push 后立即触发 AICR，不等流水线。"""
        import requirements_backfill as backfill

        backfill.apply()
        by_card = {entry["cardId"]: entry for entry in self.ledger()["requirements"]}
        self.assertIn("T222", by_card)
        entry = by_card["T222"]
        self.assertEqual(entry["id"], "R11")
        self.assertIn("不要等待流水线", entry["sourceQuote"])
        self.assertIn("/code-review-by-mr", entry["requirement"])
        self.assertIn("5 分钟内", entry["requirement"])
        self.assertEqual(entry["status"], "landed")
        self.assertTrue(entry["evidence"])
        self.assertFalse(entry["confirmedByUser"])

    def test_backfill_dry_run_writes_nothing(self):
        import requirements_backfill as backfill

        added, _ = backfill.apply(dry_run=True)
        self.assertEqual(len(added), 11)
        self.assertFalse(os.path.exists(fleetd.requirements_path()))


if __name__ == "__main__":
    unittest.main()
