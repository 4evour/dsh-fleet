#!/usr/bin/env python3
"""Read-only consistency audit for the local DSH Fleet sidecar.

Why this exists (2026-11-26 UX audit, `docs/fleet-ux-audit-20261126.md`):
the sidebar task cards are produced by a sidecar process that upserts
`**汇报 · Txx …**` blocks into `~/.dsh/fleetcord/state.json`, while the plugin
serves that file and `tools/targets.json` supplies send aliases. The three
stores drift silently: hidden session ids stop matching, worker sessions get
deleted, duplicates appear, offsets fall behind. None of it raises an error
anywhere the user can see.

This tool only READS. It never writes state.json, never touches sessions and
never starts/stops a process.

Usage
    python tools/fleet_state_lint.py                 # human table
    python tools/fleet_state_lint.py --json          # machine output
    python tools/fleet_state_lint.py --stale-hours 6 # status-age threshold

Environment overrides (tests / side-by-side verification)
    FLEET_HOME / DSH_HOME   fleet state + session roots (see fleetd)
    FLEET_TARGETS           alias table path (default tools/targets.json)

Exit codes
    0  no findings (P2 informational items may still be printed)
    1  at least one P0/P1 finding
    2  a critical check could not run (sidecar identity unverified, state unreadable)
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone

# Windows consoles default to the OEM/GBK code page; state titles and sidecar
# error logs are UTF-8/GBK mixed, so force UTF-8 out and never crash on bytes.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleetd  # noqa: E402  (constants + session helpers live here)
import fleet_identity  # noqa: E402

TARGETS_FILE = os.environ.get("FLEET_TARGETS") or fleetd.TARGETS_FILE
HERE = os.path.dirname(os.path.abspath(__file__))
WATCH_OUT = os.path.join(fleetd.HOME, "fleetd-watch.out.log")
WATCH_ERR = os.path.join(fleetd.HOME, "fleetd-watch.err.log")
WATCHDOG_LOG = os.path.join(fleetd.HOME, "sidecar-watchdog.log")
RELAY_DEAD = os.path.join(fleetd.HOME, "relay-dead.jsonl")


def check_sidecar_identity(report):
    """Liveness from the sidecar-written identity files only (no process table)."""
    status = fleet_identity.collect_status(fleetd.HOME, HERE)
    watcher = status["watcher"]
    watchdog = status["watchdog"]
    state = watcher["state"]
    if state in ("ok", "stale"):
        lock = watcher.get("lock") or {}
        if (lock.get("held") and lock.get("pid") and watcher.get("pid")
                and int(lock["pid"]) != int(watcher["pid"])):
            report.add("P0", "sidecar-duplicates",
                       "watcher heartbeat pid=%s and watch lock holder pid=%s disagree: two watchers race"
                       % (watcher["pid"], lock["pid"]),
                       "heartbeat=%s" % watcher["path"])
        if state == "stale" or (watcher.get("ageSeconds") is not None
                                and watcher["ageSeconds"] > 60):
            report.add("P1", "sidecar-stalled",
                       "watcher heartbeat has not advanced for %.0f s (interval is 3 s)"
                       % (watcher.get("ageSeconds") or 0),
                       watcher["detail"])
    elif state == "unverified":
        report.unknown("sidecar-identity",
                       "watcher identity unverified: %s" % watcher["detail"])
    else:
        report.add("P0", "sidecar-down",
                   "no watcher identity (heartbeat/lock/log): task cards receive no updates",
                   watcher["detail"])
    watchdog_state = watchdog["state"]
    if watchdog_state in ("ok", "stale"):
        pass
    elif watchdog_state == "unverified":
        report.unknown("watchdog-identity",
                       "watchdog identity unverified: %s" % watchdog["detail"])
    else:
        report.add("P1", "watchdog-missing",
                   "`sidecar-watchdog.py` is not running: a dead sidecar will not come back by itself",
                   watchdog["detail"])
    # Watchdog false-positive evidence: pid lookup timeout immediately before a restart.
    watchdog_log = read_text_lossy(WATCHDOG_LOG)
    lines = [line.strip() for line in watchdog_log.splitlines() if line.strip()]
    false_positive = [
        (i, lines[i], lines[i + 1]) for i in range(len(lines) - 1)
        if "pid lookup failed" in lines[i] and "sidecar missing, restarted" in lines[i + 1]
    ]
    for index, first, second in false_positive:
        report.add("P2", "watchdog-false-restart-history",
                   "watchdog restarted the sidecar because its own pid lookup timed out",
                   "%s | %s" % (first, second))


VALID_STATUS = {
    "queued", "dispatched", "running", "verifying", "rework",
    "needs_decision", "blocked", "passed", "failed", "paused", "cancelled",
}
ACTIVE_STATUS = {"queued", "dispatched", "running", "verifying", "rework", "paused"}
DONE_STATUS = {"passed", "failed", "cancelled"}


class Report:
    def __init__(self):
        self.findings = []
        self.unverified = []

    def add(self, sev, code, message, evidence=""):
        self.findings.append({
            "severity": sev, "code": code, "message": message, "evidence": evidence,
        })

    def unknown(self, code, message):
        self.unverified.append({"code": code, "message": message})

    @property
    def worst(self):
        order = {"P0": 0, "P1": 1, "P2": 2}
        hit = [order[f["severity"]] for f in self.findings]
        return min(hit) if hit else None


def load_json(path):
    """Read one JSON object; non-object top levels count as unreadable, not a crash."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        return None, "missing: %s" % path
    except ValueError as error:
        return None, "invalid JSON in %s: %s" % (path, error)
    if not isinstance(value, dict):
        return None, "%s is not a JSON object (top-level %s)" % (path, type(value).__name__)
    return value, None


