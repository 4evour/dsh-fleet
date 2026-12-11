#!/usr/bin/env python3
"""Archive or restore DSH Fleet task cards (state.json), with backup + rollback.

Background: `tools/fleetd.py parse-reports` only ever UPSERTS tasks. Nothing
archives them, so finished or abandoned cards stay on the sidebar forever and
the only built-in escape is the per-card × (or 清空已完成, which only removes
`passed`). The 2026-11-26 audit found a hand-written cleanup script that hard
coded "keep these 4 ids" and silently dropped 8 cards + hid their worker
sessions - this tool replaces that pattern with a reversible, selection-based
archive (tasks move to a dated archive file; sessions are never touched).

Dry-run is the DEFAULT. Nothing is written without --apply.

Usage
    python tools/fleet_task_archive.py                              # show what would be archived
    python tools/fleet_task_archive.py --all-done --apply           # archive passed/failed cards
    python tools/fleet_task_archive.py --status passed --older-than-hours 24 --apply
    python tools/fleet_task_archive.py --ids T08,T09 --apply
    python tools/fleet_task_archive.py --restore D:\\dsh-fleet\\state\\task-archive-20261126.json

What it writes (only these three):
    <fleet-home>/state.json.bak-archive-<stamp>     byte copy of the pre-change state
    <repo>/state/task-archive-<YYYYMMDD>.json       archived task objects (merged by id)
    <fleet-home>/state.json                         tasks removed, updatedAt bumped, atomic rename

Rollback
    Copy-Item "<fleet-home>\\state.json.bak-archive-<stamp>" "<fleet-home>\\state.json" -Force
(or `--restore <archive-file>` to bring back only the archived cards.)

Safety
    * takes the same `state.lock` advisory lock as the sidecar (`fleetd.file_lock`),
    * re-reads state.json under the lock so a concurrent sidecar upsert is not lost,
    * refuses to run on invalid JSON or unknown --status values,
    * never deletes session logs, never edits hiddenSessions, never hides workers.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleetd  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_DIR = os.path.join(REPO, "state")
VALID_STATUS = {
    "queued", "dispatched", "running", "verifying", "rework",
    "needs_decision", "blocked", "passed", "failed", "paused", "cancelled",
}


def stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def read_state():
    path = fleetd.state_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise SystemExit("state.json not found: %s" % path)
    try:
        state = json.loads(raw)
    except ValueError as error:
        raise SystemExit("state.json is not valid JSON (%s); refusing to touch it: %s" % (error, path))
    if not isinstance(state, dict) or not isinstance(state.get("tasks"), list):
        raise SystemExit("state.json has no tasks list; refusing to touch it: %s" % path)
    return state, raw


def task_age_hours(task):
    value = task.get("updatedAt")
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            at = datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        return (datetime.now(timezone.utc) - at).total_seconds() / 3600.0
    return None


def select(tasks, args):
    statuses = None
    if args.all_done:
        statuses = {"passed", "failed", "cancelled"}
    elif args.status:
        statuses = {item.strip() for item in args.status.split(",") if item.strip()}
        unknown = statuses - VALID_STATUS
        if unknown:
            raise SystemExit("unknown --status value(s): %s (valid: %s)"
                             % (", ".join(sorted(unknown)), ", ".join(sorted(VALID_STATUS))))
    ids = {item.strip().upper() for item in (args.ids or "").split(",") if item.strip()}
    picked, skipped = [], []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if ids:
            (picked if tid.upper() in ids else skipped).append(task)
            continue
        if statuses is not None and task.get("status") not in statuses:
            skipped.append(task)
            continue
        age = task_age_hours(task)
        if args.older_than_hours is not None and (age is None or age < args.older_than_hours):
            skipped.append(task)
            continue
        picked.append(task)
    return picked, skipped


def load_archive(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except ValueError as error:
        raise SystemExit("archive file is not valid JSON (%s): %s" % (error, path))
    tasks = data.get("tasks") if isinstance(data, dict) else None
    return tasks if isinstance(tasks, list) else []


def write_json_atomic(path, payload):
    tmp = path + ".tmp-archive-" + str(os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def describe(tasks):
    rows = []
    for task in tasks:
        age = task_age_hours(task)
        rows.append("  %-4s %-14s %-9s %s%s" % (
            task.get("id"), task.get("status"), task.get("title", "")[:60],
            ("%.1fh" % age) if age is not None else "age?",
            "" if task.get("workerSessionId") else "  (no worker)",
        ))
    return "\n".join(rows)


def do_apply(args):
    state, raw_before = read_state()
    picked, skipped = select(state["tasks"], args)
    if not picked:
        print("nothing to archive (tasks=%d skipped=%d)" % (len(state["tasks"]), len(skipped)))
        return 0
    unconfirmed = [str(task.get("id")) for task in picked
                   if not (isinstance(task.get("userConfirmedAt"), str)
                           and task["userConfirmedAt"].strip() != "")]
    if unconfirmed:
        print("refuse: 以下卡片未经用户确认，先 fleetd confirm --task <id>：%s"
              % ", ".join(unconfirmed))
        return 1
    keep_ids = {str(task.get("id")) for task in picked}
    backup_path = os.path.join(fleetd.HOME, "state.json.bak-archive-" + stamp())
    archive_name = args.archive or os.path.join(ARCHIVE_DIR, "task-archive-%s.json" % datetime.now().strftime("%Y%m%d"))
    print("will archive %d task(s):" % len(picked))
    print(describe(picked))
    print("kept: %s" % (", ".join(sorted(str(t.get("id")) for t in state["tasks"] if str(t.get("id")) not in keep_ids)) or "(none)"))

    with fleetd.file_lock(fleetd.state_lock_path(), timeout=10.0):
        state, raw_locked = read_state()          # re-read under the lock
        if raw_locked != raw_before:
            picked, skipped = select(state["tasks"], args)
            keep_ids = {str(task.get("id")) for task in picked}
            if not picked:
                print("state changed under the lock and nothing matches any more; aborting")
                return 0
            unconfirmed = [str(task.get("id")) for task in picked
                           if not (isinstance(task.get("userConfirmedAt"), str)
                                   and task["userConfirmedAt"].strip() != "")]
            if unconfirmed:
                print("refuse: 以下卡片未经用户确认，先 fleetd confirm --task <id>：%s"
                      % ", ".join(unconfirmed))
                return 1
        with open(fleetd.state_path(), "rb") as handle:
            original = handle.read()
        with open(backup_path, "wb") as handle:
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())

        archived = load_archive(archive_name)
        merged = {str(task.get("id")): task for task in archived if isinstance(task, dict)}
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        for task in picked:
            entry = dict(task)
            entry["archivedAt"] = now
            merged[str(task.get("id"))] = entry
        os.makedirs(os.path.dirname(archive_name), exist_ok=True)
        write_json_atomic(archive_name, {
            "archivedAt": now,
            "source": fleetd.state_path(),
            "tasks": sorted(merged.values(), key=lambda item: str(item.get("id"))),
        })

        state["tasks"] = [task for task in state["tasks"] if str(task.get("id")) not in keep_ids]
        state["updatedAt"] = now
        if not fleetd._write_state_atomic(state, guard_raw=raw_locked.encode("utf-8")):
            print("state changed while archiving; aborting (retry)")
            return 1

    print("")
    print("archived  %d task(s) -> %s" % (len(picked), archive_name))
    print("backup    %s" % backup_path)
    print("rollback  Copy-Item \"%s\" \"%s\" -Force" % (backup_path, fleetd.state_path()))
    print("restore   python tools/fleet_task_archive.py --restore \"%s\"" % archive_name)
    return 0


def do_restore(args):
    archive = args.restore
    archived = load_archive(archive)
    if not archived:
        print("archive has no tasks: %s" % archive)
        return 1
    state, _raw = read_state()
    by_id = {str(task.get("id")): task for task in state["tasks"] if isinstance(task, dict)}
    restored, skipped = [], []
    now_iso = fleetd.iso_now()
    for task in archived:
        if not isinstance(task, dict) or not task.get("id"):
            continue
        tid = str(task.get("id"))
        entry = dict(task)
        entry.pop("archivedAt", None)
        entry.pop("archiveReason", None)
        # A restore starts a new confirmation cycle; old OK/force markers must
        # not authorize a later archive (same rule as fleetd archive --restore).
        for stale in ("userConfirmedAt", "userConfirmedSource", "userConfirmedNote",
                      "archiveForceReason"):
            entry.pop(stale, None)
        # A restore is a real activity update: without bumping updatedAt the
        # next watch-loop gc pass would immediately archive the old passed card
        # again (gc uses updatedAt age, default 24h).
        entry["updatedAt"] = now_iso
        if tid in by_id:
            skipped.append(tid)          # an active card wins over the archived copy
            continue
        by_id[tid] = entry
        restored.append(tid)
    if not restored:
        print("nothing restored (already present: %s)" % (", ".join(sorted(skipped)) or "none"))
        return 0
    backup_path = os.path.join(fleetd.HOME, "state.json.bak-restore-" + stamp())
    with fleetd.file_lock(fleetd.state_lock_path(), timeout=10.0):
        state, raw_locked = read_state()
        current_ids = {str(task.get("id")) for task in state["tasks"] if isinstance(task, dict)}
        add = [by_id[tid] for tid in restored if tid not in current_ids]
        if not add:
            print("state changed under the lock; nothing to restore any more")
            return 0
        with open(fleetd.state_path(), "rb") as handle:
            original = handle.read()
        with open(backup_path, "wb") as handle:
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())
        state["tasks"] = sorted(state["tasks"] + add, key=lambda item: str(item.get("id")))
        state["updatedAt"] = now_iso
        for task in add:
            fleetd._sync_archive_authority(task, state["tasks"], now_iso, True, [])
        if not fleetd._write_state_atomic(state, guard_raw=raw_locked.encode("utf-8")):
            print("state changed while restoring; aborting (retry)")
            return 1
    print("restored %d task(s): %s" % (len(add), ", ".join(sorted(str(t.get("id")) for t in add))))
    print("backup   %s" % backup_path)
    return 0


def do_dry_run(args):
    state, _raw = read_state()
    picked, skipped = select(state["tasks"], args)
    print("dry-run (nothing written). state=%s tasks=%d" % (fleetd.state_path(), len(state["tasks"])))
    if picked:
        print("would archive %d task(s):" % len(picked))
        print(describe(picked))
    else:
        print("nothing matches the selection.")
    if skipped:
        print("would keep %d task(s): %s" % (len(skipped), ", ".join(sorted(str(t.get("id")) for t in skipped))))
    print("")
    print("apply with the same flags plus --apply, e.g.:")
    print("  python tools/fleet_task_archive.py %s%s--apply"
          % ("--all-done " if args.all_done else "",
             ("--status %s " % args.status) if args.status else ""))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="archive/restore DSH Fleet task cards with backup + rollback",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Usage")[1] if "Usage" in __doc__ else "")
    parser.add_argument("--ids", help="comma separated task ids to archive (T08,T09)")
    parser.add_argument("--status", help="comma separated statuses to archive (passed,failed,verifying)")
    parser.add_argument("--all-done", action="store_true", help="shortcut for --status passed,failed,cancelled")
    parser.add_argument("--older-than-hours", type=float, default=None,
                        help="only archive cards whose updatedAt is older than this (default: no age limit)")
    parser.add_argument("--archive", help="archive file path (default <repo>/state/task-archive-YYYYMMDD.json)")
    parser.add_argument("--apply", action="store_true", help="write the change (default is dry-run)")
    parser.add_argument("--restore", metavar="ARCHIVE_FILE", help="merge archived tasks back into state.json")
    args = parser.parse_args(argv)

    if args.restore:
        return do_restore(args)
    if not (args.ids or args.status or args.all_done):
        # Friendly default: show everything finished that is older than a day.
        args.status = "passed,failed,cancelled"
        args.older_than_hours = 24.0 if args.older_than_hours is None else args.older_than_hours
        print("(no selection given: default = finished cards older than 24h; use --ids/--status to change)")
    return do_apply(args) if args.apply else do_dry_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
