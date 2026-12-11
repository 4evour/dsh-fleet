#!/usr/bin/env python3
"""Repair task-card worker bindings and stale statuses in state.json.

Fixes the two data defects found by the 2026-11-26 audit:

  * a card's `workerSessionId` points at a session directory that does not exist
    (T02 pointed at `…-894a-…` while the real directory is `…-894b-…`, so the
    sidebar showed `（未列出）` and clicking the card did nothing);
  * a card sits in `verifying`/`running` for longer than --stale-hours with no
    new report (dead "验收中" cards).

Dry-run is the default. `--apply` takes the same advisory `state.lock` as the
sidecar, re-reads state under the lock, writes a byte backup first and replaces
state.json atomically.

Usage:
    python tools/fleet_state_repair.py                       # report only
    python tools/fleet_state_repair.py --apply               # blank invalid workers
    python tools/fleet_state_repair.py --stale-hours 24 --downgrade-stale --apply
    python tools/fleet_state_repair.py --set-worker T02=session-2c9867dd-...-894b-... --apply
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


def task_age_hours(task):
    value = task.get("updatedAt")
    if not isinstance(value, str):
        return None
    try:
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - at).total_seconds() / 3600.0


def report(state, stale_hours):
    commander = state.get("commanderSessionId")
    print("state: %s" % fleetd.state_path())
    print("tasks: %d  commander: %s" % (len(state.get("tasks") or []), commander))
    fixes = 0
    for task in state.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        tid = task.get("id")
        worker = task.get("workerSessionId") or ""
        reporter = task.get("reporterSessionId") or ""
        age = task_age_hours(task)
        line = "  %-4s %-14s worker=%s" % (tid, task.get("status"), worker or "(none)")
        if worker and not fleetd.valid_worker(worker, reporter, commander):
            line += "  <-- INVALID (dir missing or equals reporter/commander)"
            fixes += 1
        if task.get("status") in ("verifying", "running") and age is not None and age > stale_hours:
            line += "  <-- STALE %.1fh (would downgrade to needs_decision)" % age
            fixes += 1
        print(line)
    print("candidate fixes: %d" % fixes)


def apply_repairs(state, set_workers, downgrade_stale, stale_hours, normalize_hidden=False):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    changed = []
    # Kept apart from `changed`: a refused request is not a state mutation, so it
    # must not trigger a state write or a success exit.
    refusals = []
    commander = state.get("commanderSessionId")
    for task in state.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        forced = set_workers.get(tid.upper())
        if forced is not None:
            if not fleetd.session_dir_exists(forced):
                raise SystemExit("refusing: %s target session does not exist: %s" % (tid, forced))
            # Same rule as spawn/backfill: a binding the host would blank (worker
            # == reporter or == commander) must never be written here either.
            rejection = fleetd.worker_bind_rejection(forced, task, commander=commander)
            if rejection is not None:
                refusals.append("%s worker NOT set (%s): %s" % (tid, forced, rejection))
                continue
            if task.get("workerSessionId") != forced:
                task["workerSessionId"] = forced
                # Mark it fleetd-written so the 200-card cap cannot evict it.
                if not isinstance(task.get("source"), str) or task.get("source") == "":
                    task["source"] = fleetd.SPAWN_CARD_SOURCE
                task["updatedAt"] = now
                changed.append("%s worker -> %s" % (tid, forced))
            continue
        worker = task.get("workerSessionId") or ""
        if worker and not fleetd.valid_worker(worker, task.get("reporterSessionId") or None, commander):
            task["workerSessionId"] = ""
            task["updatedAt"] = now
            changed.append("%s worker blanked (invalid: %s)" % (tid, worker))
        if downgrade_stale and task.get("status") in ("verifying", "running"):
            age = task_age_hours(task)
            if age is not None and age > stale_hours:
                task["status"] = "needs_decision"
                task["updatedAt"] = now
                changed.append("%s status verifying/running -> needs_decision (%.1fh stale)" % (tid, age))
    if normalize_hidden:
        seen, hidden, dropped = set(), [], []
        for entry in state.get("hiddenSessions") or []:
            if not isinstance(entry, str) or entry == "":
                continue
            canonical = entry[len("session-"):] if entry.startswith("session-") else entry
            if canonical in seen:
                dropped.append(entry)
                continue
            seen.add(canonical)
            hidden.append(canonical)
            if canonical != entry:
                changed.append("hidden %s -> %s" % (entry, canonical))
        if hidden != (state.get("hiddenSessions") or []):
            state["hiddenSessions"] = hidden
            changed.append("hiddenSessions normalized (%d entries, %d duplicate(s) dropped)"
                           % (len(hidden), len(dropped)))
    if changed:
        state["updatedAt"] = now
    return changed, refusals


def main(argv=None):
    parser = argparse.ArgumentParser(description="repair fleet task-card bindings / stale statuses")
    parser.add_argument("--apply", action="store_true", help="write state.json (default: report only)")
    parser.add_argument("--set-worker", action="append", default=[], metavar="T02=session-...",
                        help="force one card's worker session (repeatable)")
    parser.add_argument("--downgrade-stale", action="store_true",
                        help="downgrade verifying/running cards older than --stale-hours")
    parser.add_argument("--stale-hours", type=float, default=24.0)
    parser.add_argument("--normalize-hidden", action="store_true",
                        help="canonicalize hiddenSessions ids (strip the session- prefix, dedupe)")
    args = parser.parse_args(argv)

    set_workers = {}
    for item in args.set_worker:
        if "=" not in item:
            raise SystemExit("--set-worker expects TID=session-id, got %r" % item)
        tid, sid = item.split("=", 1)
        set_workers[tid.strip().upper()] = sid.strip()

    raw = open(fleetd.state_path(), "rb").read()
    state = json.loads(raw.decode("utf-8"))
    report(state, args.stale_hours)
    if not args.apply:
        if set_workers or args.downgrade_stale:
            print("\n(dry-run) re-run with --apply to write the repairs")
        return 0

    with fleetd.file_lock(fleetd.state_lock_path(), timeout=10.0):
        with open(fleetd.state_path(), "rb") as handle:
            original = handle.read()
        state = json.loads(original.decode("utf-8"))
        # Decide ownership BEFORE apply_repairs bumps `updatedAt`: for a card whose
        # `source` was dropped by the host, report_owned_task can only trust the
        # ledger, and the coverage rule needs the OLD updatedAt to match it.
        authority = fleetd.load_report_authority()
        owned_ids = {str(task.get("id", "")).upper()
                     for task in state.get("tasks") or []
                     if isinstance(task, dict) and fleetd.report_owned_task(task, authority)}
        changed, refusals = apply_repairs(state, set_workers, args.downgrade_stale,
                                          args.stale_hours, args.normalize_hidden)
        for refusal in refusals:
            print("refused: %s" % refusal, file=sys.stderr)
        if not changed:
            # A refused request changes nothing: never write state or report a
            # success for it.
            print("nothing to repair")
            return 1 if refusals else 0
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = fleetd.state_path() + ".bak-repair-" + stamp
        shutil.copyfile(fleetd.state_path(), backup)
        if not fleetd._write_state_atomic(state, guard_raw=original):
            print("state changed under the lock; aborting repair (retry)")
            return 1
        anchor = state.get("updatedAt")
        authority_warnings = []
        for task in state.get("tasks") or []:
            # Both fleetd writers own their cards; re-anchor each one the repair
            # just bumped (using the ownership decided before the bump).
            if (isinstance(task, dict) and task.get("updatedAt") == anchor
                    and str(task.get("id", "")).upper() in owned_ids):
                fleetd._sync_archive_authority(task, state["tasks"], anchor, True,
                                               authority_warnings)
    for warning in authority_warnings:
        print("warning: %s" % warning, file=sys.stderr)
    if authority_warnings:
        print("partial repair: report-authority.json was not re-anchored; "
              "re-run after fixing the ledger", file=sys.stderr)
    print("\nrepaired:")
    for line in changed:
        print("  - " + line)
    print("backup: %s" % backup)
    print("rollback: Copy-Item \"%s\" \"%s\" -Force" % (backup, fleetd.state_path()))
    if refusals and changed:
        print("partial repair: %d request(s) were refused; state.json only carries "
              "the accepted ones" % len(refusals), file=sys.stderr)
    return 1 if (authority_warnings or refusals) else 0


if __name__ == "__main__":
    raise SystemExit(main())