def read_text_lossy(path):
    """Sidecar logs mix UTF-8 and GBK bytes; decode without losing the line."""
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


def session_dirs(sessions_root):
    """Every session directory name, keyed by name -> log path (or None)."""
    found = {}
    for path in glob.glob(os.path.join(sessions_root, "*", "*")):
        if not os.path.isdir(path):
            continue
        name = os.path.basename(path)
        log = os.path.join(path, "session.v4.jsonl.zstd")
        found[name] = os.path.join(path, log) if os.path.exists(log) else None
    return found


def check_offsets(report, sessions):
    data, error = load_json(fleetd.offsets_path())
    if data is None:
        report.add("P1", "offsets-unreadable", "parse-offsets.json unreadable: %s" % error)
        return []
    tracked = data.get("sessions") if isinstance(data.get("sessions"), dict) else {}
    orphans = []
    for path, record in tracked.items():
        if not isinstance(record, dict):
            report.add("P1", "offsets-record", "offsets record is not an object: %s" % path, str(record)[:120])
            continue
        if not os.path.exists(path):
            orphans.append(path)
            continue
        try:
            size = os.stat(path).st_size
        except OSError:
            continue
        recorded = record.get("size")
        if isinstance(recorded, int) and size > recorded:
            lag = size - recorded
            try:
                mtime = os.path.getmtime(path)
                idle = datetime.now().timestamp() - mtime
            except OSError:
                mtime, idle = 0.0, 0.0
            # A live session is written between cycles; a few KB of lag is the
            # normal 3 s window. Only a large, cold tail means parsing stopped.
            # The watcher only scans logs modified today, so an older idle log
            # can never catch up: report that as P2, not a repeating P1 alert.
            if lag > 65536 and idle > 120:
                today_start = datetime.combine(datetime.now().date(), datetime.min.time()).timestamp()
                if mtime >= today_start:
                    report.add("P1", "offsets-behind",
                               "session log has unparsed bytes (offset %d < size %d, %.0fs idle)"
                               % (recorded, size, idle), path)
                else:
                    report.add("P2", "offsets-behind-idle",
                               "session log has unparsed bytes but was not modified today; "
                               "the watcher scans today's logs only (offset %d < size %d)"
                               % (recorded, size), path)
        elif isinstance(recorded, int) and size < recorded:
            report.add("P2", "offsets-ahead",
                       "session log shrank under the recorded offset (rotation/truncation)",
                       "%s offset=%d size=%d" % (path, recorded, size))
    for path in orphans:
        report.add("P2", "offsets-orphan",
                   "offsets track a session log that no longer exists", path)
    return list(tracked.keys())


