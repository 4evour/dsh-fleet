#!/usr/bin/env python3
"""Keep exactly one DSH Fleet report sidecar alive.

History (2026-11-26): the first version asked PowerShell for the sidecar pid with
`subprocess.run(..., timeout=30)` and treated a *timeout* as "sidecar is gone",
so it started a second `fleetd.py parse-reports --watch`. Two watchers then
raced on `parse-offsets.json` (`WinError 5`) and doubled the log stream.

Identity rule (N3 review round 3, 2026-11-28):
  * the only proof of liveness is the watcher's own JSON heartbeat
    (`<fleet home>/heartbeat.json`), validated by `fleet_identity` for
    sid/kind/alias/home/script, pid liveness and process creation time;
  * the global process table and command-line substring matching are gone;
  * a live watcher whose heartbeat is stale is `stalled` and NEVER duplicated;
  * a heartbeat-less watcher is `unverified` when this home still shows evidence
    of it (lifetime watch lock, fresh watch log, parse.lock holder);
  * only `down` (no identity at all) starts a process, after
    `CONFIRM_DOWN_CYCLES` consecutive observations, under the per-home
    watchdog lifetime lock;
  * the resident watchdog writes `<home>/sidecar-watchdog.pid` itself, so the
    guard/lint/bootstrap can see it without enumerating processes.

Usage:
    python tools/sidecar-watchdog.py                 # resident supervisor
    python tools/sidecar-watchdog.py --once          # one decision, print verdict
    python tools/sidecar-watchdog.py --once --dry-run  # never start a process

T216 (2026-12-03): besides the parse-reports sidecar, this supervisor also
watches the resident `fleetd watch` daemon. The watch used to be started from an
agent shell; when that shell's process tree died the watch vanished silently
(no "watch stop" line in watch.log, empty watch.stderr.log, stale watch.pid).
The watchdog is long-lived and session-independent, so it is the right place to
notice a dead watch and start a fresh one: it re-probes after
``WATCH_CONFIRM_DELAY_SECONDS`` and restarts within the 60 s budget, while the
new watch still takes ``state/fleet_watch/watch.instance.lock`` so two watches
can never run at once.
"""
import argparse
import datetime
import json
import os
import shlex
import subprocess
import sys
import time
import traceback

FLEET_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fleetd.py")
# winspawn hides console windows for the sidecar start.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from winspawn import popen_hidden  # noqa: E402
import fleet_identity  # noqa: E402

