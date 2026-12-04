#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One file-based identity layer for every Fleet sidecar tool.

Why this module exists (N3 review round 3, 2026-11-28)
-----------------------------------------------------
The previous identity rules sniffed the *global process table* and matched
command-line substrings. That class of rule could not be made correct:

* another checkout whose absolute script path contains a space was matched as
  "our" watcher (the space split the token and the suffix fallback accepted it);
* a reused legacy numeric PID was adopted whenever the unrelated process
  happened to mention the monitor script anywhere on its command line;
* negative tests read the machine's ambient python processes, so they failed
  while this checkout's own sidecar was running.

The rule is now much smaller and testable:

    The only identity of a sidecar is the file the sidecar process writes
    itself, under its own ``FLEET_HOME``, plus pid liveness and process
    creation time as the PID-reuse guard.

Files (all per home, so parallel homes never see each other):

    <home>/heartbeat.json          watcher  (parse-reports --watch)
    <home>/health-monitor.pid      health monitor (JSON)
    <home>/sidecar-watchdog.pid    resident watchdog (JSON)
    <home>/watcher.lock            lifetime OS lock = one watcher per home
    <home>/health-monitor.lock     lifetime OS lock = one monitor per home
    <home>/sidecar-watchdog.lock   lifetime OS lock = one watchdog per home

No tool enumerates processes any more. A missing/legacy identity is reported as
``unverified`` (log + JSON state field); callers never start a second sidecar
and never kill an unverified process. One manual restart after an upgrade is the
documented cost.

Only the standard library is used.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime
import hashlib
import json
import os
import re
import sys
import time

IS_WINDOWS = os.name == "nt"
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

IDENTITY_VERSION = 2
HEARTBEAT_FILE = "heartbeat.json"
MONITOR_PIDFILE = "health-monitor.pid"
WATCHDOG_PIDFILE = "sidecar-watchdog.pid"
WATCH_LOCK_FILE = "watcher.lock"
MONITOR_LOCK_FILE = "health-monitor.lock"
WATCHDOG_LOCK_FILE = "sidecar-watchdog.lock"
WATCH_LOG_FILE = "fleetd-watch.out.log"
PARSE_LOCK_FILE = "parse.lock"
STOP_FILE = "watcher.stop"

WATCH_ALIAS = "parse-reports"
MONITOR_ALIAS = "health-monitor"
WATCHDOG_ALIAS = "sidecar-watchdog"

# alias -> (kind, script file name)
SIDECARS = {
    WATCH_ALIAS: ("watcher", "fleetd.py"),
    MONITOR_ALIAS: ("monitor", "fleet_health_monitor.py"),
    WATCHDOG_ALIAS: ("watchdog", "sidecar-watchdog.py"),
}

_PROCESS_EPOCH_TOLERANCE = 2.0
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_TIMEOUT = 0x00000102
_kernel32 = None


def _kernel():
    global _kernel32
    if _kernel32 is None and IS_WINDOWS:
        _kernel32 = ctypes.windll.kernel32
    return _kernel32


# ---------------------------------------------------------------------------
# Paths, fingerprints, process facts
# ---------------------------------------------------------------------------

def canonical_path(path):
    """Absolute, case-normalized path; empty input stays empty."""
    if path is None:
        return ""
    text = str(path).strip().strip('"')
    if text == "":
        return ""
    try:
        text = os.path.expanduser(text)
        return os.path.normcase(os.path.abspath(text))
    except (OSError, ValueError):
        return os.path.normcase(text)


def _normalize_text(value):
    text = str(value or "").strip().replace("\\", "/")
    return re.sub(r"\s+", " ", text).strip().lower()


def command_fingerprint(command_line):
    """Stable hash of the process command line (recorded, never matched)."""
    return hashlib.sha1(_normalize_text(command_line).encode("utf-8", "replace")).hexdigest()[:16]


