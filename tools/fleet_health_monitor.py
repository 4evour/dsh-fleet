#!/usr/bin/env python3
"""Long-running Fleet health monitor (read-only).

Every interval it re-runs the two audit tools and appends one JSON line; only
anomalies / changes are written to the alert log, so the file stays scannable.

Checks per cycle:
  * `fleet_state_lint.py --json`  -> P0/P1 findings (state/offsets/targets/logs)
  * `fleet_sidecar_guard.py --json` -> sidecar verdict (ok/down/duplicates/stalled)
  * task signature changes (cards appearing/disappearing/status flips)
  * relay dead-letter count growth
  * watch log growth over --rotate-mb (log has no rotation)

Pidfile lifecycle (N3 review round 3, 2026-11-28):
  * a resident monitor writes `<FLEET_HOME>/health-monitor.pid` as JSON with
    kind/home/sid/pid/creation time/command fingerprint, refreshes it each
    cycle, and removes it on a normal exit; it also holds the per-home lifetime
    lock `<FLEET_HOME>/health-monitor.lock`, so a second monitor cannot start;
  * identity is the file alone: no process enumeration, no command-line match;
  * `--once` never writes or overwrites the pidfile; it only removes a dead one;
  * a legacy numeric pidfile is `unverified` while its PID is alive (restart
    once manually); `--stop` refuses to kill it and exits non-zero;
  * `--stop` kills only a pid whose JSON identity (pid + creation time + sid +
    home + script) matches, then removes the file.

Usage:
    python tools/fleet_health_monitor.py                  # foreground loop
    python tools/fleet_health_monitor.py --once           # one cycle then exit
    python tools/fleet_health_monitor.py --stop           # verified stop of the pidfile owner
    python tools/fleet_health_monitor.py --interval 90 --rotate-mb 20

Environment overrides (tests / side-by-side verification):
    FLEET_HOME        sidecar home (heartbeat/log/relay files)
    FLEET_AUDIT_DIR   override the audit output dir (default <repo>/state/ux-audit)
"""
import argparse
import json
import os
import signal
import sys
import time
from datetime import datetime

# tools/winspawn.py is the vendored hidden-window launcher (no external path).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from winspawn import run_hidden  # noqa: E402
import fleet_identity  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MONITOR_SCRIPT = os.path.abspath(__file__)
MONITOR_ALIAS = "health-monitor"
STATE_DIR = os.environ.get("FLEET_AUDIT_DIR") or os.path.join(os.path.dirname(HERE), "state", "ux-audit")
JSONL = os.path.join(STATE_DIR, "health-monitor.jsonl")
ALERTS = os.path.join(STATE_DIR, "health-alerts.log")
HOME = os.environ.get("FLEET_HOME") or os.path.join(
    os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh"), "fleetcord")
PIDFILE = fleet_identity.pidfile_path(HOME, MONITOR_ALIAS)
LEGACY_PIDFILE = os.path.join(STATE_DIR, "health-monitor.pid")
MONITOR_LOCK = fleet_identity.lock_path(HOME, MONITOR_ALIAS)
WATCH_OUT = os.path.join(HOME, "fleetd-watch.out.log")
RELAY_DEAD = os.path.join(HOME, "relay-dead.jsonl")
_PIDFILE_NO_STALENESS = None

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run_json(script, extra=()):
    try:
        result = run_hidden([sys.executable, os.path.join(HERE, script), *extra],
                            capture_output=True, text=True, encoding="utf-8", timeout=180)
    except Exception as error:
        return None, "spawn failed: %s" % error
    text = (result.stdout or "").strip()
    if text.startswith("{"):
        try:
            return json.loads(text), None
        except ValueError:
            pass
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line), None
            except ValueError:
                continue
    return None, "no JSON in output (exit %s)" % result.returncode


