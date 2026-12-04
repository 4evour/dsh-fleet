#!/usr/bin/env python3
"""Read-only supervisor check for the DSH Fleet report sidecar.

The sidebar is only as fresh as `fleetd.py parse-reports --watch`. Two failure
modes were observed on 2026-11-26 and neither was visible anywhere the user
looks:

  1. duplicate sidecars - `sidecar-watchdog.py` ran its pid lookup through
     `powershell -Command Get-CimInstance`, that call timed out after 30 s, the
     watchdog read the timeout as "no sidecar", and started a second one. Two
     watchers then raced on `parse-offsets.json` (`WinError 5` rename failures),
     doubled the log stream and each burnt ~40 min CPU per 14 h.
  2. a leftover ad-hoc watcher (a `%TEMP%\\fleet_watch*.py` script) reading every
     session log forever.

Identity (N3 review round 3, 2026-11-28): this tool reads the sidecar-written
`heartbeat.json` / pidfiles through `fleet_identity`. It never enumerates the
process table and never matches command lines. A heartbeat-less sidecar is
`unverified` when this home still shows evidence of it; it is never reported as
down on a guess.

This tool never starts, stops or restarts anything. It reports the state and
prints the exact command a human can run. `--json` for automation.

Usage
    python tools/fleet_sidecar_guard.py
    python tools/fleet_sidecar_guard.py --json
    python tools/fleet_sidecar_guard.py --max-age-seconds 90

Exit codes
    0  exactly one sidecar, fresh heartbeat
    1  sidecar down / duplicated / stalled
    2  could not verify (identity file unreadable or ambiguous)
"""
import argparse
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleetd  # noqa: E402
import fleet_identity  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
FLEET_PY = os.path.join(HERE, "fleetd.py")
WATCHDOG_PY = os.path.join(HERE, "sidecar-watchdog.py")
WATCH_ALIAS = "parse-reports"
WATCH_OUT = os.path.join(fleetd.HOME, "fleetd-watch.out.log")
WATCH_ERR = os.path.join(fleetd.HOME, "fleetd-watch.err.log")
WATCHDOG_LOG = os.path.join(fleetd.HOME, "sidecar-watchdog.log")
PARSE_LOCK = os.path.join(fleetd.HOME, "parse.lock")
STATE_LOCK = os.path.join(fleetd.HOME, "state.lock")

START_SIDECAR = ('python "%s" parse-reports --watch' % FLEET_PY)
START_WATCHDOG = ('python "%s"' % WATCHDOG_PY)


def read_text_lossy(path):
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return ""
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def lock_holder(path):
    text = read_text_lossy(path).strip()
    return text.splitlines()[0] if text else ""


def last_cycle_line(path):
    lines = [line.strip() for line in read_text_lossy(path).splitlines() if line.strip()]
    return lines[-1] if lines else ""


def watchdog_false_restarts():
    lines = [line.strip() for line in read_text_lossy(WATCHDOG_LOG).splitlines() if line.strip()]
    hits = []
    for index in range(len(lines) - 1):
        if "pid lookup failed" in lines[index] and "sidecar missing, restarted" in lines[index + 1]:
            hits.append((lines[index], lines[index + 1]))
    return hits


def _sidecar_entry(entry):
    payload = fleet_identity.read_heartbeat(fleetd.HOME)
    return {
        "pid": entry.get("pid"),
        "startedAt": (payload or {}).get("createdAt") or "",
        "source": entry.get("source"),
        "state": entry.get("state"),
        "ageSeconds": entry.get("ageSeconds"),
        "detail": entry.get("detail"),
    }


