#!/usr/bin/env python3
"""fleet prune — 批量归档过时的终态任务卡。

设计目标：把「清理侧栏」从手工逐张 archive 变成一条可重复执行的命令。

规则（三条同时满足才命中）：
  1. 未归档（archivedAt 为空）
  2. 状态属于终态集合（默认 passed / failed）
  3. 最后更新时间早于 --days 天（默认 3）

安全默认：
  - 不带 --apply 时只打印将归档的清单（dry-run），不写任何状态
  - --apply 复用 fleetd 的条件批量归档（fleet_lifecycle，与 `fleetd gc` 同一
    实现）：在 state.lock 内按扫描到的 expected updatedAt 复核，扫描之后被
    更新/复活/归档的卡会跳过并报告，同时写 gc-log 留痕
  - --apply 有失败时汇总失败数并以非零退出，不把部分失败报成成功
  - 命中集合可用 --status / --days / --include-no-worker 调整

用法：
  python tools/fleet_prune.py                 # dry-run（默认）
  python tools/fleet_prune.py --dry-run       # 显式 dry-run，同默认
  python tools/fleet_prune.py --days 7        # 只看 7 天前的
  python tools/fleet_prune.py --apply         # 真正归档
  python tools/fleet_prune.py --json          # 机器可读输出
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
from datetime import datetime, timezone

TERMINAL_STATUSES = ("passed", "failed")


def fleet_home() -> str:
    dsh_home = os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")
    return os.environ.get("FLEET_HOME") or os.path.join(dsh_home, "dsh-fleet")


def state_file() -> str:
    return os.path.join(fleet_home(), "state.json")


def load_state(path: str) -> dict:
    with open(path, "rb") as handle:
        state = json.load(handle)
    if not isinstance(state, dict) or "tasks" not in state:
        raise SystemExit("state.json 结构不符合预期：缺少 tasks")
    # fleetd 把 tasks 写成数组（不是按 id 索引的对象），这里跟它保持同一契约，
    # 结构不对就明确报错，而不是静默算出一份空清单。
    if not isinstance(state.get("tasks"), list):
        raise SystemExit("state.json 结构不符合预期：tasks 不是数组")
    for index, task in enumerate(state["tasks"]):
        if not isinstance(task, dict):
            raise SystemExit("state.json 结构不符合预期：tasks[%d] 不是对象" % index)
    return state


def parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or value == "":
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def card_age_days(task: dict, now: datetime) -> float | None:
    stamp = parse_ts(task.get("updatedAt")) or parse_ts(task.get("reportedAt"))
    if stamp is None:
        return None
    return (now - stamp).total_seconds() / 86400.0


def is_terminal_archived(task: dict) -> bool:
    return bool(task.get("archivedAt"))


def worker_bound(task: dict) -> bool:
    """只有非空白的字符串才算绑定；null / 缺失 / 其它类型都按未绑定处理。"""
    value = task.get("workerSessionId")
    return isinstance(value, str) and value.strip() != ""


def task_id_of(task: dict) -> str | None:
    value = task.get("id")
    return value.strip() if isinstance(value, str) and value.strip() != "" else None


def select_candidates(state: dict, statuses: tuple[str, ...], days: float,
                      include_no_worker: bool, now: datetime
                      ) -> tuple[list[tuple[str, dict]], int]:
    if not isinstance(days, (int, float)) or not math.isfinite(days) or days < 0:
        raise SystemExit("days 必须是有限的非负数，收到 %r" % (days,))
    picked: list[tuple[str, dict]] = []
    skipped_invalid_id = 0
    for task in state["tasks"]:
        if is_terminal_archived(task):
            continue
        if task.get("status") not in statuses:
            continue
        task_id = task_id_of(task)
        if task_id is None:
            # 没有合法 id 的卡没法安全调用 fleetd 的归档路径；计数后跳过，
            # 不把脏数据静默当成“已处理”。
            skipped_invalid_id += 1
            continue
        if not include_no_worker and not worker_bound(task):
            # 无 worker 绑定的卡多半还需要人看，默认不动
            continue
        age = card_age_days(task, now)
        if age is None or age < days:
            continue
        picked.append((task_id, task))
    picked.sort(key=lambda item: item[0])
    return picked, skipped_invalid_id


def archive_candidates(candidates: list[tuple[str, dict]], reason: str
                       ) -> tuple[list[str], list[dict], list[str]]:
    """在 fleetd 的 state.lock 内按 expected updatedAt 条件归档候选。

    复用 `fleet_lifecycle._archive_entries`（`fleetd gc` 的同一实现）：只有
    扫描时看到的 updatedAt 仍与锁内一致才写 archivedAt，扫描后被更新/复活/
    归档的卡以 skipped 返回，而不是仅凭 task id 无条件下写。
    """
    fleetd_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleetd.py")
    if not os.path.exists(fleetd_path):
        raise RuntimeError("找不到同目录的 fleetd.py，无法执行 --apply")
    spec = importlib.util.spec_from_file_location("fleet_prune_fleetd", fleetd_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 %s" % fleetd_path)
    fd = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = fd
    spec.loader.exec_module(fd)
    entries = {task_id: str(task.get("updatedAt") or "") for task_id, task in candidates}
    result = fd.lifecycle()._archive_entries(
        fd, None, entries, fd.iso_now(), reason=reason)
    return result["archived"], result["skipped"], result["warnings"]


def non_negative_days(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("需要数字，收到 %r" % text)
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("需要有限数字，收到 %r" % text)
    if value < 0:
        raise argparse.ArgumentTypeError("不能为负，收到 %r" % text)
    return value


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fleet_prune.py", description="批量归档过时的终态任务卡")
    parser.add_argument("--days", type=non_negative_days, default=3.0,
                        help="超过多少天未更新才命中（默认 3，不能为负）")
    parser.add_argument("--status", default=",".join(TERMINAL_STATUSES),
                        help="终态集合，逗号分隔（默认 passed,failed）")
    parser.add_argument("--include-no-worker", action="store_true",
                        help="连没有 worker 绑定的卡一起归档（默认跳过）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="真正执行归档（默认 dry-run）")
    mode.add_argument("--dry-run", action="store_true",
                      help="显式 dry-run（默认行为，仅用于让调用方写清楚意图）")
    parser.add_argument("--reason", default="", help="归档理由，写进 gc-log")
    parser.add_argument("--json", action="store_true", help="输出机器可读结果")
    args = parser.parse_args(argv)

    statuses = tuple(part.strip() for part in args.status.split(",") if part.strip())
    path = state_file()
    if not os.path.exists(path):
        print("找不到 state.json：%s" % path, file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    candidates, skipped_invalid = select_candidates(
        load_state(path), statuses, args.days, args.include_no_worker, now)

    reason = args.reason or ("prune: %s 天未更新的终态卡" % args.days)
    archived_ids: list[str] = []
    skipped_items: list[dict] = []
    warnings: list[str] = []
    archive_error = ""
    if args.apply and candidates:
        try:
            archived_ids, skipped_items, warnings = archive_candidates(candidates, reason)
        except Exception as error:  # noqa: BLE001 — 加载/锁/写状态失败都要变成非零退出
            archive_error = str(error)

    archived_keys = {str(item).upper() for item in archived_ids}
    skipped_reasons = {str(item.get("taskId", "")).upper(): str(item.get("reason", ""))
                       for item in skipped_items}
    results = []
    failures = 0
    skipped_changed = 0
    for task_id, task in candidates:
        skipped = False
        if not args.apply:
            ok, detail = True, "dry-run"
        elif archive_error:
            ok, detail = False, "归档失败：%s" % archive_error
            failures += 1
        elif task_id.upper() in archived_keys:
            ok, detail = True, "archived"
        else:
            ok = False
            skipped = True
            skipped_changed += 1
            detail = skipped_reasons.get(task_id.upper(), "扫描后任务已不存在")
        results.append({
            "id": task_id,
            "status": task.get("status"),
            "ageDays": round(card_age_days(task, now) or 0.0, 1),
            "workerSessionId": task.get("workerSessionId", ""),
            "ok": ok,
            "failed": bool(args.apply and not ok and not skipped),
            "skipped": skipped,
            "archived": bool(args.apply and ok),
            "detail": detail,
        })

    payload = {
        "stateFile": path,
        "dryRun": not args.apply,
        "days": args.days,
        "statuses": list(statuses),
        "matched": len(results),
        "failed": failures,
        "skippedChanged": skipped_changed,
        "skippedInvalidId": skipped_invalid,
        "warnings": warnings,
        "results": results,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        mode = "DRY-RUN" if not args.apply else "APPLIED"
        print("[%s] %d 张卡命中（days=%s, status=%s）" %
              (mode, len(results), args.days, ",".join(statuses)))
        for item in results:
            mark = "!!" if item["failed"] else ("--" if item["skipped"] else "  ")
            print("  %s %-8s %-7s age=%sd %s" %
                  (mark, item["id"], item["status"], item["ageDays"],
                   ("-> " + item["detail"]) if args.apply else ""))
        if skipped_invalid:
            print("\n跳过 %d 张没有合法 id 的卡。" % skipped_invalid)
        if skipped_changed:
            print("\n跳过 %d 张扫描后已变化的卡（见上方 -- 项）。" % skipped_changed)
        for warning in warnings:
            print("\n警告：%s" % warning)
        if failures:
            print("\n%d 张卡归档失败，退出码 1。" % failures)
        elif not args.apply and results:
            print("\n确认无误后加 --apply 执行。")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