def script_fingerprint(script_path):
    """Hash of the script path + size + mtime; records which code version writes the file."""
    path = canonical_path(script_path)
    payload = path
    try:
        stat = os.stat(path)
        payload = "%s|%d|%d" % (path, int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        pass
    return hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()[:16]


def pid_alive(pid):
    """True/False for a concrete pid; None only when the platform cannot tell."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if not IS_WINDOWS:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    kernel = _kernel()
    if kernel is None:
        return None
    handle = kernel.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


def process_start_epoch(pid):
    """Creation time of ``pid`` as a Unix epoch, or None if unavailable."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if not IS_WINDOWS:
        return _posix_process_start_epoch(pid)
    kernel = _kernel()
    if kernel is None:
        return None
    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        creation = ctypes.c_ulonglong()
        exit_time = ctypes.c_ulonglong()
        kernel_time = ctypes.c_ulonglong()
        user_time = ctypes.c_ulonglong()
        ok = kernel.GetProcessTimes(handle, ctypes.byref(creation),
                                    ctypes.byref(exit_time),
                                    ctypes.byref(kernel_time),
                                    ctypes.byref(user_time))
        if not ok:
            return None
        # FILETIME: 100 ns ticks since 1601-01-01 UTC.
        return creation.value / 10000000.0 - 11644473600.0
    finally:
        kernel.CloseHandle(handle)


def _posix_process_start_epoch(pid):
    """Best-effort /proc start time on Linux; other POSIX returns None."""
    try:
        with open("/proc/%d/stat" % int(pid), "r", encoding="ascii", errors="replace") as handle:
            fields = handle.read().rsplit(")", 1)[-1].split()
        started_ticks = float(fields[19])
        with open("/proc/uptime", "r", encoding="ascii") as handle:
            uptime = float(handle.read().split()[0])
        return time.time() - uptime + started_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError, AttributeError):
        return None