def collect(max_age_seconds):
    status = fleet_identity.collect_status(fleetd.HOME, HERE)
    watcher = status["watcher"]
    payload = fleet_identity.read_heartbeat(fleetd.HOME)
    report = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "home": fleetd.HOME,
        "verdict": "unverified",
        "sidecars": [],
        "watchdog": None,
        "watchdogs": [],
        "strayWatchers": [],
        "lastCycleAgeSeconds": watcher.get("ageSeconds"),
        "lastCycle": last_cycle_line(WATCH_OUT),
        "heartbeat": {
            "state": watcher["state"],
            "detail": watcher["detail"],
            "ageSeconds": watcher.get("ageSeconds"),
            "pid": watcher.get("pid"),
        },
        "locks": {"parse": lock_holder(PARSE_LOCK), "state": lock_holder(STATE_LOCK)},
        "watchErrors": [line.strip() for line in read_text_lossy(WATCH_ERR).splitlines() if line.strip()],
        "watchdogFalseRestarts": [],
        "identity": {
            "source": watcher.get("source"),
            "path": watcher.get("path"),
            "lock": watcher.get("lock"),
        },
        "notes": [],
    }
    if watcher["state"] in ("ok", "stale"):
        report["sidecars"].append(_sidecar_entry(watcher))
        last = (payload or {}).get("last")
        if isinstance(last, dict) and isinstance(last.get("summary"), str) and last["summary"]:
            report["lastCycle"] = last["summary"]
    elif watcher["state"] == "unverified":
        report["notes"].append("watcher identity unverified: %s" % watcher["detail"])
    elif watcher["state"] in ("mismatch", "invalid"):
        report["notes"].append("heartbeat ignored: %s" % watcher["detail"])

    watchdog = status["watchdog"]
    if watchdog["state"] in ("ok", "stale"):
        entry = {"pid": watchdog.get("pid"), "startedAt": "", "source": "pidfile",
                 "state": watchdog["state"]}
        report["watchdogs"].append(entry)
        report["watchdog"] = entry
    elif watchdog["state"] == "unverified":
        report["notes"].append("watchdog identity unverified: %s" % watchdog["detail"])

    report["watchdogFalseRestarts"] = watchdog_false_restarts()

    # A heartbeat and a watch lock that name different live PIDs means two
    # watchers: the lock owner and the heartbeat writer. This is the one
    # duplicate signal available without the process table.
    lock = watcher.get("lock") or {}
    if (watcher["state"] in ("ok", "stale") and lock.get("held") and lock.get("pid")
            and watcher.get("pid") and int(lock["pid"]) != int(watcher["pid"])):
        report["notes"].append(
            "watcher heartbeat pid=%s differs from watch lock holder pid=%s (two watchers?)"
            % (watcher["pid"], lock["pid"]))
        report["duplicatePids"] = [watcher["pid"], lock["pid"]]

    count = len(report["sidecars"])
    age = report["lastCycleAgeSeconds"]
    if watcher["state"] == "unverified":
        report["verdict"] = "unverified"
    elif watcher["state"] in ("mismatch", "invalid"):
        report["verdict"] = "unverified"
    elif count == 0:
        report["verdict"] = "down"
    elif "duplicatePids" in report:
        report["verdict"] = "duplicates"
    elif watcher["state"] == "stale" or age is None or age > max_age_seconds:
        report["verdict"] = "stalled"
    else:
        report["verdict"] = "ok"
    return report


def render(report, max_age_seconds):
    print("fleet sidecar guard  %s" % report["generatedAt"])
    print("  home      %s" % report["home"])
    print("  sidecars  %d" % len(report["sidecars"]))
    for item in report["sidecars"]:
        print("            pid=%s started=%s" % (item["pid"], item["startedAt"]))
    print("  watchdog  %s" % ("pid=%s" % report["watchdog"]["pid"]
                              if report["watchdog"] else "NOT RUNNING"))
    print("  last cycle %s" % (report["lastCycle"] or "(no log)"))
    print("  cycle age  %s" % ("unknown" if report["lastCycleAgeSeconds"] is None
                               else "%.0f s" % report["lastCycleAgeSeconds"]))
    for key, value in report["locks"].items():
        if value:
            print("  %-9s lock holder: %s" % (key, value))
    for line in report["watchErrors"][-2:]:
        print("  watch err %s" % line)
    for first, second in report["watchdogFalseRestarts"][-2:]:
        print("  watchdog  FALSE RESTART: %s" % first)
        print("            %s" % second)
    for note in report["notes"]:
        print("  note      %s" % note)

    verdict = report["verdict"]
    print("")
    if verdict == "ok":
        print("verdict: OK - exactly one fresh sidecar; task cards receive updates.")
        return 0
    if verdict == "down":
        print("verdict: DOWN - no watcher identity (heartbeat/lock/log) in %s; cards will not update." % report["home"])
        print("         start it:  %s" % START_SIDECAR)
        print("         or run the watchdog once:  %s" % START_WATCHDOG)
        print("         (this tool does not start processes; run the command yourself)")
        return 1
    if verdict == "duplicates":
        print("verdict: DUPLICATES - heartbeat pid and watch lock holder differ; two watchers race on the same files.")
        print("         stop the newer pid yourself, then run the guard again.")
        return 1
    if verdict == "stalled":
        print("verdict: STALLED - heartbeat has not advanced for more than %d s (interval is 3 s)."
              % max_age_seconds)
        print("         the watchdog will NOT start a second watcher while pid=%s is alive."
              % (report["sidecars"][0]["pid"] if report["sidecars"] else "?"))
        print("         inspect heartbeat.json, then stop that pid yourself; the next cycle recovers.")
        print("         (manual restart command: %s)" % START_SIDECAR)
        return 1
    print("verdict: UNVERIFIED - sidecar identity is missing or ambiguous; do not restart on a guess.")
    print("         restart the sidecars once after an upgrade: %s" % START_SIDECAR)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="read-only DSH Fleet sidecar health check")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--max-age-seconds", type=float, default=60.0,
                        help="flag the sidecar as stalled when its heartbeat is older than this (default 60)")
    args = parser.parse_args(argv)

    report = collect(args.max_age_seconds)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        render(report, args.max_age_seconds)
    return {"ok": 0, "down": 1, "duplicates": 1, "stalled": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
