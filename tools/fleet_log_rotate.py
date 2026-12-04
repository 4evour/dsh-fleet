#!/usr/bin/env python3
"""Rotate the Fleet sidecar / watchdog logs, keeping a tail copy.

The sidecar writes `fleetd-watch.out.log` every ~3 s and never rotates (1.5 MB
in one day of debugging, plus a permanent 206 B error line from the duplicated
watcher). A long-running monitor must not let that grow unbounded.

How it rotates (safe with a live writer):
  * copy the last `--tail-lines` lines to `<file>.1` (previous `.1` -> `.2`),
  * truncate the original in place.

Python opens the sidecar log in append mode (`open(..., 'ab')`), and Windows
appends at end-of-file for each write, so truncation is picked up by the next
cycle; the running process keeps its handle. Verify after applying: the log
should grow again from a small size on the next cycles.

Usage:
    python tools/fleet_log_rotate.py                 # report sizes only
    python tools/fleet_log_rotate.py --apply         # rotate files over --max-mb
    python tools/fleet_log_rotate.py --apply --force # rotate every managed log
    python tools/fleet_log_rotate.py --apply --only err   # just the error log
"""
import argparse
import os
import shutil
import sys
from datetime import datetime

HOME = os.environ.get("FLEET_HOME") or os.path.join(
    os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh"), "fleetcord")
STATE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "ux-audit")

MANAGED = {
    "out": os.path.join(HOME, "fleetd-watch.out.log"),
    "err": os.path.join(HOME, "fleetd-watch.err.log"),
    "watchdog": os.path.join(HOME, "sidecar-watchdog.log"),
    "monitor": os.path.join(STATE_DIR, "health-monitor.out.log"),
    "monitorErr": os.path.join(STATE_DIR, "health-monitor.err.log"),
}

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def size_mb(path):
    try:
        return os.path.getsize(path) / (1024 * 1024)
    except OSError:
        return 0.0


def tail_lines(path, count):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    return lines[-count:]


def rotate(path, tail_count):
    if not os.path.exists(path):
        return "missing"
    first = path + ".1"
    second = path + ".2"
    if os.path.exists(first):
        shutil.copyfile(first, second)
    with open(first, "w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(tail_lines(path, tail_count))
    with open(path, "w", encoding="utf-8") as handle:   # truncate in place
        handle.truncate(0)
    return "rotated %s (tail -> %s.1)" % (path, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="rotate fleet sidecar logs with a tail copy")
    parser.add_argument("--apply", action="store_true", help="perform rotation (default: report)")
    parser.add_argument("--max-mb", type=float, default=5.0, help="rotate logs larger than this (default 5)")
    parser.add_argument("--force", action="store_true", help="rotate every managed log regardless of size")
    parser.add_argument("--only", choices=sorted(MANAGED), help="rotate only this log")
    parser.add_argument("--tail-lines", type=int, default=4000)
    args = parser.parse_args(argv)

    targets = {k: v for k, v in MANAGED.items() if args.only in (None, k)}
    print("fleet log rotation  %s" % datetime.now().astimezone().isoformat(timespec="seconds"))
    for name, path in sorted(targets.items()):
        size = size_mb(path)
        todo = args.force or size > args.max_mb
        print("  %-11s %6.2f MB  %s  %s" % (name, size, "rotate" if todo else "keep", path))
        if args.apply and todo:
            print("    -> " + rotate(path, args.tail_lines))
    if not args.apply:
        print("\n(dry-run) re-run with --apply to rotate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