def iso_utc(epoch):
    if epoch is None:
        return ""
    return datetime.datetime.fromtimestamp(float(epoch), datetime.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Identity files
# ---------------------------------------------------------------------------

def sidecar_id(alias, home, script):
    raw = "|".join((str(alias or ""), canonical_path(home), canonical_path(script)))
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def heartbeat_path(home):
    return os.path.join(home, HEARTBEAT_FILE)


def pidfile_path(home, alias):
    if alias == MONITOR_ALIAS:
        return os.path.join(home, MONITOR_PIDFILE)
    if alias == WATCHDOG_ALIAS:
        return os.path.join(home, WATCHDOG_PIDFILE)
    return os.path.join(home, str(alias) + ".pid")


def lock_path(home, alias):
    if alias == WATCH_ALIAS:
        return os.path.join(home, WATCH_LOCK_FILE)
    if alias == MONITOR_ALIAS:
        return os.path.join(home, MONITOR_LOCK_FILE)
    if alias == WATCHDOG_ALIAS:
        return os.path.join(home, WATCHDOG_LOCK_FILE)
    return os.path.join(home, str(alias) + ".lock")


def identity_path(home, alias):
    return heartbeat_path(home) if alias == WATCH_ALIAS else pidfile_path(home, alias)


def build_identity(alias, kind, home, script, pid=None, command_line=None,
                   created_at_epoch=None, last_beat_epoch=None, cycle=0,
                   interval_seconds=0.0, state="running", extra=None):
    """The shared identity payload written by every sidecar process itself."""
    pid = os.getpid() if pid is None else int(pid)
    now = time.time() if last_beat_epoch is None else float(last_beat_epoch)
    created = created_at_epoch
    if created is None:
        created = process_start_epoch(pid)
    if created is None:
        created = now
    command = command_line
    if command is None:
        command = " ".join([sys.executable] + sys.argv)
    payload = {
        "version": IDENTITY_VERSION,
        "kind": str(kind),
        "alias": str(alias),
        "sid": sidecar_id(alias, home, script),
        "home": canonical_path(home),
        "pid": pid,
        "script": canonical_path(script),
        "scriptFingerprint": script_fingerprint(script),
        "commandFingerprint": command_fingerprint(command),
        "createdAt": iso_utc(created),
        "createdAtEpoch": round(float(created), 3),
        "lastBeatAt": iso_utc(now),
        "lastBeatAtEpoch": round(float(now), 3),
        "cycle": int(cycle),
        "intervalSeconds": float(interval_seconds),
        "state": str(state),
    }
    if extra is not None:
        payload["last"] = extra
    return payload


def write_json_atomic(path, payload):
    """tmp + os.replace; a half-written identity file must never look valid."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = "%s.tmp-%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def read_json_dict(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_heartbeat(home):
    return read_json_dict(heartbeat_path(home))


def read_identity_file(path):
    """Payload dict, or ``{"legacy": True, "pid": N}`` for an old numeric pidfile."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read().strip()
    except OSError:
        return None
    if text == "":
        return None
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            return {"invalid": True, "raw": text[:200]}
        return payload if isinstance(payload, dict) else {"invalid": True, "raw": text[:200]}
    if text.isdigit():
        return {"legacy": True, "pid": int(text)}
    return {"invalid": True, "raw": text[:200]}


def validate_identity(payload, alias, home, script, stale_seconds=None):
    """Classify one identity payload.

    Returns ``(state, detail, age, pid)``. States:

      ok          live pid, creation time matches, identity matches, fresh
      stale       same, but lastBeatAt is older than ``stale_seconds``
      stopped     the process marked its own file stopped on a clean exit
      dead        pid is gone, or the pid was reused (creation time differs)
      mismatch    sid/kind/alias/home/script do not describe this sidecar
      unverified  payload cannot be checked on this host
      invalid     unreadable/partial payload
    """
    if not isinstance(payload, dict):
        return ("invalid", "no identity payload", None, None)
    kind = SIDECARS[alias][0]
    if payload.get("version") != IDENTITY_VERSION:
        # A dead old-version identity (e.g. the v1 heartbeat from the previous
        # N3 round) must not block restarts forever. A live PID with an
        # unknown payload stays unverified (never adopt/kill).
        try:
            old_pid = int(payload.get("pid"))
        except (TypeError, ValueError):
            old_pid = None
        if old_pid is not None and pid_alive(old_pid) is False:
            return ("dead", "identity version %r pid=%d is not alive"
                    % (payload.get("version"), old_pid), None, old_pid)
        return ("invalid", "unsupported identity version %r" % (payload.get("version"),), None, old_pid)
    if payload.get("kind") != kind:
        return ("mismatch", "identity kind %r != %r" % (payload.get("kind"), kind), None, None)
    if payload.get("alias") != alias:
        return ("mismatch", "identity alias %r != %r" % (payload.get("alias"), alias), None, None)
    if canonical_path(payload.get("home")) != canonical_path(home):
        return ("mismatch", "identity home %r != %r" % (payload.get("home"), home), None, None)
    expected_sid = sidecar_id(alias, home, script)
    if payload.get("sid") != expected_sid:
        return ("mismatch", "identity sid %r != %r" % (payload.get("sid"), expected_sid), None, None)
    if canonical_path(payload.get("script")) != canonical_path(script):
        return ("mismatch", "identity script %r != %r" % (payload.get("script"), script), None, None)
    try:
        pid = int(payload.get("pid"))
    except (TypeError, ValueError):
        return ("invalid", "identity has no numeric pid", None, None)
    age = identity_age(payload)
    if payload.get("state") == "stopped":
        return ("stopped", "identity pid=%d marked stopped" % pid, age, pid)
    if not pid_alive(pid):
        return ("dead", "identity pid=%d is not alive" % pid, age, pid)
    recorded_start = payload.get("createdAtEpoch")
    try:
        recorded_start = float(recorded_start)
    except (TypeError, ValueError):
        recorded_start = None
    actual_start = process_start_epoch(pid)
    if actual_start is None:
        return ("unverified", "cannot read creation time for pid=%d" % pid, age, pid)
    if recorded_start is None or abs(actual_start - recorded_start) > _PROCESS_EPOCH_TOLERANCE:
        return ("dead", "pid=%d was reused (createdAt %s != actual %s)"
                % (pid, payload.get("createdAt"), iso_utc(actual_start)), age, pid)
    if age is None:
        return ("invalid", "identity has no lastBeatAtEpoch", None, pid)
    if stale_seconds is not None and age > stale_seconds:
        return ("stale", "identity pid=%d last beat %.0fs ago" % (pid, age), age, pid)
    return ("ok", "identity pid=%d beat %.1fs ago" % (pid, age), age, pid)


def identity_age(payload):
    try:
        updated = float(payload.get("lastBeatAtEpoch"))
    except (TypeError, ValueError):
        return None
    return max(0.0, time.time() - updated)


# ---------------------------------------------------------------------------
# Advisory locks (lifetime single-instance marker, and safe liveness probe)
# ---------------------------------------------------------------------------

def _lock_handle(handle):
    if IS_WINDOWS:
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle):
    try:
        if IS_WINDOWS:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _holder_pid(handle):
    try:
        handle.seek(0)
        text = handle.read(200).decode("ascii", "replace").split()
    except OSError:
        return None
    if not text:
        return None
    try:
        return int(text[0])
    except ValueError:
        return None