WATCHDOG_SCRIPT = os.path.abspath(__file__)
FLEET_HOME = os.environ.get("FLEET_HOME") or os.path.join(
    os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh"), "fleetcord")
LOG = os.path.join(FLEET_HOME, "sidecar-watchdog.log")
OUT = os.path.join(FLEET_HOME, "fleetd-watch.out.log")
ERR = os.path.join(FLEET_HOME, "fleetd-watch.err.log")
WATCHDOG_LOCK = fleet_identity.lock_path(FLEET_HOME, "sidecar-watchdog")
PIDFILE = fleet_identity.pidfile_path(FLEET_HOME, "sidecar-watchdog")
WATCH_ALIAS = "parse-reports"

# --- T216: also supervise the resident `fleetd watch` daemon ---------------
# It used to be started from an agent command and could be killed with that
# process tree (no Python "watch stop" line, no stderr). This watchdog is a
# long-lived, session-independent process, so it is the right place to notice
# a dead watch and start a fresh one within one minute.
WATCH_WORKSPACE = os.environ.get("FLEET_WORKSPACE") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
WATCH_STATE_DIR = os.path.join(WATCH_WORKSPACE, "state", "fleet_watch")
WATCH_PIDFILE = os.path.join(WATCH_STATE_DIR, "watch.pid")
WATCH_LOCKFILE = os.path.join(WATCH_STATE_DIR, "watch.lock")
WATCH_LOGFILE = os.path.join(WATCH_STATE_DIR, "watch.log")
WATCH_SUPERVISOR_LOG = os.path.join(WATCH_STATE_DIR, "watch-supervisor.log")
WATCH_STDERR_LOG = os.path.join(WATCH_STATE_DIR, "watch.stderr.log")
WATCH_STALE_SECONDS = 150.0       # five 30 s cycles without a log line
# One confirmed-down observation plus a short grace (not a second 30 s cycle)
# keeps crash -> restart under the T216 budget of 60 s.
WATCH_CONFIRM_DELAY_SECONDS = 10.0

CHECK_INTERVAL_SECONDS = 30
HEARTBEAT_STALE_SECONDS = 30      # 10 cycles at the 3 s default interval
CONFIRM_DOWN_CYCLES = 2           # two consecutive confirmed-down probes


def _ensure_utf8_streams():
    """A hidden cp936 console must never make this supervisor raise on print."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


def log(line):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        os.makedirs(FLEET_HOME, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (stamp, line))
    except Exception:  # noqa: BLE001 - logging must not kill the supervisor
        pass
    try:
        print("%s %s" % (stamp, line), flush=True)
    except Exception:  # noqa: BLE001 - closed/hidden console
        pass


def heartbeat_state():
    payload = fleet_identity.read_heartbeat(FLEET_HOME)
    if payload is None:
        return None, ("missing", "no heartbeat.json", None, None)
    return payload, fleet_identity.validate_identity(
        payload, WATCH_ALIAS, FLEET_HOME, FLEET_PY, HEARTBEAT_STALE_SECONDS)


def probe():
    """One liveness verdict: (verdict, detail) where verdict is alive/down/stalled/unverified."""
    payload, (state, detail, age, pid) = heartbeat_state()
    if state == "ok":
        return ("alive", detail)
    if state == "stale":
        # The same live watcher (pid + creation time match) stopped advancing.
        # Starting another watcher here is the duplicate bug; leave the decision
        # to a human.
        return ("stalled", "%s; not starting a duplicate" % detail)
    if state in ("mismatch", "invalid", "unverified"):
        return ("unverified", "%s; not starting anything on a guess" % detail)
    # missing / dead / stopped: identity is gone, but this home may still show
    # evidence of an old (heartbeat-less) watcher. Only a truly empty home is down.
    status = fleet_identity.collect_status(FLEET_HOME)
    watcher = status["watcher"]
    if watcher["state"] == "unverified":
        return ("unverified", "%s; not starting a duplicate" % watcher["detail"])
    if watcher["state"] == "stale":
        return ("stalled", "%s; not starting a duplicate" % watcher["detail"])
    if state == "stopped":
        return ("down", "watcher marked its heartbeat stopped")
    if payload is not None:
        return ("down", "heartbeat is not live (%s) and no watcher evidence remains" % detail)
    return ("down", "no watcher identity (heartbeat/lock/log) in %s" % FLEET_HOME)


def start_sidecar():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    os.makedirs(FLEET_HOME, exist_ok=True)
    kwargs = {}
    if os.name == "nt":
        # CREATE_NO_WINDOW (added by popen_hidden) keeps the sidecar and its
        # children on a hidden console; DETACHED_PROCESS would let them pop.
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(OUT, "ab") as out, open(ERR, "ab") as err:
        proc = popen_hidden([sys.executable, FLEET_PY, "parse-reports", "--watch"],
                            stdout=out, stderr=err, env=env, **kwargs)
    return proc.pid


def wait_for_sidecar_ready(pid, timeout=15.0):
    """Keep the watchdog lock until the new watcher proves it is cycling.

    `start_sidecar` returns before fleetd has imported/settled. The new watcher
    writes its heartbeat itself, so this also works when stdout is not redirected.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = fleet_identity.read_heartbeat(FLEET_HOME)
        if payload is not None and payload.get("pid") == pid:
            state, _detail, _age, _pid = fleet_identity.validate_identity(
                payload, WATCH_ALIAS, FLEET_HOME, FLEET_PY, HEARTBEAT_STALE_SECONDS)
            if state in ("ok", "stale"):
                return True
        if not fleet_identity.pid_alive(pid):
            return False  # crashed on startup; the next cycle retries
        time.sleep(0.2)
    return False


def _read_json_file(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _watch_pid():
    try:
        with open(WATCH_PIDFILE, "r", encoding="utf-8") as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        payload = _read_json_file(WATCH_LOCKFILE)
        try:
            return int(payload.get("pid")) if payload.get("pid") is not None else None
        except (TypeError, ValueError):
            return None


def _split_cmdline(cmdline):
    """Split a Windows command line, honouring quoted paths with spaces."""
    text = str(cmdline or "")
    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        tokens = text.split()
    return [token.strip("\"'") for token in tokens]


def _watch_cmdline_is_dashboard():
    cmdline = str(_read_json_file(WATCH_LOCKFILE).get("cmdline") or "")
    tokens = [token.replace("\\", "/") for token in _split_cmdline(cmdline)]
    if not any(token.endswith("fleetd.py") for token in tokens):
        return False
    if "parse-reports" in tokens:
        return False
    return "watch" in tokens


def probe_watch():
    """Liveness verdict for the resident watch: alive/down/stalled/unverified."""
    pid = _watch_pid()
    if not pid:
        return ("down", "no watch pid")
    alive = fleet_identity.pid_alive(pid)
    if alive is False:
        return ("down", "watch pid=%d not alive" % pid)
    if alive is None:
        return ("unverified", "watch pid=%d liveness unknown" % pid)
    if not _watch_cmdline_is_dashboard():
        return ("unverified", "pid=%d alive but lock cmdline is not fleetd watch" % pid)
    try:
        age = time.time() - os.path.getmtime(WATCH_LOGFILE)
    except OSError:
        age = None
    if age is not None and age > WATCH_STALE_SECONDS:
        return ("stalled", "pid=%d alive but watch.log is %.0fs old" % (pid, age))
    return ("alive", "pid=%d log_age=%s" % (pid, "%.0fs" % age if age is not None else "?"))


def start_watch():
    """Start `fleetd watch --notify lead` hidden; return its pid."""
    os.makedirs(WATCH_STATE_DIR, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("FLEET_WORKSPACE", WATCH_WORKSPACE)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    with open(WATCH_SUPERVISOR_LOG, "ab") as out, open(WATCH_STDERR_LOG, "ab") as err:
        proc = popen_hidden(
            [sys.executable, FLEET_PY, "watch", "--notify", "lead"],
            stdout=out, stderr=err, cwd=WATCH_WORKSPACE, env=env, **kwargs)
    return proc.pid


def wait_for_watch_ready(pid, started_at, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not fleet_identity.pid_alive(pid):
            return False
        try:
            if os.path.getmtime(WATCH_LOGFILE) >= started_at - 1.0:
                return True
        except OSError:
            pass
        time.sleep(0.2)
    return False


def decide_watch(dry_run, down_streak):
    verdict, detail = probe_watch()
    if verdict == "alive":
        log("watch alive (%s)" % detail)
        return 0
    if verdict == "unverified":
        log("watch liveness unverified (%s); NOT starting anything" % detail)
        return 0
    if verdict == "stalled":
        log("watch stalled (%s); NOT starting a duplicate" % detail)
        return 0
    down_streak += 1
    log("watch confirmed down (%s) [observe %d]" % (detail, down_streak))
    # "down" is definitive (the pid is dead), so do not burn a full 30 s cycle:
    # re-probe after a short grace in case a watch is starting right now, then
    # start. Worst case = 30 s detection + 10 s grace + startup < 60 s (T216).
    if not dry_run:
        time.sleep(max(0.0, WATCH_CONFIRM_DELAY_SECONDS))
        verdict_again, detail_again = probe_watch()
        if verdict_again != "down":
            log("watch liveness changed before start (%s: %s); not starting"
                % (verdict_again, detail_again))
            return 0
    if dry_run:
        log("dry-run: would start watch now")
        return down_streak
    started_at = time.time()
    pid = start_watch()
    ready = wait_for_watch_ready(pid, started_at)
    log("watch started pid=%d after confirmed down=%s (log ready=%s)"
        % (pid, detail, ready))
    return 0


def decide(dry_run, down_streak):
    verdict, detail = probe()
    if verdict == "unverified":
        log("sidecar liveness unverified (%s); retrying, NOT starting anything" % detail)
        return down_streak
    if verdict == "alive":
        log("sidecar alive (%s)" % detail)
        return 0
    if verdict == "stalled":
        log("sidecar stalled (%s); NOT starting a duplicate" % detail)
        return 0
    # verdict == down
    down_streak += 1
    log("sidecar confirmed down (%s) [%d/%d]" % (detail, down_streak, CONFIRM_DOWN_CYCLES))
    if down_streak < CONFIRM_DOWN_CYCLES:
        return down_streak
    if dry_run:
        log("dry-run: would start sidecar now")
        return down_streak
    verdict_again, detail_again = probe()
    if verdict_again != "down":
        log("liveness changed before start (%s: %s); not starting" % (verdict_again, detail_again))
        return 0
    pid = start_sidecar()
    ready = wait_for_sidecar_ready(pid)
    log("sidecar started pid=%d after %d confirmed-down cycles (heartbeat ready=%s)"
        % (pid, down_streak, ready))
    return 0


def _write_pidfile(cycle, state="running"):
    payload = fleet_identity.build_identity(
        "sidecar-watchdog", "watchdog", FLEET_HOME, WATCHDOG_SCRIPT,
        pid=os.getpid(), cycle=cycle, interval_seconds=CHECK_INTERVAL_SECONDS,
        state=state,
    )
    try:
        fleet_identity.write_json_atomic(PIDFILE, payload)
    except OSError:
        pass


def _guarded_decision(label, func, *args):
    """Run one supervisor decision; log and keep the supervisor alive on failure."""
    try:
        return func(*args)
    except KeyboardInterrupt:
        raise
    except BaseException as error:  # noqa: BLE001 - one bad probe must not kill the watchdog
        log("%s decision crashed: %s: %s" % (label, type(error).__name__, error))
        try:
            log(traceback.format_exc().rstrip())
        except Exception:  # noqa: BLE001
            pass
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="single-instance supervisor for fleetd parse-reports --watch")
    parser.add_argument("--once", action="store_true", help="run one decision and exit")
    parser.add_argument("--dry-run", action="store_true", help="never start a process")
    args = parser.parse_args(argv)

    _ensure_utf8_streams()
    os.makedirs(FLEET_HOME, exist_ok=True)
    lock = None
    if not args.once:
        # Lifetime per-home lock: a second resident watchdog exits instead of
        # double-starting sidecars. The lock dies with the process.
        lock = fleet_identity.acquire_lifetime_lock(WATCHDOG_LOCK)
        if lock is None:
            log("another sidecar-watchdog already owns %s; exiting" % WATCHDOG_LOCK)
            return 2
        _write_pidfile(0, state="starting")

    log("watchdog started (pid %d, home %s, once=%s dry-run=%s)"
        % (os.getpid(), FLEET_HOME, args.once, args.dry_run))
    streak = 0
    watch_streak = 0
    cycle = 0
    try:
        while True:
            result = _guarded_decision("sidecar", decide, args.dry_run, streak)
            if result is not None:
                streak = result
            result = _guarded_decision("watch", decide_watch, args.dry_run, watch_streak)
            if result is not None:
                watch_streak = result
            if args.once:
                verdict, detail = probe()
                watch_verdict, watch_detail = probe_watch()
                payload = fleet_identity.read_heartbeat(FLEET_HOME)
                print(json.dumps({
                    "verdict": verdict,
                    "detail": detail,
                    "downStreak": streak,
                    "heartbeatPid": payload.get("pid") if isinstance(payload, dict) else None,
                    "identityState": (fleet_identity.collect_status(FLEET_HOME)["watcher"]["state"]),
                    "watchVerdict": watch_verdict,
                    "watchDetail": watch_detail,
                    "watchDownStreak": watch_streak,
                }, ensure_ascii=False))
                return 0 if verdict != "unverified" else 2
            cycle += 1
            _write_pidfile(cycle)
            time.sleep(CHECK_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        return 0
    finally:
        if lock is not None:
            _write_pidfile(cycle, state="stopped")
            fleet_identity.release_lifetime_lock(lock)


if __name__ == "__main__":
    raise SystemExit(main())
