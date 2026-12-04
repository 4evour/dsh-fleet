#!/usr/bin/env python3
"""Keep tools/targets.json in sync with state.json task cards.

Why: `fleetd send <alias>` resolves through `tools/targets.json`, while task
cards (and their worker session ids) live in `state.json`. The two were
maintained by hand and drifted (2026-11-26: targets had 3 aliases, state had 4
cards, `fleetd send t11` failed with "unknown target").

Rule: one alias per task card whose worker session directory exists; alias is the
lowercase task id (t02, t11). Aliases for cards without a worker are dropped
(send would fail anyway). Everything is reversible: a timestamped backup is
written next to the file and the old content is printed.

Usage:
    python tools/fleet_targets_sync.py              # dry-run: show the diff
    python tools/fleet_targets_sync.py --apply      # write targets.json (with backup)
"""
import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleetd  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TARGETS = fleetd.TARGETS_FILE


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise SystemExit("invalid JSON in %s: %s" % (path, error))


def desired_targets(existing=None):
    state = json.load(open(fleetd.state_path(), encoding="utf-8"))
    commander = state.get("commanderSessionId")
    wanted = {}
    skipped = []
    for task in state.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        worker = str(task.get("workerSessionId") or "")
        if tid == "" or worker == "":
            skipped.append((tid, "no worker"))
            continue
        if not fleetd.valid_worker(worker, commander=commander):
            skipped.append((tid, "worker missing: %s" % worker))
            continue
        wanted[tid.lower()] = worker
    # Preserve non-task routing aliases (lead/commander/...): rebuilding from
    # cards alone would silently drop the commander route.
    for alias, session_id in (existing or {}).items():
        alias = str(alias)
        if alias in ("lead", "commander"):
            continue
        if not re.match(r"^t\d+$", alias):
            wanted.setdefault(alias, session_id)
    # Routing aliases are derived from state.commanderSessionId and MUST
    # overwrite a stale value carried by targets.json.
    if isinstance(commander, str) and commander.strip():
        wanted["lead"] = commander.strip()
        wanted["commander"] = commander.strip()
    return dict(sorted(wanted.items())), skipped


def show_diff(current, wanted):
    print("targets file: %s" % TARGETS)
    for alias in sorted(set(current) | set(wanted)):
        old = current.get(alias)
        new = wanted.get(alias)
        if old == new:
            continue
        if old is None:
            print("  + add    %-6s -> %s" % (alias, new))
        elif new is None:
            print("  - drop   %-6s (was %s)" % (alias, old))
        else:
            print("  ~ change %-6s %s -> %s" % (alias, old, new))
    if current == wanted:
        print("  (up to date)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="sync targets.json with state.json task cards")
    parser.add_argument("--apply", action="store_true", help="write targets.json (default: dry-run)")
    args = parser.parse_args(argv)

    current = load(TARGETS)
    wanted, skipped = desired_targets(current)
    show_diff(current, wanted)
    for tid, reason in skipped:
        print("  skip %-6s %s" % (tid or "?", reason))
    if not args.apply or current == wanted:
        return 0
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = None
    with fleetd.file_lock(TARGETS + ".lock", timeout=10.0):
        current = load(TARGETS)
        wanted, _skipped = desired_targets(current)
        if os.path.exists(TARGETS):
            backup = TARGETS + ".bak-" + stamp
            shutil.copyfile(TARGETS, backup)
        else:
            os.makedirs(os.path.dirname(TARGETS) or ".", exist_ok=True)
        with open(TARGETS, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(wanted, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print("wrote %s (%d aliases); backup %s" % (TARGETS, len(wanted), backup or "(none: new file)"))
    if backup:
        print("rollback: Copy-Item \"%s\" \"%s\" -Force" % (backup, TARGETS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
