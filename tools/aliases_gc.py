#!/usr/bin/env python3
"""别名表 GC（P1-1）：只删 alias，不删任务卡。

背景：`targets.json` 里 200+ 条 alias 在 `~/.dsh/sessions` 下已经没有会话日志，
`fleetd status` / `session-patrol.py` 大部分时间在扫死链。本工具把「别名」和
「任务卡」彻底分开：

  * 只改 `targets.json`（alias -> session id），**从不改 `state.json`，也从不删卡**；
  * 默认 dry-run：打印「将删除的别名清单」+「每个保留项的理由」；
  * `--apply` 才原子写回 `targets.json`（与 fleetd 共用 `targets.json.lock`）。

保留规则（按优先级）：
  1. alias 是 lead/commander，或 session == state.commanderSessionId -> 指挥官路由
  2. session 被任意任务卡的 workerSessionId 引用（含已归档卡）          -> 卡片绑定
  3. session 目录存在但日志还没落盘（spawn 刚建、日志未 flush）        -> 会话目录存在
  4. `<sessions>/<ws>/<session>/session.v4.jsonl.zstd` 存在             -> 有会话日志
  其余 -> 删除（无会话日志、无卡片绑定）。

安全闸：扫描 `sessions` 根时只要有一个子目录读不了，就整体拒绝（exit 3），
绝不把「读不到」误判成「全是死链」。`--apply` 在锁内重新读 targets，只删
「计划里且指向同一个 session id」的条目，期间新增的 alias 一律保留。

Exit codes: 0 无死链（或 --apply 已写完）; 2 dry-run 还有可删除项;
3 targets/state/sessions 读不了或写失败。

跑法：
  python tools/aliases_gc.py                 # dry-run（默认）
  python tools/aliases_gc.py --apply         # 真正写 targets.json
  python tools/aliases_gc.py --json          # 机器可读
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
DSH_HOME = os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")
FLEET_HOME = os.environ.get("FLEET_HOME") or os.path.join(DSH_HOME, "dsh-fleet")
SESSIONS = os.environ.get("FLEET_SESSIONS") or os.path.join(DSH_HOME, "sessions")
TARGETS = (os.environ.get("FLEET_TARGETS")
           or os.path.join(TOOLS_DIR, "targets.json"))
STATE_CANDIDATES = [
    os.environ.get("FLEET_STATE") or os.path.join(FLEET_HOME, "state.json"),
    os.path.join(TOOLS_DIR, "..", "state", "state.json"),
]
SESSION_LOG_NAMES = ("session.v4.jsonl.zstd", "session.jsonl")
# 别名是内部标识，但指挥官路由被写死在这两个名字上（见 fleetd COMMANDER_ROUTE_ALIASES）。
PROTECTED_ALIASES = {"lead", "commander"}


def session_key(session_id):
    """`session-<uuid>` 与裸 `<uuid>` 是同一个 Session（与 fleetd.session_key 一致）。"""
    value = str(session_id or "").strip()
    return value[8:] if value.startswith("session-") else value


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def discover_sessions(root):
    """一次目录扫描 -> (有目录的 key 集合, 有日志的 key 集合, 是否完整扫完)。"""
    with_dir, with_log = set(), set()
    try:
        workspaces = list(os.scandir(root))
    except OSError:
        return with_dir, with_log, False
    for workspace in workspaces:
        try:
            if not workspace.is_dir():
                continue
        except OSError:
            return with_dir, with_log, False
        try:
            entries = list(os.scandir(workspace.path))
        except OSError:
            return with_dir, with_log, False
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                return with_dir, with_log, False
            key = session_key(entry.name)
            with_dir.add(key)
            for name in SESSION_LOG_NAMES:
                try:
                    if os.path.isfile(os.path.join(entry.path, name)):
                        with_log.add(key)
                        break
                except OSError:
                    return with_dir, with_log, False
    return with_dir, with_log, True


def load_state_bindings(paths):
    """session key -> 卡片绑定信息；同时返回 commander session key 与实际读到的路径。"""
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        try:
            state = load_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        bindings = {}
        for task in state.get("tasks") or []:
            if not isinstance(task, dict):
                continue
            session_id = str(task.get("workerSessionId") or "").strip()
            if not session_id:
                continue
            key = session_key(session_id)
            entry = bindings.setdefault(key, {"taskIds": [], "titles": [], "active": False})
            task_id = str(task.get("id") or "").strip()
            if task_id and task_id not in entry["taskIds"]:
                entry["taskIds"].append(task_id)
            title = str(task.get("title") or "").strip()
            if title and title not in entry["titles"]:
                entry["titles"].append(title)
            # 只要有一张未归档卡还绑着，就不算「无卡绑定」。
            if not task.get("archivedAt"):
                entry["active"] = True
        commander = session_key(state.get("commanderSessionId") or "")
        return bindings, commander, path
    return {}, "", None


def _binding_reason(binding):
    task_ids = sorted(binding.get("taskIds") or [])
    titles = [title for title in (binding.get("titles") or []) if title]
    if task_ids:
        label = "卡片 %s 绑定" % "/".join(task_ids[:3])
        if len(task_ids) > 3:
            label += " 等 %d 张" % len(task_ids)
    elif titles:
        label = "卡片「%s」绑定" % titles[0]
    else:
        label = "卡片绑定"
    if not binding.get("active"):
        label += "（已归档；只删别名，不删卡）"
    return label


def build_plan(targets, with_dir, with_log, bindings, commander, protected=PROTECTED_ALIASES):
    """返回 (keep, prune)；两个列表都带 alias/sessionId/reason，便于直接打印或 --json。"""
    keep, prune = [], []
    protected = {str(alias).lower() for alias in protected}
    for alias in sorted(targets):
        session_id = str(targets[alias])
        key = session_key(session_id)
        reason = ""
        if alias.lower() in protected or (commander and key == commander):
            reason = "指挥官路由（lead/commander）"
        elif key in bindings:
            reason = _binding_reason(bindings[key])
        elif key in with_log:
            reason = "有会话日志"
        elif key in with_dir:
            reason = "会话目录存在（日志未落盘）"
        entry = {"alias": alias, "sessionId": session_id}
        if reason:
            entry["reason"] = reason
            keep.append(entry)
        else:
            entry["reason"] = "无会话日志、无卡片绑定"
            prune.append(entry)
    return keep, prune


def write_targets_file(path, targets):
    """原子写 targets.json（与 fleetd.write_targets 同格式）。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = "%s.tmp-%d-%s" % (path, os.getpid(), uuid.uuid4().hex[:8])
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(targets, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def apply_plan(targets_path, planned_prune):
    """在 fleetd 同一把锁下重读 targets，只删「计划里且 session 未变」的别名。"""
    import fleetd  # 复用同一把 targets.json.lock / FleetdError

    planned = {entry["alias"]: entry["sessionId"] for entry in planned_prune}
    if not planned:
        return []
    with fleetd.file_lock(targets_path + ".lock"):
        current = load_json(targets_path)
        if not isinstance(current, dict):
            raise ValueError("targets.json is not a JSON object: %s" % targets_path)
        doomed = [alias for alias, session_id in planned.items()
                  if current.get(alias) == session_id]
        if doomed:
            kept = {alias: session_id for alias, session_id in current.items()
                    if alias not in set(doomed)}
            write_targets_file(targets_path, kept)
        return sorted(doomed)


def _print_human(keep, prune, dry_run, targets_path, sessions, state_path):
    print("aliases-gc: %d 个别名 · 保留 %d · 将删除 %d（%s；只删别名，不删任务卡）"
          % (len(keep) + len(prune), len(keep), len(prune),
             "dry-run，未写 targets.json" if dry_run else "已写 targets.json"))
    print("  targets: %s" % targets_path)
    print("  sessions: %s" % sessions)
    print("  state: %s" % (state_path or "（未找到 state.json：不检查卡片绑定）"))
    if prune:
        print("将删除（%d）：" % len(prune))
        for entry in prune:
            print("  %s  %s  %s" % (entry["alias"], entry["sessionId"], entry["reason"]))
    else:
        print("将删除（0）：没有死链")
    if keep:
        print("保留（%d）：" % len(keep))
        for entry in keep:
            print("  %s  %s  %s" % (entry["alias"], entry["sessionId"], entry["reason"]))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="清理 targets.json 里没有会话日志、也没有卡片绑定的死 alias（只删别名）")
    parser.add_argument("--apply", action="store_true",
                        help="真正写 targets.json；默认 dry-run")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--targets", default=TARGETS, help="targets.json 路径")
    parser.add_argument("--sessions", default=SESSIONS, help="DSH 会话日志根目录")
    parser.add_argument("--state", action="append", default=None,
                        help="state.json 路径（可重复；默认 ~/.dsh/dsh-fleet/state.json 与仓库 state/）")
    parser.add_argument("--keep-alias", action="append", default=[], metavar="ALIAS",
                        help="额外保留的别名（可重复）")
    args = parser.parse_args(argv)

    targets_path = args.targets
    if not os.path.isfile(targets_path):
        print("aliases-gc: targets.json not found: %s" % targets_path, file=sys.stderr)
        return 3
    try:
        targets = load_json(targets_path)
    except (OSError, ValueError) as error:
        print("aliases-gc: cannot read %s: %s" % (targets_path, error), file=sys.stderr)
        return 3
    if not isinstance(targets, dict):
        print("aliases-gc: targets.json is not a JSON object: %s" % targets_path,
              file=sys.stderr)
        return 3

    with_dir, with_log, complete = discover_sessions(args.sessions)
    if not complete:
        print("aliases-gc: sessions tree unreadable/incomplete: %s "
              "(refusing to prune; fix the path or use --sessions)" % args.sessions,
              file=sys.stderr)
        return 3

    state_paths = args.state if args.state else STATE_CANDIDATES
    bindings, commander, state_path = load_state_bindings(state_paths)
    protected = set(PROTECTED_ALIASES) | {alias.lower() for alias in args.keep_alias}
    initial_total = len(targets)
    keep, prune = build_plan(targets, with_dir, with_log, bindings, commander, protected)

    applied = []
    if args.apply and prune:
        try:
            applied = apply_plan(targets_path, prune)
            # 锁内可能有人新增/改绑：按写后的表重算一遍，报告才和磁盘一致。
            targets = load_json(targets_path)
            keep, prune = build_plan(targets, with_dir, with_log, bindings,
                                     commander, protected)
        except Exception as error:  # FleetdError / OSError / ValueError
            print("aliases-gc: apply failed: %s" % error, file=sys.stderr)
            return 3

    if args.json:
        payload = {
            "ok": True,
            "dryRun": not args.apply,
            "apply": bool(args.apply),
            "targetsFile": targets_path,
            "sessions": args.sessions,
            "stateFile": state_path,
            "total": initial_total,
            "keep": keep,
            "prune": prune,
            "applied": applied,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_human(keep, prune, not args.apply, targets_path, args.sessions, state_path)
        if not args.apply and prune:
            print("  dry-run: 加 --apply 才写 targets.json（state.json / 任务卡不会被改）")
    if args.apply:
        return 0
    return 2 if prune else 0


if __name__ == "__main__":
    sys.exit(main())