def probe_lock(path):
    """``{"held": bool, "pid": int|None, "detail": str}`` without leaving the lock held."""
    result = {"path": path, "held": False, "pid": None, "detail": "lock file missing"}
    if not os.path.exists(path):
        return result
    try:
        handle = open(path, "a+b")
    except OSError as error:
        return {"path": path, "held": True, "pid": None,
                "detail": "cannot open lock (%s); assuming held" % error}
    acquired = False
    try:
        try:
            _lock_handle(handle)
            acquired = True
        except OSError:
            pass
        if acquired:
            result["detail"] = "lock is free"
        else:
            result["held"] = True
            result["pid"] = _holder_pid(handle)
            result["detail"] = "lock is held%s" % (
                " by pid=%d" % result["pid"] if result["pid"] else "")
    finally:
        if acquired:
            _unlock_handle(handle)
        handle.close()
    return result


def acquire_lifetime_lock(path, timeout=2.0):
    """Return an open handle holding ``path`` for the caller's lifetime, or None.

    A short retry keeps a status/lock probe from turning a normal startup into a
    spurious exit-2 (the probe holds the lock only for microseconds).
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    try:
        handle = open(path, "a+b")
    except OSError:
        return None
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        try:
            _lock_handle(handle)
            break
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                return None
            time.sleep(0.05)
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(("%d %s\n" % (os.getpid(), iso_utc(time.time()))).encode("ascii", "replace"))
        handle.flush()
    except OSError:
        pass
    return handle


def release_lifetime_lock(handle):
    if handle is None:
        return
    _unlock_handle(handle)
    try:
        handle.close()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Per-home status (used by guard, lint, bootstrap, verify-bootstrap)
# ---------------------------------------------------------------------------

def file_age(path):
    try:
        return max(0.0, time.time() - os.path.getmtime(path))
    except OSError:
        return None


def _entry(alias, kind, home, script, state, detail, pid, age, source, path):
    return {
        "alias": alias,
        "name": alias,
        "kind": kind,
        "state": state,
        "detail": detail,
        "pid": pid,
        "ageSeconds": None if age is None else round(float(age), 1),
        "source": source,
        "path": path,
        "script": canonical_path(script),
    }


def default_legacy_monitor_pidfile():
    """The pre-migration monitor pidfile next to the default audit dir.

    ``fleet_identity.py status/stop`` use this by default so the documented
    ``--home`` command also refuses a live base monitor during upgrade.
    """
    audit = os.environ.get("FLEET_AUDIT_DIR") or os.path.join(
        os.path.dirname(_HERE), "state", "ux-audit")
    return os.path.join(audit, "health-monitor.pid")


def collect_status(home, tools_dir=None, legacy_monitor_pidfile=None):
    """One JSON object describing all three sidecars for ``home``.

    Only identity files + per-pid liveness are consulted. No process table.

    ``legacy_monitor_pidfile`` is the pre-migration location of the monitor
    pidfile (``<repo>/state/ux-audit/health-monitor.pid``). Its bare numeric or
    old-schema payload has no identity, so a live PID there is reported as
    ``unverified``: bootstrap must not start a second monitor during upgrade.
    """
    tools_dir = tools_dir or _HERE
    home = canonical_path(home)
    scripts = {alias: os.path.join(tools_dir, SIDECARS[alias][1]) for alias in SIDECARS}
    report = {"home": home, "tools": canonical_path(tools_dir), "sidecars": []}
    watch_lock = probe_lock(lock_path(home, WATCH_ALIAS))

    # watcher ------------------------------------------------------------
    alias = WATCH_ALIAS
    kind, script = SIDECARS[alias][0], scripts[alias]
    path = heartbeat_path(home)
    payload = read_heartbeat(home)
    if payload is None:
        state, detail, age, pid = ("missing", "no %s" % HEARTBEAT_FILE, None, None)
    else:
        state, detail, age, pid = validate_identity(payload, alias, home, script, None)
    source = "heartbeat" if payload is not None else "none"
    if state in ("stopped", "dead"):
        # A heartbeat payload is definitive: the watcher marked itself stopped,
        # or its pid is gone / was reused. Only a held lifetime watch lock can
        # mean a different watcher is up (heartbeat not written yet).
        if watch_lock.get("held"):
            state, source = "unverified", "lock"
            detail = "watch lock is held but the heartbeat is %s: restart once manually" % state
    elif state == "missing":
        # No heartbeat at all: an old (pre-identity) watcher may still be up.
        # This home's own evidence is the only safe signal, and it never proves
        # liveness (so the caller reports unverified, not alive).
        if watch_lock.get("held"):
            state, source = "unverified", "lock"
            detail = "watch lock is held but there is no heartbeat: restart once manually"
        else:
            log_age = file_age(os.path.join(home, WATCH_LOG_FILE))
            parse_holder = probe_lock(os.path.join(home, PARSE_LOCK_FILE))
            if log_age is not None and log_age <= 60.0:
                state, source, age = "unverified", "log", log_age
                detail = "watch log advanced %.0fs ago but there is no usable heartbeat: restart once manually" % log_age
            elif parse_holder.get("held") and pid_alive(parse_holder.get("pid")):
                state, source = "unverified", "parse-lock"
                detail = "parse.lock is held by pid=%s but there is no usable heartbeat: restart once manually" % parse_holder.get("pid")
    elif state in ("mismatch", "invalid", "unverified"):
        state, source = "unverified", "heartbeat"
    entry = _entry(alias, kind, home, script, state, detail, pid, age, source, path)
    if isinstance(payload, dict):
        entry["last"] = payload.get("last")
        entry["heartbeat"] = {
            "pid": payload.get("pid"),
            "cycle": payload.get("cycle"),
            "state": payload.get("state"),
            "createdAt": payload.get("createdAt"),
            "lastBeatAt": payload.get("lastBeatAt"),
        }
    entry["lock"] = watch_lock
    report["sidecars"].append(entry)

    # monitor + watchdog -------------------------------------------------
    for alias in (MONITOR_ALIAS, WATCHDOG_ALIAS):
        kind, script = SIDECARS[alias][0], scripts[alias]
        path = pidfile_path(home, alias)
        payload = read_identity_file(path)
        legacy_path = None
        if alias == MONITOR_ALIAS and legacy_monitor_pidfile:
            legacy_path = os.path.abspath(legacy_monitor_pidfile)
        if payload is None and legacy_path and os.path.exists(legacy_path):
            legacy_payload = read_identity_file(legacy_path)
            legacy_pid = legacy_payload.get("pid") if isinstance(legacy_payload, dict) else None
            path = canonical_path(legacy_path)
            if legacy_pid and pid_alive(legacy_pid):
                state = "unverified"
                detail = ("legacy monitor pidfile pid=%s has no identity information: "
                          "restart once manually" % legacy_pid)
                age, pid, source = None, legacy_pid, "pidfile-legacy"
            else:
                state = "missing"
                detail = "legacy monitor pidfile pid=%s is not running" % legacy_pid
                age, pid, source = None, None, "none"
        elif payload is None:
            log_age = None
            if alias == WATCHDOG_ALIAS:
                # The base watchdog wrote no pidfile; its only traces are the
                # startup log (fresh right after logon) and the old watcher it
                # supervises. If the watcher is unverified, the old suite is
                # probably still up, so do not start a second watchdog.
                log_age = file_age(os.path.join(home, "sidecar-watchdog.log"))
            watcher_legacy = report["sidecars"][0]["state"] == "unverified"
            if log_age is not None and log_age <= 60.0:
                state = "unverified"
                detail = ("watchdog log advanced %.0fs ago but there is no pidfile: "
                          "restart once manually" % log_age)
                age, pid, source = log_age, None, "log"
            elif alias == WATCHDOG_ALIAS and watcher_legacy:
                state = "unverified"
                detail = ("watcher identity is unverified and there is no watchdog pidfile: "
                          "the old suite is probably still running; restart once manually")
                age, pid, source = None, None, "watcher-evidence"
            else:
                state, detail, age, pid = ("missing", "no %s" % os.path.basename(path), None, None)
                source = "none"
        elif payload.get("legacy"):
            pid = payload.get("pid")
            source = "pidfile-legacy"
            if pid_alive(pid):
                state = "unverified"
                detail = "legacy numeric pidfile pid=%s has no identity: restart once manually" % pid
            else:
                state = "dead"
                detail = "legacy numeric pidfile pid=%s is not running" % pid
            age = None
        elif payload.get("invalid"):
            state, detail, age, pid = ("invalid", "identity file is not JSON", None, None)
            source = "pidfile"
        else:
            state, detail, age, pid = validate_identity(payload, alias, home, script, None)
            source = "pidfile"
            if state == "mismatch":
                live = pid_alive(payload.get("pid"))
                state = "unverified" if live else "dead"
        entry = _entry(alias, kind, home, script, state, detail, pid, age, source, path)
        if isinstance(payload, dict):
            entry["last"] = payload.get("last")
            entry["identity"] = {
                "pid": payload.get("pid"),
                "cycle": payload.get("cycle"),
                "state": payload.get("state"),
                "createdAt": payload.get("createdAt"),
                "lastBeatAt": payload.get("lastBeatAt"),
            }
        entry["lock"] = probe_lock(lock_path(home, alias))
        report["sidecars"].append(entry)

    report["watcher"] = report["sidecars"][0]
    report["monitor"] = report["sidecars"][1]
    report["watchdog"] = report["sidecars"][2]
    report["running"] = [item["alias"] for item in report["sidecars"]
                         if item["state"] in ("ok", "stale")]
    report["unverified"] = [item["alias"] for item in report["sidecars"]
                            if item["state"] == "unverified"]
    report["missing"] = [item["alias"] for item in report["sidecars"]
                         if item["state"] in ("missing", "dead", "stopped")]
    return report


# ---------------------------------------------------------------------------
# Stop (identity-matched only)
# ---------------------------------------------------------------------------

def _terminate(pid):
    try:
        os.kill(int(pid), 15)  # SIGTERM: TerminateProcess on Windows
    except OSError as error:
        return str(error)
    return None


def _wait_gone(pid, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def change_identity_state(home, alias, pid, state):
    """Rewrite the state field of an identity file that still names ``pid``."""
    path = identity_path(home, alias)
    payload = read_identity_file(path)
    if not isinstance(payload, dict) or payload.get("pid") != int(pid):
        return False
    payload["state"] = state
    payload["lastBeatAtEpoch"] = round(time.time(), 3)
    payload["lastBeatAt"] = iso_utc(time.time())
    try:
        write_json_atomic(path, payload)
    except OSError:
        return False
    return True


def stop_home(home, tools_dir=None, wait_seconds=12.0, legacy_monitor_pidfile=None):
    """Stop only identity-matched sidecars; refuse unverified/foreign ones.

    ``legacy_monitor_pidfile`` is the pre-migration audit-dir pidfile: a live
    bare PID there is unverified, so the stop refuses and returns non-zero
    instead of reporting success while the old monitor keeps running.

    Returns ``{"stopped": [...], "refused": [...], "absent": [...], "ok": bool}``.
    """
    tools_dir = tools_dir or _HERE
    home = canonical_path(home)
    status = collect_status(home, tools_dir, legacy_monitor_pidfile)
    stopped, refused, absent = [], [], []
    # Watchdog first (it would otherwise revive the watcher), then watcher, then monitor.
    order = (WATCHDOG_ALIAS, WATCH_ALIAS, MONITOR_ALIAS)
    for alias in order:
        entry = next(item for item in status["sidecars"] if item["alias"] == alias)
        state = entry["state"]
        pid = entry.get("pid")
        if state in ("ok", "stale") and pid:
            if alias == WATCH_ALIAS:
                try:
                    with open(os.path.join(home, STOP_FILE), "w", encoding="ascii") as handle:
                        handle.write("%d\n" % os.getpid())
                except OSError:
                    pass
                interval = 3.0
                payload = read_identity_file(identity_path(home, alias))
                if isinstance(payload, dict):
                    try:
                        interval = max(0.2, float(payload.get("intervalSeconds") or 3.0))
                    except (TypeError, ValueError):
                        pass
                _wait_gone(pid, min(wait_seconds, interval * 2.0 + 3.0))
                if pid_alive(pid):
                    error = _terminate(pid)
                    if error:
                        refused.append({"alias": alias, "pid": pid, "reason": error})
                        continue
                    _wait_gone(pid, 5.0)
                try:
                    os.unlink(os.path.join(home, STOP_FILE))
                except OSError:
                    pass
                if pid_alive(pid):
                    refused.append({"alias": alias, "pid": pid, "reason": "did not exit within %.0fs" % wait_seconds})
                    continue
                # A clean watcher marks its own heartbeat stopped; keep that proof.
                payload = read_identity_file(identity_path(home, alias))
                if isinstance(payload, dict) and payload.get("pid") == pid and payload.get("state") != "stopped":
                    change_identity_state(home, alias, pid, "stopped")
                stopped.append({"alias": alias, "pid": pid})
            else:
                error = _terminate(pid)
                if error:
                    refused.append({"alias": alias, "pid": pid, "reason": error})
                    continue
                if not _wait_gone(pid, 5.0):
                    refused.append({"alias": alias, "pid": pid, "reason": "did not exit within 5s"})
                    continue
                # Leave a stopped identity, not a deleted file: bootstrap then
                # knows this pid was intentionally stopped (and a stale watchdog
                # log must not turn into "unverified" for the next 60 s).
                change_identity_state(home, alias, pid, "stopped")
                stopped.append({"alias": alias, "pid": pid})
        elif state in ("missing", "dead", "stopped"):
            absent.append({"alias": alias, "state": state})
        else:
            refused.append({
                "alias": alias, "pid": pid, "state": state,
                "reason": entry.get("detail") or ("identity is %s" % state),
            })
    return {
        "home": home,
        "stopped": stopped,
        "refused": refused,
        "absent": absent,
        "ok": not refused,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Fleet sidecar identity helper")
    sub = parser.add_subparsers(dest="command")
    for name in ("status", "stop"):
        child = sub.add_parser(name)
        child.add_argument("--home", required=True, help="FLEET_HOME to inspect")
        child.add_argument("--tools", default=_HERE, help="directory containing the sidecar scripts")
        child.add_argument("--legacy-monitor-pidfile", default=default_legacy_monitor_pidfile(),
                           help="pre-migration <repo>/state/ux-audit/health-monitor.pid (read-only evidence)")
        child.add_argument("--json", action="store_true", help="emit JSON (always on for now)")
    args = parser.parse_args(argv)
    if args.command == "status":
        payload = collect_status(args.home, args.tools, args.legacy_monitor_pidfile)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "stop":
        payload = stop_home(args.home, args.tools, legacy_monitor_pidfile=args.legacy_monitor_pidfile)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["ok"] else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
