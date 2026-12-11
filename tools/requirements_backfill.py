"""回填 T217 之前散在对话/文档里的 11 条 Fleet 要求（幂等、可重放）。

为什么要有这个脚本：要求台账只活在机器状态里，换机/换 HOME 就还是会丢。这里把
「T217 开工前已知的 10 条要求 + T222 的 AICR 触发新要求」写成可重放的数据，跑一次就能把台账补回
`state\\requirements.json`（只补缺的条目，已有条目一律不动：不覆盖状态、不覆盖确认）。

用法（在 D:\\dsh-fleet 下）：
    python tools\\requirements_backfill.py                 # 写真实 HOME（%USERPROFILE%\\.dsh\\dsh-fleet）
    python tools\\requirements_backfill.py --dry-run --json # 只打印会补哪几条
    python tools\\requirements_backfill.py --home <dir>     # 写到指定 FLEET_HOME（演练/测试）

来源：用户历次提出的 Fleet 基建要求（任务书清单 + 已落地的规范文档）。
sourceQuote 是用户原话摘录；evidence 是「要求已落地」的可查文件，必须是仓库内
路径（state/ 等只存在于本机的产物一律不收，否则 clean checkout 会记录悬空证据）。
"""
import argparse
import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import fleetd  # noqa: E402

# 11 条已知要求（顺序即回填顺序，未落地/受阻的也照实写，不粉饰）。
REQUIREMENTS = [
    {
        "quote": "每轮汇报里要有心跳，不要等我催进度",
        "requirement": "心跳汇报：worker 运行中按步报进度、总监工侧有常驻心跳，不结束回合也能看到进展",
        "card": "T203",
        "status": "landed",
        "evidence": ["tools/fleetd.py", "docs/fleet-operator-playbook.md"],
    },
    {
        "quote": "每轮汇报末尾固定一段「待你确认」",
        "requirement": "待确认格式：每轮汇报末尾固定「待你确认」段，列未确认产出/决策与要求台账条目，没有就写「无」",
        "card": "T217",
        "status": "landed",
        "evidence": ["tools/fleetd.py", "docs/orchestrator-protocol.md"],
    },
    {
        "quote": "新任务新开子任务，别把正在跑的人抽走",
        "requirement": "新任务一律新开子任务（fleetd spawn），不抽走正在跑的 worker；同一任务纠偏才用 interject",
        "card": "",
        "status": "landed",
        "evidence": ["docs/orchestrator-protocol.md", "docs/briefing-commander.md"],
    },
    {
        "quote": "提交按逻辑分批，不 amend、不强推，推之前先跑本地测试",
        "requirement": "提交规范：按逻辑分批、一个修复一个 commit、不改写历史/不 amend/不强推、推前跑本地单测",
        "card": "",
        "status": "landed",
        "evidence": ["docs/orchestrator-protocol.md", "docs/briefing-commander.md"],
    },
    {
        "quote": "推送前必须跑本地 review，和 CI 用同一套门禁",
        "requirement": "本地 review 同步：推送前跑 local-review（--prelint --gates --gates-enforce），exit 0 才推",
        "card": "T202",
        "status": "landed",
        "evidence": ["docs/fleet-operator-playbook.md", "tools/fleetd.py"],
    },
    {
        "quote": "本地门禁要和 CI 对齐；ES/Doris 集成跑不了就别硬接",
        "requirement": "本地门禁对齐：fleetd review 默认带 CI 同款 --gates/--gates-enforce；ES/Doris 集成跑不了就不接，不能用 no-gates 冒充 CI",
        "card": "T202",
        "status": "landed",
        "evidence": ["tools/fleetd.py", "docs/orchestrator-protocol.md"],
    },
    {
        "quote": "AICR 是 pipeline 自动触发的，别把本地 review 当 AICR 通过",
        "requirement": "AICR 由 pipeline 自动触发：push/webhook 触发后冻结分支，只有阻塞才改，本地 review exit 0 ≠ AICR 通过",
        "card": "T173",
        "status": "landed",
        "evidence": ["docs/mr-aicr-protocol.md", "docs/orchestrator-protocol.md"],
    },
    {
        "quote": "证书类测试复用现有 fixture，不新增 seed 行/列，不改 manifest",
        "requirement": "seed 口径：证书类测试复用现有 fixture——assets.jsonl 只改现有行的列、不新增行，manifest.json 不改，新场景运行期注入 + teardown",
        "card": "T136",
        "status": "landed",
        "evidence": ["docs/mr-aicr-protocol.md", "docs/fleet-operator-playbook.md"],
    },
    {
        "quote": "我没点头的不算过，只有我确认了才算确认",
        "requirement": "用户确认制：要求/产出的「已落地」不等于用户确认，confirmedByUser 只能由用户确认动作置真",
        "card": "T217",
        "status": "landed",
        "evidence": ["tools/fleetd.py", "docs/requirements.md"],
    },
    {
        "quote": "历史卡片要清账，别让旧卡一直挂着",
        "requirement": "历史清账：旧卡按 passed/暂停/归档规则收口，运行中僵尸卡要能看见并清掉",
        "card": "T132",
        "status": "pending",
        "evidence": ["tools/fleetd.py", "docs/fleet-operator-playbook.md"],
    },
    {
        "quote": "下次直接触发aicr吧，不要等待流水线了",
        "requirement": "每次 push 后 5 分钟内出现 /code-review-by-mr 触发评论或 AICR tracked 评论",
        "card": "T222",
        "status": "landed",
        "evidence": ["tools/fleetd.py", "docs/orchestrator-protocol.md",
                     "docs/fleet-operator-playbook.md"],
    },
]