def check_state(report, sessions, stale_hours):
    state, error = load_json(fleetd.state_path())
    if state is None:
        report.add("P0", "state-unreadable", "state.json unreadable: %s" % error)
        return None
    if state.get("version") not in (1, 2):
        report.add("P0", "state-version", "unsupported state version: %r" % (state.get("version"),))
    tasks = state.get("tasks")
    if not isinstance(tasks, list):
        report.add("P0", "state-tasks", "state.tasks is not a list")
        tasks = []
    hidden = state.get("hiddenSessions")
    if not isinstance(hidden, list):
        report.add("P2", "state-hidden", "state.hiddenSessions is not a list")
        hidden = []

    now = datetime.now(timezone.utc)
    canonical_sessions = {fleetd.session_key(sid) for sid in sessions}
    done_count = 0
    for task in tasks:
        if not isinstance(task, dict):
            report.add("P1", "task-shape", "task entry is not an object", str(task)[:120])
            continue
        tid = task.get("id")
        if not isinstance(tid, str) or tid == "":
            report.add("P1", "task-id", "task has no id", json.dumps(task, ensure_ascii=False)[:160])
            continue
        title = task.get("title")
        if not isinstance(title, str):
            report.add("P1", "task-title", "%s has a non-string title (%s)" % (tid, type(title).__name__),
                       json.dumps(task, ensure_ascii=False)[:160])
            title = ""
        status = task.get("status")
        if not isinstance(status, str):
            report.add("P1", "task-shape", "%s has a non-string status" % tid,
                       json.dumps(task, ensure_ascii=False)[:160])
            status = ""
        worker = task.get("workerSessionId")
        if worker is None:
            worker = ""
        if not isinstance(worker, str):
            report.add("P1", "task-shape", "%s has a non-string workerSessionId" % tid,
                       json.dumps(task, ensure_ascii=False)[:160])
            worker = ""
        if status not in VALID_STATUS:
            report.add("P1", "task-status", "%s has unknown status %r" % (tid, status))
        if worker == "":
            report.add("P2", "worker-unbound",
                       "%s has no worker session (report lacked a 会话 line); click does not open a pane" % tid,
                       title[:80])
        elif fleetd.session_key(worker) not in canonical_sessions:
            report.add("P1", "worker-missing",
                       "%s worker session %s does not exist under ~/.dsh/sessions" % (tid, worker),
                       title[:80])
        if status in DONE_STATUS:
            done_count += 1
        if status in ACTIVE_STATUS and isinstance(task.get("updatedAt"), str):
            try:
                at = datetime.strptime(task["updatedAt"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            except ValueError:
                at = None
            if at is not None:
                age = (now - at).total_seconds() / 3600.0
                if age > stale_hours:
                    report.add("P2", "status-stale",
                               "%s has been `%s` for %.1f h (no lifecycle/expiry; will stay on the card)"
                               % (tid, status, age),
                               "updatedAt=%s" % task["updatedAt"])
    if done_count:
        report.add("P2", "done-not-archived",
                   "%d finished task card(s) (passed/failed) still in state; only manual × or 清空已完成 removes them"
                   % done_count,
                   "tasks=%d" % len(tasks))

    canonical = {sid[len("session-"):] if sid.startswith("session-") else sid for sid in sessions}
    for hid in hidden:
        if not isinstance(hid, str) or hid == "":
            report.add("P2", "hidden-shape", "hiddenSessions contains a non-string entry", repr(hid))
            continue
        # The client normalizes both sides of the comparison now, so a hidden id
        # matches its session directory in either `session-<uuid>` or bare form.
        key = hid[len("session-"):] if hid.startswith("session-") else hid
        if key in canonical:
            continue
        report.add("P2", "hidden-stale",
                   "hidden id has no session directory (session deleted; entry keeps growing the list)",
                   hid)
    return state


def check_targets(report, state, sessions):
    targets, error = load_json(TARGETS_FILE)
    if targets is None:
        report.add("P1", "targets-unreadable", "targets.json unreadable: %s" % error)
        return
    if not isinstance(targets, dict):
        report.add("P1", "targets-shape", "targets.json is not an object")
        return
    tasks = state.get("tasks") if isinstance(state, dict) else []
    by_id = {}
    for task in tasks or []:
        if isinstance(task, dict) and isinstance(task.get("id"), str):
            by_id[task["id"].upper()] = task
    alias_ids = set()
    canonical_sessions = {fleetd.session_key(sid) for sid in sessions}
    for alias, session_id in targets.items():
        if not isinstance(session_id, str):
            report.add("P2", "target-shape", "target %r is not a string session id" % alias)
            continue
        if alias != alias.lower():
            report.add("P2", "target-case", "target alias %r is not lowercase (lookup lowercases input)" % alias)
        if fleetd.session_key(session_id) not in canonical_sessions:
            report.add("P1", "target-missing-session",
                       "targets %s -> %s has no session directory" % (alias, session_id))
        alias_ids.add(alias.upper())
        task = by_id.get(alias.upper())
        worker = (task.get("workerSessionId") if task is not None else "") or ""
        if (isinstance(worker, str) and worker != ""
                and fleetd.session_key(worker) != fleetd.session_key(session_id)):
            report.add("P1", "target-state-drift",
                       "targets %s -> %s but state task %s binds %r"
                       % (alias, session_id, task.get("id"), worker))
    for tid, task in by_id.items():
        if tid in alias_ids:
            continue
        worker = task.get("workerSessionId") or ""
        if isinstance(worker, str) and worker != "":
            report.add("P1", "target-missing-alias",
                       "state task %s has no alias in targets.json: `fleetd send %s` fails" % (tid, tid.lower()))
        else:
            # A report-only card (no worker) has nothing to send to yet; do not
            # turn every new report card into a repeating P1 alert.
            report.add("P2", "target-unbound-no-alias",
                       "state task %s has no alias and no worker (report-only card; register/spawn to send)"
                       % tid)
    for alias in targets:
        if alias.upper() not in by_id:
            report.add("P2", "target-orphan",
                       "targets alias %s has no task card in state (send still works, but the mapping drifted)"
                       % alias)


def check_logs(report):
    # Liveness is owned by check_sidecar_identity (heartbeat identity only); this
    # function only inspects log content, never process output/staleness.
    err_text = read_text_lossy(WATCH_ERR)
    err_lines = [line.strip() for line in err_text.splitlines() if line.strip()]
    if err_lines:
        try:
            err_age = datetime.now().timestamp() - os.path.getmtime(WATCH_ERR)
        except OSError:
            err_age = 0.0
        if err_age > 21600:   # > 6 h: keep the record, stop calling it a live fault
            report.add("P2", "watch-errors-historical",
                       "sidecar error log holds %d old line(s) (last, %.1fh ago)" % (len(err_lines), err_age / 3600.0),
                       err_lines[-1][:300])
        else:
            report.add("P1", "watch-errors",
                       "sidecar error log is not empty (last line below)",
                       err_lines[-1][:300])
    # Two writers interleave into the same log line prefix: duplicate timestamps
    # prove the duplicate-process condition even after the processes are gone.
    tail = read_text_lossy(WATCH_OUT).splitlines()[-400:]
    stamps = {}
    for line in tail:
        match = re.match(r"\[([0-9]{2}:[0-9]{2}:[0-9]{2})\]", line)
        if match:
            stamps[match.group(1)] = stamps.get(match.group(1), 0) + 1
    dup = sum(1 for count in stamps.values() if count > 1)
    if dup:
        report.add("P2", "log-duplicate-stamps",
                   "%d timestamps appear twice in the last 400 cycles (two writers interleaved)" % dup)
    count = 0
    last_dead = None
    for line in read_text_lossy(RELAY_DEAD).splitlines():
        line = line.strip()
        if not line:
            continue
        count += 1
        last_dead = line
    if count:
        report.add("P2", "relay-dead-letters",
                   "%d relay message(s) expired undelivered (offline worker sessions)" % count,
                   (last_dead or "")[:240])


def render_text(report, state, sessions):
    tasks = (state or {}).get("tasks") or []
    hidden = (state or {}).get("hiddenSessions") or []
    print("fleet state lint  %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("  home      %s" % fleetd.HOME)
    print("  sessions  %d dirs" % len(sessions))
    print("  tasks     %d  hidden %d  targets-file %s" % (len(tasks), len(hidden), TARGETS_FILE))
    print("")
    if not report.findings:
        print("  no findings.")
    for item in sorted(report.findings, key=lambda f: (f["severity"], f["code"])):
        print("  [%s] %-22s %s" % (item["severity"], item["code"], item["message"]))
        if item["evidence"]:
            print("        %s" % item["evidence"])
    if report.unverified:
        print("")
        for item in report.unverified:
            print("  [unverified] %s: %s" % (item["code"], item["message"]))
    p0 = sum(1 for f in report.findings if f["severity"] == "P0")
    p1 = sum(1 for f in report.findings if f["severity"] == "P1")
    p2 = sum(1 for f in report.findings if f["severity"] == "P2")
    print("")
    print("summary: P0=%d P1=%d P2=%d unverified=%d" % (p0, p1, p2, len(report.unverified)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="read-only DSH Fleet state audit")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    parser.add_argument("--stale-hours", type=float, default=24.0,
                        help="flag active-status tasks older than this many hours (default 24)")
    parser.add_argument("--sessions-root", default=fleetd.SESSIONS,
                        help="override session log root (default %s)" % fleetd.SESSIONS)
    parser.add_argument("--no-procs", action="store_true",
                        help="skip the sidecar identity check (offline/CI runs; findings become unverified)")
    args = parser.parse_args(argv)

    report = Report()
    sessions = session_dirs(args.sessions_root)
    if args.no_procs:
        report.unknown("sidecar-identity", "sidecar identity check skipped (--no-procs)")
    else:
        check_sidecar_identity(report)
    check_offsets(report, sessions)
    state = check_state(report, sessions, args.stale_hours)
    if state is not None:
        check_targets(report, state, sessions)
    check_logs(report)

    if args.json:
        print(json.dumps({
            "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "home": fleetd.HOME,
            "sessionsRoot": args.sessions_root,
            "sessionDirs": len(sessions),
            # Kept small on purpose: fleet_health_monitor.py builds its
            # taskSignature from this list (id/status only).
            "tasks": [
                {"id": task.get("id"), "status": task.get("status")}
                for task in ((state or {}).get("tasks") or [])
                if isinstance(task, dict) and isinstance(task.get("id"), str)
            ],
            "findings": report.findings,
            "unverified": report.unverified,
        }, ensure_ascii=False, indent=2))
    else:
        render_text(report, state, sessions)

    if report.unverified and report.worst is None:
        return 2
    return 0 if report.worst in (None, 2) else 1


if __name__ == "__main__":
    raise SystemExit(main())