def dead_count():
    count = 0
    try:
        with open(RELAY_DEAD, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.strip():
                    count += 1
    except OSError:
        pass
    return count


def file_mb(path):
    try:
        return os.path.getsize(path) / (1024 * 1024)
    except OSError:
        return 0.0


def append(path, line):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def task_signature(lint):
    return ",".join(sorted("%s=%s" % (task.get("id"), task.get("status"))
                           for task in (lint or {}).get("tasks", []) if isinstance(task, dict)))


def cycle(prev, rotate_mb):
    started = time.time()
    lint, lint_err = run_json("fleet_state_lint.py", ["--json"])
    guard, guard_err = run_json("fleet_sidecar_guard.py", ["--json"])
    record = {
        "at": now(),
        "durationMs": int((time.time() - started) * 1000),
        "lint": None if lint is None else {
            "findings": [{k: f.get(k) for k in ("severity", "code", "message")} for f in lint.get("findings", [])],
            "unverified": lint.get("unverified", []),
        },
        "guard": None if guard is None else {k: guard.get(k) for k in ("verdict", "sidecars", "lastCycleAgeSeconds")},
        "relayDead": dead_count(),
        "watchLogMb": round(file_mb(WATCH_OUT), 1),
        "errors": [e for e in (lint_err, guard_err) if e],
    }
    alerts = []
    if lint is None:
        alerts.append("ALERT lint unavailable: %s" % lint_err)
    else:
        for finding in lint.get("findings", []):
            if finding.get("severity") in ("P0", "P1"):
                alerts.append("%s %s: %s" % (finding.get("severity"), finding.get("code"), finding.get("message")))
    if guard is None:
        alerts.append("ALERT guard unavailable: %s" % guard_err)
    elif guard.get("verdict") not in ("ok", None):
        alerts.append("ALERT sidecar verdict=%s sidecars=%s" % (guard.get("verdict"), len(guard.get("sidecars") or [])))
    signature = task_signature(lint)
    record["taskSignature"] = signature
    if prev.get("taskSignature") not in (None, signature):
        alerts.append("CHANGE task cards: %s -> %s" % (prev["taskSignature"], signature))
    if prev.get("relayDead") is not None and record["relayDead"] > prev["relayDead"]:
        alerts.append("ALERT relay dead letters %d -> %d" % (prev["relayDead"], record["relayDead"]))
    if record["watchLogMb"] > rotate_mb and prev.get("watchLogMb", 0) <= rotate_mb:
        alerts.append("WARN watch log %.1f MB > %.0f MB: rotate at the next sidecar restart window"
                      % (record["watchLogMb"], rotate_mb))
    record["alerts"] = alerts
    append(JSONL, json.dumps(record, ensure_ascii=False))
    for alert in alerts:
        append(ALERTS, "%s %s" % (record["at"], alert))
    summary = "%s lint=%s guard=%s relayDead=%d watch=%.1fMB alerts=%d" % (
        record["at"],
        "n/a" if lint is None else "%d" % len(lint.get("findings", [])),
        "n/a" if guard is None else guard.get("verdict"),
        record["relayDead"], record["watchLogMb"], len(alerts))
    print(summary, flush=True)
    return record


# ---------------------------------------------------------------------------
# Pidfile: identity, lifecycle, verified stop
# ---------------------------------------------------------------------------

def read_pidfile():
    """Payload dict; {"legacy": True, "pid": N} for an old numeric pidfile."""
    return fleet_identity.read_identity_file(PIDFILE)


def _same_file(left, right):
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def legacy_pidfile_status():
    """(state, detail, pid) for the pre-migration audit-dir pidfile.

    A bare numeric PID (or an old-schema JSON payload) has no identity, so a
    live PID there is `legacy-live` (unverified): the new monitor refuses to
    start a second one and asks for one manual restart. A dead PID is stale and
    is removed by the caller.
    """
    if _same_file(LEGACY_PIDFILE, PIDFILE) or not os.path.exists(LEGACY_PIDFILE):
        return ("missing", "no legacy pidfile: %s" % LEGACY_PIDFILE, None)
    payload = fleet_identity.read_identity_file(LEGACY_PIDFILE)
    if not isinstance(payload, dict):
        return ("invalid", "legacy pidfile is unreadable", None)
    try:
        pid = int(payload.get("pid"))
    except (TypeError, ValueError):
        return ("invalid", "legacy pidfile has no numeric pid", None)
    if fleet_identity.pid_alive(pid):
        return ("legacy-live",
                "legacy monitor pidfile pid=%s has no identity information" % pid, pid)
    return ("stale", "legacy monitor pidfile pid=%s is not running" % pid, pid)


def _remove_legacy_pidfile():
    if _same_file(LEGACY_PIDFILE, PIDFILE):
        return
    try:
        os.unlink(LEGACY_PIDFILE)
    except OSError:
        pass


def pidfile_status(payload):
    """(state, detail, pid) for a pidfile payload.

    states: missing / ours / stale / stopped / legacy-live / foreign / unverified / invalid
    """
    if payload is None:
        return ("missing", "no pidfile: %s" % PIDFILE, None)
    if payload.get("legacy"):
        pid = payload.get("pid")
        if not fleet_identity.pid_alive(pid):
            return ("stale", "legacy pidfile pid=%s is not running" % pid, pid)
        # A bare PID has no identity information at all. Do not adopt it: the
        # PID may be reused by any unrelated process (the round-2 decoy bug).
        return ("legacy-live",
                "legacy numeric pidfile pid=%s has no identity information" % pid, pid)
    if payload.get("invalid"):
        return ("invalid", "pidfile is not JSON: %r" % payload.get("raw", ""), None)
    state, detail, _age, pid = fleet_identity.validate_identity(
        payload, MONITOR_ALIAS, HOME, MONITOR_SCRIPT, _PIDFILE_NO_STALENESS)
    if state == "dead":
        return ("stale", detail, pid)
    if state == "stopped":
        return ("stopped", detail, pid)
    if state != "ok":
        # A mismatched/invalid payload may still point at a live process. Never
        # replace/remove it on a guess: treat it as foreign and refuse.
        try:
            live_pid = int(payload.get("pid"))
        except (TypeError, ValueError):
            live_pid = None
        if live_pid is not None and fleet_identity.pid_alive(live_pid):
            return ("foreign", detail, live_pid)
        return (state, detail, pid)
    return ("ours", detail, pid)


def _remove_pidfile():
    try:
        os.unlink(PIDFILE)
        return True
    except OSError:
        return False


def _new_pidfile(interval, cycle_number=0):
    payload = fleet_identity.build_identity(
        MONITOR_ALIAS, "monitor", HOME, MONITOR_SCRIPT, pid=os.getpid(),
        cycle=cycle_number, interval_seconds=interval, state="running",
    )
    fleet_identity.write_json_atomic(PIDFILE, payload)
    return payload


def claim_pidfile(interval):
    """Write our pidfile, refusing to replace any live identity we cannot prove.

    The caller already holds the per-home lifetime lock, so no other *new*
    monitor can be in this window. An old monitor (pre-identity, or from the
    previous schema) may still be alive without the lock; its pidfile is
    unverified and we refuse instead of overwriting it.
    """
    existing = read_pidfile()
    state, detail, pid = pidfile_status(existing)
    if state in ("ours", "legacy-live", "foreign", "unverified", "invalid"):
        print("health monitor already running (pid=%s): %s" % (pid, detail), flush=True)
        print("restart once manually if that PID is not a monitor (unverified identity)", flush=True)
        return None
    legacy_state, legacy_detail, legacy_pid = legacy_pidfile_status()
    if legacy_state == "legacy-live":
        print("health monitor may already be running (pid=%s): %s" % (legacy_pid, legacy_detail), flush=True)
        print("refusing to start a second monitor; restart the old one once manually", flush=True)
        return None
    if legacy_state in ("stale", "invalid"):
        _remove_legacy_pidfile()
        print("removed stale legacy pidfile (%s)" % legacy_detail, flush=True)
    if existing is not None:
        # stale / stopped: the documented self-heal path
        _remove_pidfile()
        print("removed stale pidfile (%s)" % detail, flush=True)
    return _new_pidfile(interval)


def heal_pidfile():
    """`--once` must not create or overwrite a pidfile, but may clean a dead one."""
    existing = read_pidfile()
    if existing is None:
        legacy_state, legacy_detail, _legacy_pid = legacy_pidfile_status()
        if legacy_state == "legacy-live":
            print("left legacy pidfile alone (%s)" % legacy_detail, flush=True)
        elif legacy_state in ("stale", "invalid"):
            _remove_legacy_pidfile()
            print("removed stale legacy pidfile (%s)" % legacy_detail, flush=True)
        return
    state, detail, _pid = pidfile_status(existing)
    if state in ("stale", "stopped"):
        _remove_pidfile()
        print("removed stale pidfile (%s)" % detail, flush=True)
    elif state in ("ours", "legacy-live", "foreign", "unverified", "invalid"):
        print("left existing pidfile alone (%s)" % detail, flush=True)


def touch_pidfile(payload, cycle_number):
    if not isinstance(payload, dict):
        return
    updated = dict(payload)
    now = time.time()
    updated["lastBeatAtEpoch"] = round(now, 3)
    updated["lastBeatAt"] = fleet_identity.iso_utc(now)
    updated["cycle"] = int(cycle_number)
    try:
        fleet_identity.write_json_atomic(PIDFILE, updated)
    except OSError:
        pass


def release_pidfile():
    """Remove the pidfile only when it still describes this process."""
    existing = read_pidfile()
    if isinstance(existing, dict) and existing.get("pid") == os.getpid() \
            and existing.get("alias") == MONITOR_ALIAS:
        _remove_pidfile()


def stop():
    payload = read_pidfile()
    if payload is None:
        legacy_state, legacy_detail, legacy_pid = legacy_pidfile_status()
        if legacy_state == "legacy-live":
            print("refusing to kill pid=%s: %s" % (legacy_pid, legacy_detail))
            return 1
        if legacy_state in ("stale", "invalid"):
            _remove_legacy_pidfile()
            print("already stopped (%s); stale legacy pidfile removed" % legacy_detail)
            return 0
        print("no pidfile: %s" % PIDFILE)
        return 1
    if payload.get("legacy"):
        pid = payload.get("pid")
        if not fleet_identity.pid_alive(pid):
            _remove_pidfile()
            print("already stopped (legacy pidfile pid=%s is not running); stale pidfile removed" % pid)
            return 0
        print("refusing to kill pid=%s: legacy numeric pidfile has no verifiable identity" % pid)
        return 1
    state, detail, pid = pidfile_status(payload)
    if state in ("stale", "stopped"):
        _remove_pidfile()
        print("already stopped (%s); stale pidfile removed" % detail)
        return 0
    if state in ("legacy-live", "foreign", "unverified", "invalid", "mismatch"):
        print("refusing to kill pid=%s: %s" % (pid, detail))
        return 1
    if state != "ours":
        print("refusing to kill pid=%s: %s" % (pid, detail))
        return 1
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as error:
        print("cannot stop pid %d: %s" % (pid, error))
        return 1
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and fleet_identity.pid_alive(pid):
        time.sleep(0.1)
    if fleet_identity.pid_alive(pid):
        print("pid %d did not exit within 5 s" % pid)
        return 1
    existing = read_pidfile()
    if isinstance(existing, dict) and existing.get("pid") == pid:
        _remove_pidfile()
    print("stopped verified pid %d (%s)" % (pid, detail))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="long-running read-only fleet health monitor")
    parser.add_argument("--interval", type=float, default=90.0, help="seconds between cycles (default 90)")
    parser.add_argument("--rotate-mb", type=float, default=20.0, help="warn when the watch log exceeds this size")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit (never writes a pidfile)")
    parser.add_argument("--stop", action="store_true", help="stop the verified pidfile owner")
    args = parser.parse_args(argv)
    if args.stop:
        return stop()

    os.makedirs(STATE_DIR, exist_ok=True)
    if args.once:
        heal_pidfile()
        prev = {}
        try:
            cycle(prev, args.rotate_mb)
        except Exception as error:  # keep the old one-shot contract: report and exit 0
            append(ALERTS, "%s MONITOR ERROR %r" % (now(), error))
            print("%s monitor error: %r" % (now(), error), flush=True)
        return 0

    payload = None
    lock = fleet_identity.acquire_lifetime_lock(MONITOR_LOCK)
    if lock is None:
        existing = read_pidfile()
        _state, _detail, pid = pidfile_status(existing)
        print("health monitor already running (pid=%s): another monitor owns %s"
              % (pid, MONITOR_LOCK), flush=True)
        return 2
    try:
        payload = claim_pidfile(args.interval)
        if payload is None:
            return 2
        print("%s monitor started pid=%d interval=%.0fs" % (now(), os.getpid(), args.interval), flush=True)
        prev = {}
        cycle_number = 0
        while True:
            cycle_number += 1
            try:
                prev = cycle(prev, args.rotate_mb)
            except Exception as error:  # keep the monitor alive across one bad cycle
                append(ALERTS, "%s MONITOR ERROR %r" % (now(), error))
                print("%s monitor error: %r" % (now(), error), flush=True)
            touch_pidfile(payload, cycle_number)
            time.sleep(max(15.0, args.interval))
    except KeyboardInterrupt:
        print("%s monitor stopped" % now(), flush=True)
        return 0
    finally:
        release_pidfile()
        fleet_identity.release_lifetime_lock(lock)


if __name__ == "__main__":
    raise SystemExit(main())