def _missing_evidence(spec) -> list:
    root = os.path.dirname(TOOLS)
    return [path for path in (spec.get("evidence") or [])
            if not os.path.exists(os.path.join(root, path))]


def validate_evidence() -> None:
    """Fail loudly when committed backfill data points at files absent here.

    Evidence must be readable from a clean checkout: machine-only paths such as
    `state/docs-archive/...` would record dangling evidence in the ledger.
    """
    gaps = []
    for spec in REQUIREMENTS:
        missing = _missing_evidence(spec)
        if missing:
            gaps.append("%s → %s" % (spec["requirement"][:32], ", ".join(missing)))
    if gaps:
        raise fleetd.RequirementError(
            "回填证据在仓库里不存在（不能用 state/ 等本机路径）：\n  " + "\n  ".join(gaps))


def apply(dry_run=False):
    """把缺的条目补进当前 HOME 的台账；返回 (added, skipped)。"""
    validate_evidence()
    doc = fleetd.decode_requirements(fleetd._read_requirements_bytes())
    existing = {" ".join(str(item.get("requirement") or "").split())
                for item in doc.get("requirements") or []}
    added, skipped = [], []
    for spec in REQUIREMENTS:
        requirement = " ".join(spec["requirement"].split())
        if requirement in existing:
            skipped.append(requirement)
            continue
        if dry_run:
            added.append({"requirement": requirement, "cardId": spec.get("card") or "",
                          "status": spec["status"], "dryRun": True})
            continue
        entry = fleetd.add_requirement(
            quote=spec["quote"], requirement=requirement,
            card=spec.get("card") or None, status=spec["status"],
            evidence=spec.get("evidence") or [],
        )
        existing.add(requirement)
        added.append({"id": entry["id"], "requirement": entry["requirement"],
                      "cardId": entry["cardId"], "status": entry["status"]})
    return added, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="回填 T217 已知的 11 条 Fleet 要求到 state\\requirements.json（幂等）")
    parser.add_argument("--home", help="写到这个 FLEET_HOME（默认沿用环境变量/宿主默认）")
    parser.add_argument("--dry-run", action="store_true", help="只打印会补哪几条，不写盘")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    if args.home:
        fleetd.HOME = os.path.abspath(args.home)
    try:
        added, skipped = apply(dry_run=args.dry_run)
    except (fleetd.RequirementError, fleetd.FleetdError, OSError) as error:
        print("backfill: %s" % error, file=sys.stderr)
        return 3
    payload = {"ok": True, "dryRun": bool(args.dry_run),
               "file": fleetd.requirements_path(),
               "added": added, "addedCount": len(added),
               "skippedCount": len(skipped),
               "totalAfter": len(fleetd.decode_requirements(
                   fleetd._read_requirements_bytes())["requirements"]) if not args.dry_run
               else None}
    if args.json:
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    print("要求台账回填：新增 %d 条、已存在跳过 %d 条（%s）"
          % (len(added), len(skipped), payload["file"]))
    for item in added:
        print("  + %s" % (item.get("id") or "（dry-run）"))
    if not added:
        print("  （台账已是最新，无需回填）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
