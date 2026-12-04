#!/usr/bin/env python
# fleetcord / fleetd — task cards + events + CLI for long-running coding agents.
# Before editing run `python -m py_compile tools/fleetd.py` and
# `python -m pytest tools/tests -q`.
"""fleetd — Fleetcord sidecar CLI.

Why this exists: the DSH host drains `<fleet home>/relay-queue.jsonl` every
1.5 s and injects each line into the target live session. That file bridge lets
the commander (or any local script) wake conversations without the browser
cookie. `send` only queues the line: delivery needs the DSH host (plugin loaded)
and a live target session. When the target is offline, the host keeps the line
and retries it (about 30 minutes, at-least-once); `log` shows every attempt and
lines that expire are moved to `relay-dead.jsonl`. This tool only writes/reads
those files, so updating it does NOT require restarting DSH.

Commands
  status                 one line per tracked conversation: last activity + last assistant snippet
  send <target> <text>   queue a message for a live session (target = T02 / alias / session id)
  log [-n N]             tail relay-log.jsonl
  targets                print the alias table
  register <alias> <session-id>
                         register an existing DSH session under an alias (then `send` works)
  spawn <alias> --cwd DIR --title TITLE --prompt TEXT
                         create a new DSH session, register it under <alias>, and deliver
                         the first prompt (file bridge through the fleetcord DSH bundle)
  report --task T07 --status verifying [--acceptance 3/5] [--note TEXT]
         [--evidence PATH ...] [--title TEXT] [--worker ALIAS] [--round N]
         [--reporter SESSION] [--force] [--strict-evidence] [--json] [--dry-run]
         [--owner ALIAS] [--next-action TEXT] [--object KIND=VALUE] [--strict]
                         upsert ONE task card from explicit fields (replaces the markdown
                         report block for new work; only named fields are touched).
                         Card contract: owner + one-line next_action warn when missing,
                         `--strict` refuses the write instead of warning
  archive --task T07 [--restore] [--json]
                         mark one card as archived (or clear the mark) without
                         deleting it; the host also auto-archives terminal cards
                         older than FLEET_ARCHIVE_HOURS (default 24)
  gc [--dry-run | --apply] [--archive-hours H] [--task T07] [--json]
                         lifecycle cleanup (dry-run is the default): archive passed
                         cards older than H. Stuck-worker detection lives in
                         `sweep` / `patrol`, not here. Exit 0=clean 2=drift 3=state error
  sweep [--json] [--apply] [--task T07] [--session SESSION]
        [--minutes M] [--strikes N] [--no-nudge]
                         list cards whose bound worker's log ends with `turn/end`
                         but is not accepted yet; --apply only marks them
                         `verifying` + note "worker 已结束，待验收" (never
                         passed/failed). Offline: reads session logs directly.
                         Silent-worker net: past M minutes (default 3) and after N
                         consecutive sightings (default 2) it queues the forced
                         `fleetd report` reminder to the worker and tells the lead
  digest [--since ISO] [--json] [--minutes N]
                         list completed/failed/blocked/new-output changes since
                         the last digest (or the explicit timestamp)
  overview [--json] [--write]
                         工作区总览（≤800 字）：每个工作区一行（正在做什么 / 是否需要你 /
                         下一步）+ 跨工作区待办 ≤5 条；--write 覆盖 state\\overview.md
  next [--limit N] [--json]
                         极简：只列 3 条「现在就该问用户 / 就该派」，不排队、不做依赖图
  brief [--json]        接班简报（≤1200 字）：当前在忙 / 各工作区 / 待决策 / 硬规矩；
                         可直接作为新总监工会话的首条消息
  patrol [--minutes N] [--json] [--task T07] [--dry-run]
                         detect blocked/stalled workers and remind the commander
                         about completed/blocked cards nobody reported;
                         --dry-run only prints (no ledger, no relay write)
  parse-reports          scan today's session logs and upsert `**汇报 · T01 …**` blocks into state.json
  parse-reports --watch  same, every --interval seconds (default 3), so parser edits need no DSH restart

Why `parse-reports` lives here: the DSH host used to subscribe to `session/event` and
parse report blocks in-process, so every rule tweak needed a DSH restart. The host now
keeps only the stable routes (`/fleet/api/state`, health, relay, briefing) and the file
bridge; this sidecar owns the report parser. It never overwrites a card written by
`report` (`source="fleetd-report"`): the watch log prints `skipped_report_source=<n>`
so the migration is observable.

Files owned by this command (all under `<fleet home>`, default `~/.dsh/fleetcord`):
  state.json          task table; written atomically (tmp + rename) under `state.lock`
                      by both `report` and `parse-reports`
  parse-offsets.json  per-session byte offset + pending line + size/mtime (incremental scan)
  report-authority.json  sidecar-owned "this card was written by `report`" ledger; the DSH
                      host never reads or rewrites it, so the parser's skip rule survives a
                      host state round-trip that drops unknown task fields
  state.lock          advisory cross-process lock for state writes (OS lock, auto-released)
  parse.lock          advisory lock so two scans cannot process the same bytes twice
  heartbeat.json      watcher-owned liveness proof (pid/creation time/loop time); the audit
                      tools and sidecar-watchdog read it instead of the stdout log mtime
  spawn-queue.jsonl   `spawn` writes one request line here; the host plugin drains it
  spawn-result.jsonl  the host plugin appends one result line per request (`spawn` reads it)
  spawn-dead.jsonl    host-side dead-letter for unparsable spawn lines (diagnostics only)
  relay-queue.jsonl   report/turn-end wake-ups for the commander; the host plugin
                      drains it and wakes that session on its next turn
  report-notify.jsonl append-only dedupe ledger for those wake-ups: one line per
                      taskId:round (pending|sent|dead), last line for a key wins
  relay-wake.jsonl    host-owned turn-end ledger; read here so the host and this
                      sidecar claim the same taskId:round key exactly once
  relay-dead.jsonl    wake-ups that exhausted MAX_NOTIFY_ATTEMPTS (shared with the host)

Environment overrides (see also ~/.config/fleetcord/config.json):
  FLEET_CONFIG   config file (default ~/.config/fleetcord/config.json)
  DSH_HOME       DSH base dir (default ~/.dsh); default state lives in <DSH_HOME>/fleetcord
  FLEET_HOME     override the fleetcord state directory
  FLEET_WORKSPACE override the workspace root used by overview/brief
  FLEET_SESSIONS override the session-log directory (default <DSH_HOME>/sessions)
  FLEET_TARGETS  override the alias table (default <FLEET_HOME>/targets.json)
  FLEET_LOCK_TIMEOUT  seconds `report` waits for state.lock (default 10)
"""
import argparse
import base64
import contextlib
import datetime
import glob
import hashlib
import hmac
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import zstandard as zstd

try:
    import fleet_identity
except ImportError:  # a single-file copy still supports register/send/spawn/report
    fleet_identity = None


def lifecycle():
    """Lazy import of the lifecycle rules (`fleet_lifecycle`), passing `fd=self`.

    Deferred on purpose: `fleet_lifecycle` never imports `fleetd` at module load,
    so `python tools\\fleetd.py` stays a single script (no double-loaded module)
    while `fleetd gc`, the watch loop and the tests share one rule set.
    """
    import fleet_lifecycle
    return fleet_lifecycle

FLEET_CONFIG_ENV = "FLEET_CONFIG"
DEFAULT_CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".config", "fleetcord", "config.json")


def _load_fleet_config():
    """Read `~/.config/fleetcord/config.json` (or $FLEET_CONFIG); never raise."""
    path = os.environ.get(FLEET_CONFIG_ENV) or DEFAULT_CONFIG_PATH
    try:
        with open(os.path.expanduser(path), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


CONFIG = _load_fleet_config()


def config_get(section, key, default=None):
    """`config_get("tracker", "url")` with empty strings treated as unset."""
    value = CONFIG.get(section)
    if isinstance(value, dict):
        candidate = value.get(key)
        if candidate is not None and candidate != "":
            return candidate
    return default


def _config_path(section, key, default=""):
    value = config_get(section, key, default)
    return os.path.expanduser(str(value)) if value else ""


DSH_HOME = os.path.expanduser(
    str(os.environ.get("DSH_HOME") or _config_path("runner", "dsh_home") or "~/.dsh"))
HOME = os.path.expanduser(
    str(os.environ.get("FLEET_HOME") or _config_path("core", "home")
        or os.path.join(DSH_HOME, "fleetcord")))
SESSIONS = os.path.expanduser(
    str(os.environ.get("FLEET_SESSIONS") or _config_path("runner", "sessions_dir")
        or os.path.join(DSH_HOME, "sessions")))
QUEUE = os.path.join(HOME, "relay-queue.jsonl")
RELAY_LOG = os.path.join(HOME, "relay-log.jsonl")
# New-Session bridge (B′): fleetd writes spawn requests, the host plugin drains
# them and appends results. Independent files from the relay queue on purpose.
SPAWN_QUEUE = os.path.join(HOME, "spawn-queue.jsonl")
SPAWN_RESULT = os.path.join(HOME, "spawn-result.jsonl")
# Alias reservations that still wait for a durable spawn receipt; every fleetd
# command reconciles them so a late spawn/expired cannot leak an alias forever.
SPAWN_PENDING = os.path.join(HOME, "spawn-pending.jsonl")
MAX_SPAWN_PROMPT = 64 * 1024
MAX_SPAWN_TITLE = 200
SPAWN_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
TARGETS_FILE = os.environ.get("FLEET_TARGETS") or os.path.join(HOME, "targets.json")

STATE_FILE = "state.json"
OFFSETS_FILE = "parse-offsets.json"
STATE_LOCK_FILE = "state.lock"
PARSE_LOCK_FILE = "parse.lock"
HEARTBEAT_FILE = "heartbeat.json"
WATCH_LOCK_FILE = "watcher.lock"
WATCH_STOP_FILE = "watcher.stop"
WATCH_ALIAS = "parse-reports"


def state_path():
    return os.path.join(HOME, STATE_FILE)


def offsets_path():
    return os.path.join(HOME, OFFSETS_FILE)


def state_lock_path():
    return os.path.join(HOME, STATE_LOCK_FILE)


def parse_lock_path():
    return os.path.join(HOME, PARSE_LOCK_FILE)


def heartbeat_path():
    return os.path.join(HOME, HEARTBEAT_FILE)


def watch_lock_path():
    return os.path.join(HOME, WATCH_LOCK_FILE)


def watch_stop_path():
    return os.path.join(HOME, WATCH_STOP_FILE)


def write_watch_heartbeat(cycle, interval, state="running", result=None, error=None,
                          started_epoch=None):
    """Write this watcher's own liveness proof.

    Identity is the file the watcher writes itself (``fleet_identity``): pid +
    process creation time + loop time, under this ``FLEET_HOME``. No tool needs
    to sniff the global process table or stdout redirection.
    """
    if fleet_identity is None:
        return  # standalone copy: no identity file (one manual restart is documented)
    extra = None
    if result is not None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        summary = (
            "[%s] #%d sessions=%d read=%d events=%d reports=%d state_written=%s "
            "skipped_report_source=%d"
            % (stamp, cycle, result.get("session_files", 0), result.get("files_read", 0),
               result.get("events", 0), result.get("reports", 0),
               "yes" if result.get("state_written") else "no",
               int(result.get("skipped_report_source") or 0))
        )
        extra = {
            "summary": summary,
            "sessions": int(result.get("session_files") or 0),
            "filesRead": int(result.get("files_read") or 0),
            "events": int(result.get("events") or 0),
            "reports": int(result.get("reports") or 0),
            "stateWritten": bool(result.get("state_written")),
        }
    if error:
        extra = dict(extra or {})
        extra["error"] = str(error)[:500]
    payload = fleet_identity.build_identity(
        WATCH_ALIAS, "watcher", HOME, os.path.abspath(__file__),
        pid=os.getpid(), cycle=cycle, interval_seconds=interval,
        state=state, extra=extra, created_at_epoch=started_epoch,
    )
    try:
        fleet_identity.write_json_atomic(heartbeat_path(), payload)
    except OSError:
        pass  # liveness evidence must never break the parser


def mark_watch_stopped(cycle, interval, started_epoch):
    """Clean exit: mark the heartbeat stopped, and drop a stale stop request."""
    write_watch_heartbeat(cycle, interval, state="stopped", started_epoch=started_epoch)
    try:
        os.unlink(watch_stop_path())
    except OSError:
        pass


class FleetdError(Exception):
    """Fatal, operator-actionable failure (bad state file, lock timeout, ...)."""


def load_targets():
    try:
        with open(TARGETS_FILE, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError:
        return {}


def resolve_target(name, targets):
    key = name.strip()
    if key.lower() in targets:
        return targets[key.lower()]
    for alias, session_id in targets.items():
        if alias.lower() == key.lower():
            return session_id
    if key.startswith("session-") or len(key) >= 30:
        return key
    raise SystemExit("unknown target: %s (run `fleetd targets`)" % name)


def session_key(session_id):
    """`session-<uuid>` and a bare `<uuid>` name the same Session (host/client agree)."""
    return session_id[8:] if session_id.startswith("session-") else session_id


def find_session_file(session_id):
    key = session_key(session_id)
    for path in glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd")):
        if session_key(os.path.basename(os.path.dirname(path))) == key:
            return path
    return None


def text_of(content, limit):
    if isinstance(content, str):
        return content[:limit]
    parts = []
    try:
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
    except TypeError:
        pass
    return ("\n".join(parts))[:limit]


def tail_events(path, want_front=0, want_back=0):
    """Stream a multi-frame zstd session log; keep the last `want_back` events."""
    decompressor = zstd.ZstdDecompressor()
    tail = []
    with open(path, "rb") as handle:
        with decompressor.stream_reader(handle) as reader:
            buf = b""
            while True:
                chunk = reader.read(1 << 16)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        tail.append(json.loads(line.decode("utf-8", "replace")))
                    except ValueError:
                        continue
                    if len(tail) > 80:
                        tail = tail[-80:]
    return tail


def command_status(_args):
    targets = load_targets()
    for alias in sorted(targets):
        session_id = targets[alias]
        path = find_session_file(session_id)
        if path is None:
            print("%s  (log not found)  %s" % (alias, session_id))
            continue
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%H:%M:%S")
        events = tail_events(path)
        last_assistant = ""
        last_kind = ""
        for event in events:
            kind = event.get("type") or ""
            if kind:
                last_kind = kind
            if kind == "assistant/message":
                snippet = text_of((((event.get("data") or {}).get("message") or {}).get("content")), 160)
                if snippet.strip():
                    last_assistant = snippet.replace("\n", " ")
        print("%s  %s  last=%s  %s" % (alias, mtime, last_kind, last_assistant))
    return 0


SEND_STEER_TIMEOUT_SECONDS = 5.0


def _send_via_steer(session_id, text, timeout=SEND_STEER_TIMEOUT_SECONDS):
    """Deliver into the target's live turn through DSH's native `mode=steer`.

    Returns `(token, detail)` when DSH accepted the steer request, and
    `(None, reason)` when the caller must fall back to the relay queue. The
    queue is the old behaviour (delivered on the next turn), so a failed steer
    never loses the message: it only costs one turn of latency.
    """
    token = uuid.uuid4().hex[:12]
    message_text = "%s\n[fleetd-send %s]" % (text, token)
    base_url = dsh_base_url(None)
    try:
        row = dsh_session_row(session_id, base_url=base_url, timeout=timeout)
    except DshApiError as exc:
        return None, "DSH API unavailable: %s" % exc
    if row is None:
        return None, "session is not live in DSH (closed, or never resumed)"
    if _session_row_active_questions(row):
        return None, "session is blocked on an interactive question"
    try:
        if _pending_question_events(session_id):
            return None, "session has an unanswered ask_user_question"
    except Exception:  # noqa: BLE001 - evidence read must never block delivery
        pass
    request = {
        "requestId": DSH_PROMPT_REQUEST_PREFIX + token,
        "sessionId": session_id,
        "mode": "steer",
        "content": [{"type": "text", "text": message_text}],
    }
    try:
        dsh_rpc("session/prompt", {"request": request}, base_url=base_url)
    except DshApiError as exc:
        return None, "steer rejected: %s" % exc
    return token, "steer"


def command_send(args):
    targets = load_targets()
    session_id = resolve_target(args.target, targets)
    text = " ".join(args.text).strip()
    if text == "":
        raise SystemExit("text is empty")
    if not getattr(args, "queue", False):
        token, detail = _send_via_steer(session_id, text)
        if token is not None:
            print("steered -> %s (%s): %s" % (args.target, session_id[:18], text[:80]))
            print("delivered into the current turn (mode=steer); token=%s" % token)
            try:
                _append_jsonl(interject_log_path(), {
                    "schema": INTERJECT_SCHEMA,
                    "at": iso_now(),
                    "completedAt": iso_now(),
                    "target": args.target,
                    "sessionId": session_id,
                    "text": text,
                    "token": token,
                    "midTurn": True,
                    "degraded": False,
                    "path": "steer",
                    "api": {"available": True, "error": None},
                    "result": {"ok": True, "accepted": True},
                })
            except Exception:  # noqa: BLE001 - logging must not fail a delivery
                pass
            return 0
        print("steer unavailable (%s); falling back to the relay queue" % detail)
    os.makedirs(HOME, exist_ok=True)
    record = {
        "id": "fleetd-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S%f"),
        "sessionId": session_id,
        "text": text,
    }
    with open(QUEUE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print("queued -> %s (%s): %s" % (args.target, session_id[:18], text[:80]))
    print(
        "not delivered yet: the host retries while the target has no live session; "
        "`fleetd log` shows attempts and `relay-dead.jsonl` holds lines that expired"
    )
    return 0


def command_log(args):
    if not os.path.exists(RELAY_LOG):
        print("no relay log yet")
        return 0
    with open(RELAY_LOG, "r", encoding="utf-8") as handle:
        lines = handle.readlines()
    for line in lines[-args.lines:]:
        sys.stdout.write(line)
    return 0


def command_targets(_args):
    for alias, session_id in sorted(load_targets().items()):
        print("%s  %s" % (alias, session_id))
    return 0


def write_targets(targets):
    """Atomically replace targets.json with a per-writer temp file."""
    os.makedirs(os.path.dirname(TARGETS_FILE), exist_ok=True)
    tmp = "%s.tmp-%d-%s" % (TARGETS_FILE, os.getpid(), uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(targets, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp, TARGETS_FILE)


def register_alias(alias, session_id, force=False):
    """Add one alias to targets.json; existing entries are never rewritten.

    With --force the alias is moved to the new session / the session is moved to
    the new alias. Without it a conflicting alias or an already registered
    session is an operator error (never a silent rename).
    """
    alias = alias.strip().lower()
    if alias == "":
        raise SystemExit("alias is empty")
    # Same lock as state writes: two parallel spawn/register calls must not
    # read the same targets.json and overwrite each other's new alias.
    with file_lock(TARGETS_FILE + ".lock"):
        previous = load_targets()
        targets = dict(previous)
        for existing_alias, existing_id in targets.items():
            if existing_alias.lower() == alias:
                if existing_id == session_id:
                    # Retrying the printed command re-uses the same reserved
                    # session id; that is the recovery path, not a conflict.
                    return previous, targets
                if not force:
                    raise SystemExit(
                        "alias %s already points to %s (use --force to move it)"
                        % (existing_alias, existing_id[:18])
                    )
            if existing_id == session_id and existing_alias.lower() != alias and not force:
                raise SystemExit(
                    "session already registered as %s (use --force to rename)"
                    % existing_alias
                )
            if existing_id == session_id and existing_alias.lower() != alias:
                del targets[existing_alias]
                break
        targets[alias] = session_id
        write_targets(targets)
    return previous, targets


def bind_alias(alias, session_id, expected=None):
    """Point an alias at a Session; `expected` rejects an operator-rebound alias."""
    with file_lock(TARGETS_FILE + ".lock"):
        targets = load_targets()
        current = targets.get(alias)
        if expected is not None and current is not None and current != expected:
            return False
        targets[alias] = session_id
        write_targets(targets)
    return True


def rollback_alias_reservation(alias, session_id, previous, expected=None):
    """Undo a failed spawn's alias reservation; later writers' entries are kept."""
    with file_lock(TARGETS_FILE + ".lock"):
        targets = load_targets()
        current = targets.get(alias)
        if expected is not None and current is not None and current != expected:
            return False
        if alias in previous:
            targets[alias] = previous[alias]
        else:
            targets.pop(alias, None)
        # --force may have moved this session id out of an older alias name.
        for old_alias, old_id in previous.items():
            if old_alias != alias and old_id == session_id and old_alias not in targets:
                targets[old_alias] = old_id
        write_targets(targets)
    return True


def read_pending():
    try:
        with open(SPAWN_PENDING, "r", encoding="utf-8") as handle:
            return [item for item in (json.loads(line) for line in handle if line.strip()) if isinstance(item, dict)]
    except (OSError, ValueError):
        return []


def write_pending(records):
    os.makedirs(os.path.dirname(SPAWN_PENDING), exist_ok=True)
    tmp = "%s.tmp-%d-%s" % (SPAWN_PENDING, os.getpid(), uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(tmp, SPAWN_PENDING)


def upsert_pending(entry):
    """Keep one reservation per alias; a retry replaces it but keeps the first snapshot."""
    with file_lock(SPAWN_PENDING + ".lock"):
        records = [item for item in read_pending() if item.get("alias") != entry.get("alias")]
        records.append(entry)
        write_pending(records)


def drop_pending(request_id):
    with file_lock(SPAWN_PENDING + ".lock"):
        write_pending([item for item in read_pending() if item.get("requestId") != request_id])


def drop_pending_alias(alias, session_id=None):
    """An operator rebind retires reservations for the old alias and the Session."""
    key = session_key(session_id) if session_id is not None else None
    with file_lock(SPAWN_PENDING + ".lock"):
        write_pending([
            item for item in read_pending()
            if item.get("alias") != alias
            and (key is None or session_key(item.get("sessionId") or "") != key)
        ])


def read_spawn_results():
    results = {}
    try:
        with open(SPAWN_RESULT, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("id"):
                    results[record["id"]] = record
    except OSError:
        return {}
    return results


# Failures that prove no Session was created; only those reclaim a reservation.
NOT_CREATED_CODES = ("spawn/expired", "spawn/create-failed", "spawn/cwd-not-found",
                     "spawn/cwd-conflict", "spawn/invalid-request")


def reconcile_spawn_pending(now=None):
    """Settle alias reservations against durable spawn receipts (and expiry)."""
    with file_lock(SPAWN_PENDING + ".lock"):
        pending = read_pending()
        if not pending:
            return
        results = read_spawn_results()
        now = time.time() if now is None else now
        keep = []
        for entry in pending:
            session_id = entry.get("sessionId")
            result = results.get(entry.get("requestId"))
            if result is not None:
                if result.get("ok"):
                    bind_alias(entry["alias"], result.get("sessionId") or session_id, expected=session_id)
                elif result.get("code") in NOT_CREATED_CODES:
                    rollback_alias_reservation(entry["alias"], session_id, entry.get("previous") or {}, expected=session_id)
                else:
                    actual = result.get("sessionId")
                    if actual and actual != session_id and bind_alias(entry["alias"], actual, expected=session_id):
                        continue
                    keep.append(entry)
                continue
            # A session log proves delivery even without a receipt; a bare past
            # deadline proves the host will reject the request from now on.
            if find_session_file(session_id or "") is not None:
                bind_alias(entry["alias"], session_id, expected=session_id)
            elif now >= float(entry.get("deadline") or 0) + 60:
                rollback_alias_reservation(entry["alias"], session_id, entry.get("previous") or {}, expected=session_id)
            else:
                keep.append(entry)
        write_pending(keep)


def command_register(args):
    """Register an existing DSH session under an alias so `send` can address it.

    Only validates and updates the alias table (targets.json); it does not create
    the session — the session must already exist under <DSH_HOME>/sessions.
    """
    session_id = args.session_id.strip()
    if not (session_id.startswith("session-") or len(session_id) >= 30):
        raise SystemExit("not a DSH session id: %s" % session_id)
    if find_session_file(session_id) is None:
        raise SystemExit(
            "session log not found: %s (looked under %s)" % (session_id, SESSIONS)
        )
    register_alias(args.alias, session_id, force=args.force)
    # An operator rebind wins over any stale spawn reservation for this alias.
    drop_pending_alias(args.alias.strip().lower(), session_id)
    alias = args.alias.strip().lower()
    print("registered %s -> %s" % (alias, session_id))
    print("next: fleetd send %s <task text>" % alias)
    return 0


# ---------------------------------------------------------------------------
# New-Session bridge (B′)
#
# fleetd cannot call the host's HTTPS routes (they are fenced by the signed
# connection cookie), so it appends one request line to `spawn-queue.jsonl`.
# The fleetcord host plugin drains that file, calls the internal
# `sessionController` service (create -> resolveAgent -> rename -> prompt) and
# appends one result line to `spawn-result.jsonl`. This process waits for that
# line, verifies the session log became addressable, then reuses `register`.
# ---------------------------------------------------------------------------

def _utf16_len(value):
    """The host validates JS string.length, so count UTF-16 code units."""
    return len(value.encode("utf-16-le")) // 2


def build_spawn_request(alias, cwd, title, prompt, session_id=None, request_id=None):
    """Validate one spawn request and return the JSONL record."""
    alias = alias.strip().lower()
    if not SPAWN_ALIAS_RE.match(alias):
        raise SystemExit("alias must match [a-z0-9][a-z0-9_-]{0,31}: %s" % alias)
    cwd_path = os.path.abspath(os.path.expanduser(cwd))
    if not os.path.isdir(cwd_path):
        raise SystemExit("cwd is not a directory: %s" % cwd_path)
    title = title.strip()
    if title == "":
        raise SystemExit("title is empty")
    if _utf16_len(title) > MAX_SPAWN_TITLE:
        raise SystemExit("title is too long (max %d chars)" % MAX_SPAWN_TITLE)
    prompt = prompt.strip()
    if prompt == "":
        raise SystemExit("prompt is empty")
    if _utf16_len(prompt) > MAX_SPAWN_PROMPT:
        raise SystemExit(
            "prompt is too long (%d chars; max %d)" % (_utf16_len(prompt), MAX_SPAWN_PROMPT)
        )
    session_id = (session_id or "").strip()
    if session_id == "":
        session_id = "session-" + str(uuid.uuid4())
    elif not (session_id.startswith("session-") or re.fullmatch(r"[0-9a-fA-F-]{36}", session_id)):
        raise SystemExit("session id must be a UUID or start with session-: %s" % session_id)
    request_id = request_id or (
        "spawn-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    )
    return {
        "id": request_id,
        "alias": alias,
        "cwd": cwd_path,
        "title": title,
        "prompt": prompt,
        "sessionId": session_id,
        "createdAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def append_spawn_request(request):
    os.makedirs(HOME, exist_ok=True)
    line = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
    # One locked, single write: parallel spawns (different aliases) must not
    # interleave or lose a long request line.
    with file_lock(SPAWN_QUEUE + ".lock"):
        with open(SPAWN_QUEUE, "ab") as handle:
            handle.write(line)
            handle.flush()


def read_new_jsonl(path, offset):
    """Read complete JSONL records appended after `offset`; returns (offset, records).

    A partial trailing line is left for the next poll, so a reader that races an
    append never parses half a record.
    """
    if not os.path.exists(path):
        return offset, []
    size = os.path.getsize(path)
    if size < offset:
        offset = 0
    if size == offset:
        return offset, []
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read()
    end = data.rfind(b"\n")
    if end < 0:
        return offset, []
    consumed = end + 1
    records = []
    for raw in data[:consumed].split(b"\n"):
        raw = raw.strip()
        if raw == b"":
            continue
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            records.append(value)
    return offset + consumed, records


def wait_spawn_result(request_id, start_offset, timeout, poll=0.3):
    """Wait for the host's result line whose id matches; None on timeout."""
    deadline = time.monotonic() + timeout
    offset = start_offset
    while True:
        offset, records = read_new_jsonl(SPAWN_RESULT, offset)
        for record in records:
            if record.get("id") == request_id:
                return record
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(poll, 0.05))


def wait_session_log(session_id, timeout, poll=0.3):
    """Wait until `register` can address this session (its log file exists)."""
    deadline = time.monotonic() + timeout
    while True:
        if find_session_file(session_id) is not None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(poll, 0.05))


def _reject_spawn_alias_conflict(targets, alias, session_id, force):
    if force:
        return
    alias = alias.lower()
    for existing_alias, existing_id in targets.items():
        if existing_alias.lower() == alias:
            if existing_id == session_id:
                return
            raise SystemExit(
                "alias %s already points to %s (use --force to move it)"
                % (existing_alias, existing_id[:18])
            )
        if existing_id == session_id:
            raise SystemExit(
                "session already registered as %s (use --force to rename)"
                % existing_alias
            )


def _spawn_result_payload(request, result):
    return {
        "ok": bool(result.get("ok")),
        "code": result.get("code"),
        "message": result.get("message"),
        "sessionId": result.get("sessionId") or request["sessionId"],
        "title": result.get("title") or request["title"],
        "cwd": request["cwd"],
        "requestId": request["id"],
        "targetsFile": TARGETS_FILE,
    }


REPORT_CLAUSE_MARK = "【交付硬性要求】"
REPORT_CLAUSE_PLACEHOLDER = "<Txx>"
# Injected verbatim at the top of the first prompt. Every spawned worker must
# report or the round is treated as undelivered: without this, a worker that
# only writes a text summary leaves its card running and the commander has to
# sweep manually.
REPORT_CLAUSE_TEMPLATE = (
    "【交付硬性要求】任务结束时必须执行 python tools/fleetd.py report --task %s "
    "--status <...> --acceptance <N/M> --note <...>，否则本轮按「未交付」处理，不进验收队列。"
)
SPAWN_TASK_ALIAS_RE = re.compile(r"^t-?(\d{1,4})$", re.IGNORECASE)
SPAWN_TASK_TITLE_RE = re.compile(r"(?<![A-Za-z0-9])T-?(\d{1,4})(?![0-9])", re.IGNORECASE)


def derive_spawn_task_id(explicit, alias, title):
    """Return (task_id | None, source): explicit --task > alias > title.

    `None` means nothing identified a card; the clause then keeps `<Txx>` and
    `spawn` prints a hint instead of guessing a task id that does not exist.
    """
    if isinstance(explicit, str) and explicit.strip() != "":
        return normalize_task_id(explicit), "explicit"
    match = SPAWN_TASK_ALIAS_RE.match((alias or "").strip())
    if match is not None:
        return "T" + match.group(1), "alias"
    match = SPAWN_TASK_TITLE_RE.search(title or "")
    if match is not None:
        return "T" + match.group(1), "title"
    return None, "none"


def report_clause(task_id):
    return REPORT_CLAUSE_TEMPLATE % (task_id or REPORT_CLAUSE_PLACEHOLDER)


def inject_report_clause(prompt, task_id):
    """Prepend the delivery clause once; an already-claused prompt is untouched."""
    if REPORT_CLAUSE_MARK in prompt[:200]:
        return prompt
    return report_clause(task_id) + "\n\n" + prompt.lstrip()


def command_spawn(args):
    """Create a session through the host plugin, register it, deliver the prompt.

    Exit codes: 0 success; 3 the host reported a spawn failure; 4 no result
    before --timeout (host/plugin not draining); 5 the session never became
    addressable (no session log for `register`).
    """
    prompt = args.prompt
    if args.prompt_file is not None:
        if args.prompt is not None:
            raise SystemExit("use --prompt or --prompt-file, not both")
        # utf-8-sig tolerates Windows editors that still write a BOM.
        with open(args.prompt_file, "r", encoding="utf-8-sig") as handle:
            prompt = handle.read()
    if prompt is None:
        raise SystemExit("--prompt or --prompt-file is required")

    task_id, task_source = derive_spawn_task_id(
        getattr(args, "task", None), args.alias, args.title)
    no_clause = bool(getattr(args, "no_report_clause", False))
    if not no_clause:
        prompt = inject_report_clause(prompt, task_id)
    clause = {
        "injected": not no_clause,
        "taskId": None if no_clause else (task_id or REPORT_CLAUSE_PLACEHOLDER),
        "source": "off" if no_clause else task_source,
    }
    if not no_clause and task_id is None:
        print("spawn: task id not derived from alias/title; the clause uses %s — "
              "pass --task Txx or edit the prompt" % REPORT_CLAUSE_PLACEHOLDER, file=sys.stderr)

    request = build_spawn_request(
        args.alias, args.cwd, args.title, prompt,
        session_id=getattr(args, "reuse_session_id", None),
        request_id=getattr(args, "request_id", None),
    )
    # The host must not create the Session after this deadline: by then the CLI
    # has already given up and reported (or kept the alias as unknown).
    deadline = time.time() + args.timeout
    request["expiresAt"] = (
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=args.timeout)
    ).isoformat()

    if args.dry_run:
        _reject_spawn_alias_conflict(load_targets(), request["alias"], request["sessionId"], args.force)
        payload = {"ok": True, "dryRun": True, "queue": SPAWN_QUEUE, "request": request,
                   "reportClause": clause}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("dry-run: would append to %s" % SPAWN_QUEUE)
            if no_clause:
                print("report clause: off (--no-report-clause)")
            else:
                print("report clause: task=%s (from %s)" % (clause["taskId"], task_source))
            print("----- first prompt (%d chars, %d UTF-16 units) -----"
                  % (len(prompt), _utf16_len(prompt)))
            print(prompt)
            print("----- end of first prompt -----")
            print(json.dumps({key: value for key, value in request.items() if key != "prompt"},
                             ensure_ascii=False))
        return 0

    # Reserve the alias before any host side effect: a concurrent spawn of the
    # same alias fails here instead of creating a second Session.
    previous, _ = register_alias(request["alias"], request["sessionId"], force=args.force)
    # A retry of the same reservation must roll back to the state before the
    # FIRST attempt, otherwise the reservation itself is restored as "old value".
    earlier = next((item for item in read_pending()
                    if item.get("alias") == request["alias"] and item.get("sessionId") == request["sessionId"]), None)
    if earlier is not None and "previous" in earlier:
        previous = earlier["previous"]
    try:
        upsert_pending({
            "alias": request["alias"],
            "sessionId": request["sessionId"],
            "requestId": request["id"],
            "deadline": deadline,
            "previous": previous,
        })
    except OSError:
        # The reservation cannot be tracked; drop it instead of leaving a dangling alias.
        rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                   expected=request["sessionId"])
        raise

    start_offset = os.path.getsize(SPAWN_RESULT) if os.path.exists(SPAWN_RESULT) else 0
    try:
        append_spawn_request(request)
    except OSError:
        # The queue write failed, so nothing can be drained: drop the reservation,
        # but never clobber an alias an operator rebound in the meantime.
        if not rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                          expected=request["sessionId"]):
            print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                  file=sys.stderr)
        drop_pending(request["id"])
        raise
    if not args.json:
        print("queued spawn %s -> %s (cwd=%s)" % (request["alias"], request["sessionId"], request["cwd"]))
        print("waiting for the host to create the session (timeout %ds)..." % args.timeout, flush=True)

    result = wait_spawn_result(request["id"], start_offset, args.timeout, args.poll)
    if result is None:
        # A late result may still land just after the CLI deadline; consume it so
        # a spawn/expired line can reclaim the reservation instead of leaking it.
        result = wait_spawn_result(request["id"], start_offset, 1.0, args.poll)
    if result is None:
        message = (
            "no spawn result for %s within %ds; %s was not drained"
            % (request["id"], args.timeout, SPAWN_QUEUE)
        )
        # No result is not proof of failure: the host may have delivered it and
        # lost the receipt. Keep the alias; the printed retry is idempotent for
        # the same session id, so the operator can recover in place.
        if args.json:
            print(json.dumps({"ok": False, "code": "wait/timeout", "message": message, "request": request},
                             ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % message, file=sys.stderr)
            print("  check: DSH is running with the rebuilt fleetcord plugin (spawn-queue support); "
                  "restart DSH once after deploy.", file=sys.stderr)
            print("  retry (idempotent): fleetd spawn %s --cwd %s --title %s --prompt ... --reuse-session-id %s"
                  % (request["alias"], shlex.quote(request["cwd"]), shlex.quote(request["title"]),
                     request["sessionId"]),
                  file=sys.stderr)
            print("  result unknown (the host may have delivered it): alias %s kept"
                  % request["alias"], file=sys.stderr)
        return 4

    if not result.get("ok"):
        code = result.get("code") or "spawn/unknown"
        message = result.get("message") or ""
        payload = _spawn_result_payload(request, result)
        payload["reportClause"] = clause
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("spawn failed [%s]: %s" % (code, message), file=sys.stderr)
            if payload["sessionId"]:
                print("  session id: %s" % payload["sessionId"], file=sys.stderr)
            if code not in NOT_CREATED_CODES and code != "spawn/unsupported-host":
                print("  a Session may exist: alias %s kept" % request["alias"], file=sys.stderr)
                print("  reuse it: --reuse-session-id %s" % payload["sessionId"], file=sys.stderr)
        # Only codes that prove no Session was created may drop the reservation.
        if code in NOT_CREATED_CODES or code == "spawn/unsupported-host":
            if not rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                              expected=request["sessionId"]):
                print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                      file=sys.stderr)
            drop_pending(request["id"])
        elif payload["sessionId"] and payload["sessionId"] != request["sessionId"]:
            # create returned a different Session id: keep the alias addressable.
            drop_pending(request["id"])
            if bind_alias(request["alias"], payload["sessionId"], expected=request["sessionId"]):
                print("  alias %s bound to the actual Session: %s" % (request["alias"], payload["sessionId"]),
                      file=sys.stderr)
            else:
                print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                      file=sys.stderr)
        return 3

    session_id = result.get("sessionId") or request["sessionId"]
    if not wait_session_log(session_id, args.address_timeout, args.poll):
        message = "session %s was created but its log did not appear within %ds (%s)" % (
            session_id, args.address_timeout, SESSIONS,
        )
        if args.json:
            print(json.dumps({"ok": False, "code": "wait/not-addressable", "message": message,
                              "request": request, "sessionId": session_id}, ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % message, file=sys.stderr)
            print("  the prompt may still be accepted; alias %s kept" % request["alias"], file=sys.stderr)
            print("  register it manually once the log appears: fleetd register %s %s"
                  % (request["alias"], session_id), file=sys.stderr)
        return 5

    payload = _spawn_result_payload(request, result)
    payload["reportClause"] = clause
    if not bind_alias(request["alias"], session_id, expected=request["sessionId"]):
        drop_pending(request["id"])
        payload["ok"] = False
        payload["code"] = "spawn/alias-not-bound"
        payload["message"] = "alias %s was rebound meanwhile; the Session was not registered" % request["alias"]
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("spawn: Session %s was created but alias %s was rebound by an operator"
                  % (session_id, request["alias"]), file=sys.stderr)
            print("  not registered; use the session id directly: fleetd send %s <task text>" % session_id,
                  file=sys.stderr)
        return 3
    reconcile_spawn_pending()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("spawned %s -> %s" % (request["alias"], session_id))
        print("  title: %s" % payload["title"])
        print("  cwd:   %s" % request["cwd"])
        if clause["injected"]:
            print("  report clause: task=%s (from %s)" % (clause["taskId"], clause["source"]))
        else:
            print("  report clause: off (--no-report-clause)")
        print("  registered in %s" % TARGETS_FILE)
        print("  next:  fleetd send %s <task text>" % request["alias"])
    return 0



# ---------------------------------------------------------------------------
# Report parser (ported 1:1 from packages/fleetcord/src/index.ts)
#
# Semantics that must stay byte-compatible with the host implementation:
#   heading  `**汇报 · T01 标题** · `状态` · 时间`
#   fields   **结论** / **验收** / **证据** / **下一步** / **会话**, tolerating
#            `- `, `* `, `• ` and `1. ` / `1) ` list markers.
#   status   待拍板/需决策 → needs_decision; 失败/无法通过/中断 → failed;
#            已暂停/暂停 → paused; 未通过/返工 (negations stripped) → rework;
#            failed count > 0 → verifying; 通过/已交付/完成 → passed;
#            otherwise running.
#   counts   "N 项通过 / M 项未过" wins, else ✅✔✓ and ❌✖✗× symbol counts.
#   round    only 证据 (or 验收) may name it — 下一步 often names the NEXT round.
#   worker   only an explicit 会话 line, `session-…` or a bare subagent UUID.
#   reporter the session whose log emitted the block; never a worker guess.
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^\s*\*\*汇报\s*·\s*([A-Za-z]+-?\d+)\s+([^*]+?)\*\*(.*)$")
FIELD_MARKER_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
BACKTICK_RE = re.compile(r"`([^`]*)`")
PASSED_COUNT_RE = re.compile(r"(\d+)\s*项通过")
FAILED_COUNT_RE = re.compile(r"(\d+)\s*项未过")
PASSED_SYMBOLS_RE = re.compile(r"[✅✔✓]")
FAILED_SYMBOLS_RE = re.compile(r"[❌✖✗×]")
ROUND_RE = re.compile(r"第\s*(\d+)\s*轮")
WORKER_RE = re.compile(
    r"session-[0-9A-Za-z_-]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
DECISION_RE = re.compile(r"待拍板|需.*决策|待决策|需要决策|需.*拍板|需.*决定")
# An explicit "blocked" status is actionable even when the report also names a
# failed attempt: the commander must unblock, not accept a failure.
BLOCKED_RE = re.compile(r"阻塞|卡住|卡死")
FAILED_RE = re.compile(r"失败|无法完成|已放弃|中断|无法通过|未能通过|没有通过|不能通过")
# An explicit pause outranks a rework/mismatch word: the operator stopped it.
PAUSED_RE = re.compile(r"已暂停|暂停")
REWORK_RE = re.compile(r"未通过|未完成|不通过|返工")
PASSED_RE = re.compile(r"通过|已交付|完成")
NEGATED_DECISION_RE = re.compile(r"(?:无需|无须|不需|不用|不必|不需要)(?:你)?(?:决策|拍板|决定)")
# Allows a long insertion inside one clause, but stops at punctuation, contrast
# words and decision keywords (same character class as the host regex).
NEGATED_REWORK_RE = re.compile(r"(?:无需|无须|不需|不用|不必|不需要)[^，。；;、\n但然却决拍定]*返工")


def report_field(lines, label):
    """First line that starts with `**label**`, list markers tolerated."""
    needle = "**" + label + "**"
    for line in lines:
        stripped = FIELD_MARKER_RE.sub("", line, count=1)
        if not stripped.startswith(needle):
            continue
        return re.sub(r"^[：:]\s*", "", stripped[len(needle):]).strip()
    return None


def report_status(status_text, failed):
    text = status_text or ""
    if DECISION_RE.search(NEGATED_DECISION_RE.sub("", text)):
        return "needs_decision"
    if BLOCKED_RE.search(text):
        return "blocked"
    if FAILED_RE.search(text):
        return "failed"
    if PAUSED_RE.search(text):
        return "paused"
    if REWORK_RE.search(NEGATED_REWORK_RE.sub("", text)):
        return "rework"
    if failed > 0:
        return "verifying"
    if PASSED_RE.search(text):
        return "passed"
    # Unknown status word: stay neutral rather than claiming success.
    return "running"


def parse_reports(text):
    """Parse every complete fixed-format report block in one assistant message."""
    if "汇报" not in text:
        return []
    reports = []
    current = None

    def flush():
        nonlocal current
        if current is None:
            return
        heading, body = current
        current = None
        task_id, raw_title, header_rest = heading.group(1), heading.group(2), heading.group(3)
        acceptance_text = report_field(body, "验收")
        conclusion = report_field(body, "结论")
        next_step = report_field(body, "下一步")
        # Complete with a verdict line, or with both conclusion and next step.
        # Truncated blocks and casual mentions stay plain chat.
        if acceptance_text is None and (conclusion is None or next_step is None):
            return
        status_match = BACKTICK_RE.search(header_rest)
        acceptance = acceptance_text or ""
        passed_match = PASSED_COUNT_RE.search(acceptance)
        failed_match = FAILED_COUNT_RE.search(acceptance)
        passed = int(passed_match.group(1)) if passed_match else len(PASSED_SYMBOLS_RE.findall(acceptance))
        failed = int(failed_match.group(1)) if failed_match else len(FAILED_SYMBOLS_RE.findall(acceptance))
        evidence = report_field(body, "证据") or ""
        round_match = ROUND_RE.search(evidence + " " + acceptance)
        session_text = report_field(body, "会话") or ""
        worker_match = WORKER_RE.search(session_text)
        reports.append({
            "taskId": task_id.upper(),
            "title": raw_title.strip().replace("`", ""),
            "status": report_status(status_match.group(1) if status_match else None, failed),
            "round": int(round_match.group(1)) if round_match else None,
            "workerSessionId": worker_match.group(0) if worker_match else None,
            "conclusion": report_field(body, "结论") or "",
            "nextStep": report_field(body, "下一步") or "",
            "acceptance": {"passed": passed, "failed": failed},
        })

    for line in re.split(r"\r?\n", text):
        heading = HEADING_RE.match(line)
        if heading is not None:
            flush()
            current = (heading, [])
            continue
        if current is not None:
            current[1].append(line)
    flush()
    return reports


def assistant_message_text(event):
    """Model-facing text of an `assistant/message` event (None for other types)."""
    if not isinstance(event, dict) or event.get("type") != "assistant/message":
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    message = data.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts) if parts else None


def upsert_reports(tasks, reports, session_id, now_iso, event_seq=None, index=None, stats=None,
                   respect_reported=True, authority=None):
    """Upsert parsed reports into the task table (host-compatible semantics).

    Cards written by `fleetd report` are the authority for that task: a legacy
    chat block must not overwrite them. The rule matches either the task's
    `source="fleetd-report"` field or the sidecar-owned `report-authority.json`
    ledger (the host's state POST drops unknown task fields, so `source` alone
    is not durable). The skip count lands in `stats["skipped_report_source"]`
    so the watch log shows the migration state (`skipped_report_source=<n>`).
    """
    by_id = {}
    index = session_dir_index() if index is None else index
    if not respect_reported:
        authority = {}
    elif authority is None:
        # Callers that apply several events under one state lock pass the ledger
        # once (`apply_report_events`); tests and one-off calls load it here.
        authority = load_report_authority()
    for task in tasks:
        if isinstance(task, dict) and isinstance(task.get("id"), str):
            by_id[task["id"]] = task
    for report in reports:
        task_id = report["taskId"]
        existing = by_id.get(task_id)
        if respect_reported and existing is not None and (
                existing.get("source") == "fleetd-report"
                or report_authority_covers(authority.get(task_id), existing)):
            if stats is not None:
                stats["skipped_report_source"] = stats.get("skipped_report_source", 0) + 1
            continue
        previous_seq = None
        if existing is not None:
            seq_map_existing = existing.get("lastEventSeqBySession")
            if isinstance(seq_map_existing, dict):
                previous_seq = seq_map_existing.get(session_id)
        # Seq only orders events within one session; equal seq is not stale.
        if previous_seq is not None and event_seq is not None and event_seq < previous_seq:
            continue
        seq_map = {}
        if existing is not None and isinstance(existing.get("lastEventSeqBySession"), dict):
            seq_map = dict(existing["lastEventSeqBySession"])
        if event_seq is not None:
            seq_map[session_id] = event_seq
        existing_round = existing.get("round") if existing is not None else None
        round_value = report.get("round")
        if round_value is None:
            round_value = existing_round if existing_round is not None else 1
        worker = (
            report.get("workerSessionId")
            or (existing.get("workerSessionId") if existing is not None else "")
            or ""
        )
        # The report's 会话 line is the only authority, but a wrong/deleted id
        # must not become a dead jump target: blank it here, and the state-level
        # sanitize pass below covers ids already stored by older writers.
        if index is not None:
            if not valid_worker(worker, reporter=session_id, index=index):
                worker = ""
            else:
                # Store the spelling the session snapshot actually uses.
                worker = index.get(session_key(worker)) or worker
        task = {
            "id": task_id,
            "title": report["title"],
            "workspace": (existing.get("workspace") if existing is not None else "") or "",
            # A report's emitter is normally the commander; only an explicit
            # 会话 field (or a previous binding) sets the worker.
            "workerSessionId": worker,
            "reporterSessionId": session_id,
            "status": report["status"],
            "round": round_value,
            "updatedAt": now_iso,
            "acceptance": dict(report["acceptance"]),
        }
        if seq_map:
            task["lastEventSeqBySession"] = seq_map
        by_id[task_id] = task
    ordered = sorted(by_id.values(), key=lambda item: str(item.get("id", "")))
    if not respect_reported:
        # `--overwrite-reported` restores the legacy writer: the parser owns the
        # whole table again, so the pre-existing 200-card cap applies unchanged.
        return ordered[:200]
    # `fleetd report` is the authority for a card, so the cap only counts
    # chat-parsed cards and never evicts a report-owned one. Before this, a full
    # table plus one new report card lost the report card on the next parser pass
    # (the slice ran over the sorted union of both kinds).
    report_owned = []
    parsed = []
    for task in ordered:
        (report_owned if report_owned_task(task, authority) else parsed).append(task)
    return sorted(report_owned + parsed[:200], key=lambda item: str(item.get("id", "")))


# ---------------------------------------------------------------------------
# Cross-process locks (advisory OS locks; released automatically on exit)
# ---------------------------------------------------------------------------

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - depends on platform
    msvcrt = None
try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - depends on platform
    fcntl = None


@contextlib.contextmanager
def file_lock(path, timeout=10.0):
    """Exclusive advisory lock; raises FleetdError instead of waiting forever.

    Windows uses msvcrt.locking, POSIX uses flock. The lock dies with the
    process, so a crash cannot leave a lock that needs manual cleanup; the file
    itself only carries a human-readable holder line for debugging.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, "a+b")
    acquired = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                if msvcrt is not None:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise FleetdError(
                        "could not acquire %s within %.1fs (another fleetd writer?)" % (path, timeout)
                    )
                time.sleep(0.05)
        try:
            if msvcrt is not None:
                handle.seek(0)
            else:
                handle.seek(0)
            handle.truncate()
            handle.write(("%d %s\n" % (os.getpid(), iso_now())).encode("ascii", "replace"))
            handle.flush()
        except OSError:
            pass  # holder text is diagnostic only
        yield
    finally:
        if acquired:
            try:
                if msvcrt is not None:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


# ---------------------------------------------------------------------------
# State + offsets files
# ---------------------------------------------------------------------------

def iso_now():
    return iso_from_ms(int(time.time() * 1000))


def iso_from_ms(milliseconds):
    """Epoch milliseconds -> JS `Date#toISOString()` shape (UTC, millis)."""
    try:
        milliseconds = int(milliseconds)
        seconds, millis = divmod(milliseconds, 1000)
        stamp = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
        return stamp.strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % millis
    except (TypeError, ValueError, OverflowError, OSError):
        # A malformed log timestamp must not abort the whole scan.
        return "1970-01-01T00:00:00.000Z"


def empty_state():
    return {
        "version": 2,
        "commanderSessionId": None,
        "briefings": {},
        "tasks": [],
        "hiddenSessions": [],
        "updatedAt": iso_now(),
    }


def session_dir_index():
    """One directory pass: {canonical session id: on-disk directory name}.

    Returns None when the sessions tree cannot be scanned completely, so callers
    never mistake an unreadable tree for "every worker was deleted".
    """
    index = {}
    try:
        workspaces = os.scandir(SESSIONS)
    except OSError:
        return None
    with workspaces:
        for workspace in workspaces:
            if not workspace.is_dir():
                continue
            try:
                entries = os.scandir(workspace.path)
            except OSError:
                return None
            with entries:
                for entry in entries:
                    if entry.is_dir():
                        index[session_key(entry.name)] = entry.name
    return index


def valid_worker(worker, reporter=None, commander=None, index=None):
    """A worker binding is valid only when it exists and is not the reporter/commander."""
    index = session_dir_index() if index is None else index
    if index is None or not isinstance(worker, str) or worker == "":
        return False
    key = session_key(worker)
    if key not in index:
        return False
    if reporter is not None and session_key(reporter) == key:
        return False
    if commander is not None and session_key(commander) == key:
        return False
    return True


def sanitize_tasks(tasks, commander=None, index=None):
    """Blank impossible worker bindings and normalize them to the on-disk spelling.

    One directory index per scan keeps this O(tasks) instead of re-globbing the
    sessions tree per task card. Returns True when anything changed.
    """
    index = session_dir_index() if index is None else index
    if index is None:
        return False
    changed = False
    for task in tasks:
        if not isinstance(task, dict):
            continue
        worker = task.get("workerSessionId") or ""
        reporter = task.get("reporterSessionId") or None
        if worker == "":
            continue
        if not valid_worker(worker, reporter, commander, index=index):
            task["workerSessionId"] = ""
            changed = True
            continue
        actual = index.get(session_key(worker))
        if actual is not None and actual != worker:
            task["workerSessionId"] = actual
            changed = True
    return changed


def _read_state_bytes():
    try:
        with open(state_path(), "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _decode_state(raw):
    if raw is None or raw.strip() == b"":
        return empty_state()
    try:
        state = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise FleetdError("state.json is not valid JSON: %s" % error)
    if not isinstance(state, dict):
        raise FleetdError("state.json must contain a JSON object")
    if state.get("version") not in (1, 2):
        raise FleetdError("unsupported state.json version: %r" % (state.get("version"),))
    if not isinstance(state.get("tasks"), list):
        state["tasks"] = []
    for key, fallback in (("commanderSessionId", None), ("briefings", {}), ("hiddenSessions", [])):
        state.setdefault(key, fallback)
    return state


def _write_state_atomic(state, guard_raw=None):
    """Write state.json via tmp + rename.

    When `guard_raw` is given, the current file must still equal it at replace
    time; otherwise the write is abandoned (returns False) so the caller can
    re-apply on top of a lock-unaware writer's newer content.
    """
    os.makedirs(HOME, exist_ok=True)
    tmp = state_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        if _read_state_bytes() != guard_raw:
            return False
        os.replace(tmp, state_path())
        return True
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def apply_report_events(events, attempts=5, respect_reported=True):
    """Apply ordered report events to state.json under the cross-process lock.

    The state read-modify-write is protected by `state.lock`. Before the atomic
    rename we re-read the raw file: if another writer (the DSH host still has
    non-parser writers, e.g. briefing records) changed it meanwhile, the write is
    discarded and re-applied on top of the fresh state. That optimistic retry
    narrows the host-vs-sidecar race to the tiny window between the final read
    and rename; the host itself does not take this lock.
    """
    items = [event for event in events if event.get("reports")]
    if not items:
        return {"written": False, "tasks": None, "attempts": 0, "skipped_report_source": 0,
                "notified": 0}
    with file_lock(state_lock_path(), timeout=10.0):
        index = session_dir_index()
        # One ledger read per apply pass: `report` cannot write it while we hold
        # state.lock, so re-reading it per event only extends the lock hold time.
        authority = load_report_authority() if respect_reported else {}
        for attempt in range(1, attempts + 1):
            stats = {"skipped_report_source": 0}
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            new_tasks = tasks
            for event in items:
                new_tasks = upsert_reports(
                    new_tasks,
                    event["reports"],
                    event["sessionId"],
                    iso_from_ms(event["timeMs"]),
                    event.get("seq"),
                    index=index,
                    stats=stats,
                    respect_reported=respect_reported,
                    authority=authority,
                )
            repaired = sanitize_tasks(new_tasks, commander=state.get("commanderSessionId"),
                                      index=index)
            if new_tasks == tasks and not repaired and state.get("version") == 2:
                return {"written": False, "tasks": tasks, "attempts": attempt,
                        "skipped_report_source": stats["skipped_report_source"], "notified": 0}
            state["version"] = 2
            state["tasks"] = new_tasks
            state["updatedAt"] = iso_now()
            if _write_state_atomic(state, guard_raw=raw_before):
                # Path ②: a chat report block changed a card -> wake the
                # commander once per taskId+round, exactly like `fleetd report`.
                before_by_id = {str(item.get("id", "")).upper(): item
                                for item in tasks if isinstance(item, dict)}
                after_by_id = {str(item.get("id", "")).upper(): item
                               for item in new_tasks if isinstance(item, dict)}
                commander = state.get("commanderSessionId")
                commander_key = session_key(commander) if isinstance(commander, str) and commander else None
                notified = 0
                for event in items:
                    # A report block written BY the commander is its own summary;
                    # waking it about itself would be pure noise. Worker-authored
                    # blocks still wake it.
                    if commander_key is not None and session_key(event.get("sessionId") or "") == commander_key:
                        continue
                    for report in event["reports"]:
                        task_id = str(report["taskId"]).upper()
                        task = after_by_id.get(task_id)
                        if task is None or before_by_id.get(task_id) == task:
                            continue
                        outcome = notify_report(task, commander, via="parse",
                                                reporter=event.get("sessionId"))
                        if outcome.get("state") == "sent":
                            notified += 1
                retry_pending_notifications(tasks=new_tasks, commander_session_id=commander)
                return {"written": True, "tasks": new_tasks, "attempts": attempt,
                        "skipped_report_source": stats["skipped_report_source"],
                        "notified": notified}
            # A lock-unaware writer (the DSH host) changed state.json between
            # our read and rename; retry on top of the new content.
    raise FleetdError("state.json kept changing; gave up after %d attempts" % attempts)


# ---------------------------------------------------------------------------
# Explicit report writes (`fleetd report`)
#
# The markdown block parser below stays as the fallback for old sessions, but
# new work writes one card from explicit fields. Rules that matter:
#   * only fields named on the command line are touched; everything else on the
#     task (and in state.json) is preserved;
#   * the write reuses the sidecar's `state.lock` + atomic tmp+rename, with the
#     same optimistic guard against the host's lock-unaware writer;
#   * a terminal card (passed/failed/paused) is only revived with --force;
#   * cards written here carry `source="fleetd-report"`, and `parse-reports`
#     refuses to overwrite them (migration authority without a second store).
# ---------------------------------------------------------------------------

REPORT_TERMINAL_STATUSES = frozenset({"passed", "failed", "paused"})
REPORT_REVIVE_STATUSES = frozenset({"running", "verifying"})
# Order matters only for the help text below.
REPORT_STATUS_WORDS = (
    ("running", ("进行中", "执行中")),
    ("verifying", ("验收中", "评审中")),
    ("blocked", ("阻塞", "卡住", "卡死")),
    ("passed", ("已完成", "已通过", "通过")),
    ("failed", ("失败", "无法通过", "中断")),
    ("paused", ("已暂停", "暂停")),
    ("rework", ("未通过", "返工")),
    ("needs_decision", ("待拍板", "需决策")),
)
def _build_report_status_aliases():
    aliases = {}
    for status, words in REPORT_STATUS_WORDS:
        aliases[status] = status
        for word in words:
            aliases[word] = status
    return aliases


REPORT_STATUS_ALIASES = _build_report_status_aliases()
REPORT_TASK_ID_RE = re.compile(r"^[A-Za-z]+-?\d+$")
REPORT_ACCEPTANCE_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
MAX_REPORT_NOTE = 2000
MAX_REPORT_EVIDENCE = 20
REPORT_WRITE_ATTEMPTS = 5
REPORT_LOCK_TIMEOUT = 10.0


class ReportError(Exception):
    """Invalid `report` input: exit 1 and never touch state.json."""


def report_status_help():
    internal = [status for status, _words in REPORT_STATUS_WORDS]
    words = [word for _status, labels in REPORT_STATUS_WORDS for word in labels]
    return "%s (or Chinese: %s)" % ("/".join(internal), "/".join(words))


def normalize_report_status(value):
    if not isinstance(value, str) or value.strip() == "":
        raise ReportError("--status is required; legal values: %s" % report_status_help())
    key = value.strip()
    status = REPORT_STATUS_ALIASES.get(key) or REPORT_STATUS_ALIASES.get(key.lower())
    if status is None:
        raise ReportError("unknown status %r; legal values: %s" % (value, report_status_help()))
    return status


def normalize_task_id(value):
    if not isinstance(value, str) or value.strip() == "":
        raise ReportError("--task is required (for example T07)")
    task_id = value.strip().upper()
    if not REPORT_TASK_ID_RE.match(task_id):
        raise ReportError("invalid task id %r (expected letters + number, e.g. T07 or FLEET-7)" % value)
    return task_id


def parse_report_acceptance(value):
    """`N/M` -> {passed: N, failed: M-N}; the parser's shape, total-based input."""
    if not isinstance(value, str):
        raise ReportError("--acceptance must look like N/M (passed/total)")
    match = REPORT_ACCEPTANCE_RE.match(value)
    if match is None:
        raise ReportError("--acceptance must look like N/M (passed/total), got %r" % value)
    passed, total = int(match.group(1)), int(match.group(2))
    if passed > total:
        raise ReportError("--acceptance: passed (%d) cannot exceed total (%d)" % (passed, total))
    return {"passed": passed, "failed": total - passed}


def normalize_report_note(value):
    if not isinstance(value, str):
        raise ReportError("--note must be text")
    if len(value) > MAX_REPORT_NOTE:
        raise ReportError("--note is too long (%d chars; max %d)" % (len(value), MAX_REPORT_NOTE))
    return value


MAX_REPORT_OWNER = 64
MAX_REPORT_NEXT_ACTION = 300


def normalize_report_owner(value):
    """`--owner` is an alias (targets.json), never a session id or a sentence."""
    if not isinstance(value, str):
        raise ReportError("--owner must be an alias")
    owner = value.strip()
    if owner == "":
        raise ReportError("--owner is empty; pass the alias that owns the next step")
    if len(owner) > MAX_REPORT_OWNER:
        raise ReportError("--owner is too long (%d chars; max %d)" % (len(owner), MAX_REPORT_OWNER))
    if re.search(r"\s", owner):
        raise ReportError("--owner must be one alias token (no spaces): %r" % value)
    lowered = owner.lower()
    if lowered.startswith("session-") or re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", lowered):
        raise ReportError("--owner must be a targets.json alias, not a session id: %r" % owner)
    return owner


def normalize_report_next_action(value):
    """One line, short, non-empty: the card must say what happens next."""
    if not isinstance(value, str):
        raise ReportError("--next-action must be text")
    text = value.strip()
    if text == "":
        raise ReportError("--next-action is empty; write one sentence about the next step")
    if "\n" in text or "\r" in text:
        raise ReportError("--next-action must be one line (use --note for the long story)")
    if len(text) > MAX_REPORT_NEXT_ACTION:
        raise ReportError("--next-action is too long (%d chars; max %d)"
                          % (len(text), MAX_REPORT_NEXT_ACTION))
    return text


def apply_report_fields(task, owner, next_action, now_iso):
    """Optional card metadata: owner, one-line next action (the soft contract).

    Nothing here is mandatory: a worker can always write
    its card, and the fields only make `fleetd ls` / the sidebar more readable.
    """
    if owner is not None:
        task["owner"] = normalize_report_owner(owner)
        task["ownerAt"] = now_iso
    if next_action is not None:
        task["next_action"] = normalize_report_next_action(next_action)
        task["nextActionAt"] = now_iso
    return task


def apply_report_contract(task, owner, next_action, now_iso, strict=False, warnings=None):
    """Apply owner/next_action, then enforce the documented soft card contract.

    The CLI help promises: missing `owner` / `next_action` *warn*, and `--strict`
    refuses the write instead of warning. `warnings` is the caller's list so the
    message reaches `report --json` and the state ledger; a strict miss raises
    `ReportError` before `_write_state_atomic`, so state stays untouched.
    """
    warnings = warnings if warnings is not None else []
    apply_report_fields(task, owner, next_action, now_iso)
    missing = []
    if not isinstance(task.get("owner"), str) or task["owner"].strip() == "":
        missing.append("owner")
    if not isinstance(task.get("next_action"), str) or task["next_action"].strip() == "":
        missing.append("next_action")
    if not missing:
        return task
    names = "、".join(missing)
    label = "、".join("待补充负责人" if name == "owner" else "待补充下一步"
                     for name in missing)
    message = ("card contract: %s 缺失（%s）；侧栏显示「%s」，"
               "建议 `python tools/fleetd.py report --task %s --owner <alias> --next-action \"<一句话>\"`"
               % (names, label, label.split("、")[0], task.get("id") or "?"))
    if strict:
        raise ReportError("card contract: %s 缺失（%s）；--strict 拒绝写入，补上再报"
                          % (names, label))
    warnings.append(message)
    return task


def resolve_report_worker(value, reporter, index, commander=None):
    """Resolve `--worker ALIAS|SESSION`; "" unbinds. Never guesses a session."""
    if not isinstance(value, str):
        raise ReportError("--worker must be an alias or session id")
    key = value.strip()
    if key == "":
        return ""
    targets = load_targets()
    session_id = targets.get(key.lower()) or key
    if not (session_id.startswith("session-") or len(session_id) >= 30):
        raise ReportError("unknown worker %r (use a targets.json alias or a session id)" % value)
    if index is None:
        raise ReportError("cannot scan %s to validate the worker session" % SESSIONS)
    actual = index.get(session_key(session_id))
    if actual is None:
        raise ReportError("worker session not found under %s: %s" % (SESSIONS, session_id))
    if session_key(actual) == session_key(reporter):
        raise ReportError("--worker cannot be the reporting session (%s); use --worker \"\" to unbind"
                          % reporter)
    if isinstance(commander, str) and commander.strip() != "":
        if session_key(actual) == session_key(commander):
            raise ReportError(
                "--worker cannot be the commander session (%s): the parser/host clear that binding; "
                "use --worker \"\" to unbind" % commander)
    return actual


def merge_report_evidence(existing, paths, now_iso, strict_evidence, warnings):
    """Union old + new evidence paths (absolute, de-duplicated, capped)."""
    if not isinstance(paths, (list, tuple)) or len(paths) == 0:
        raise ReportError("--evidence needs at least one path")
    entries = []
    seen = set()
    if isinstance(existing, list):
        for item in existing:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"] not in seen:
                entries.append(dict(item))
                seen.add(item["path"])
    for raw in paths:
        if not isinstance(raw, str) or raw.strip() == "":
            raise ReportError("--evidence path is empty")
        path = os.path.abspath(os.path.expanduser(raw.strip()))
        if path in seen:
            continue
        if not os.path.exists(path):
            if strict_evidence:
                raise ReportError("evidence path not found: %s" % path)
            warnings.append("evidence path not found (recorded anyway): %s" % path)
        entries.append({"path": path, "recordedAt": now_iso})
        seen.add(path)
    if len(entries) > MAX_REPORT_EVIDENCE:
        raise ReportError("too many evidence paths (%d; max %d)" % (len(entries), MAX_REPORT_EVIDENCE))
    return entries


def report_task_update(state, task_id, status, title=None, acceptance=None, note=None,
                       evidence=None, worker=None, round_number=None, reporter=None,
                       force=False, strict_evidence=False, index=None, now_iso=None,
                       warnings=None, objects=None, workspace=None, waiting_on=None,
                       owner=None, next_action=None, strict=False):
    """Merge one explicit report into `state["tasks"]`; returns (task, before, changed).

    `None` means "not given" for every optional field. An empty `worker` is the
    documented way to unbind a worker, so it is deliberately different from None.
    `workspace=""` / `waiting_on=""` clear the field (same "explicit empty" rule).
    """
    now_iso = now_iso or iso_now()
    warnings = warnings if warnings is not None else []
    normalized = normalize_report_status(status)
    if reporter is None:
        reporter = state.get("commanderSessionId")
    if not isinstance(reporter, str) or reporter.strip() == "":
        raise ReportError(
            "--reporter is required: state.json has no commanderSessionId (pass --reporter SESSION)")
    reporter = reporter.strip()

    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    existing = None
    for task in tasks:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id:
            existing = task
            break
    before = dict(existing) if existing is not None else None
    if existing is not None:
        previous = existing.get("status")
        if (previous in REPORT_TERMINAL_STATUSES and normalized in REPORT_REVIVE_STATUSES
                and not force):
            raise ReportError(
                "%s is already terminal (%s); %s would revive it, pass --force"
                % (task_id, previous, normalized))

    task = dict(existing) if existing is not None else {}
    task["id"] = existing.get("id") if existing is not None else task_id
    # `note`/`evidence` are report-owned but not in the host's task whitelist:
    # a state POST drops them. Restore them from the sidecar ledger before
    # applying this write so the card does not lose information silently.
    if existing is not None:
        authority_entry = load_report_authority().get(task_id) or {}
        if "note" not in task and isinstance(authority_entry.get("note"), str):
            task["note"] = authority_entry["note"]
            if isinstance(authority_entry.get("noteAt"), str):
                task["noteAt"] = authority_entry["noteAt"]
        if "evidence" not in task and isinstance(authority_entry.get("evidence"), list):
            task["evidence"] = [dict(item) for item in authority_entry["evidence"]
                                if isinstance(item, dict)]
        # `workspace` / `waiting_on` are report-owned too (not in the host whitelist).
        if "workspace" not in task and isinstance(authority_entry.get("workspace"), str):
            task["workspace"] = authority_entry["workspace"]
        if "waiting_on" not in task and isinstance(authority_entry.get("waiting_on"), str):
            task["waiting_on"] = authority_entry["waiting_on"]
    if title is not None:
        title = title.strip()
        if title == "":
            raise ReportError("--title is empty")
        task["title"] = title
    elif existing is None:
        task["title"] = task_id
    if existing is None:
        task.setdefault("workspace", "")
        task.setdefault("workerSessionId", "")
    if acceptance is not None:
        task["acceptance"] = parse_report_acceptance(acceptance)
    elif existing is None:
        task["acceptance"] = {"passed": 0, "failed": 0}
    if note is not None:
        task["note"] = normalize_report_note(note)
        task["noteAt"] = now_iso
    if evidence is not None:
        task["evidence"] = merge_report_evidence(
            task.get("evidence") if isinstance(task.get("evidence"), list) else None,
            evidence, now_iso, strict_evidence, warnings)
    if worker is not None:
        task["workerSessionId"] = resolve_report_worker(
            worker, reporter, index, commander=state.get("commanderSessionId"))
    if objects is not None:
        task["objects"] = normalize_report_objects(task.get("objects"), objects)
    if workspace is not None:
        task["workspace"] = workspace
    if waiting_on is not None:
        if waiting_on == "":
            task.pop("waiting_on", None)
        else:
            task["waiting_on"] = waiting_on
    if round_number is not None:
        try:
            value = int(str(round_number).strip())
        except (TypeError, ValueError):
            raise ReportError("--round must be a positive integer, got %r" % (round_number,))
        if value < 1:
            raise ReportError("--round must be a positive integer, got %r" % (round_number,))
        task["round"] = value
    elif existing is None:
        task["round"] = 1
    task["status"] = normalized
    task["reporterSessionId"] = reporter
    task["source"] = "fleetd-report"
    task["reportedAt"] = now_iso
    task["updatedAt"] = now_iso
    # A new report is activity: a card folded away by the 24h sweep is brought
    # back to the default list instead of staying archived forever.
    task.pop("archivedAt", None)
    # Legacy `stale` mark (older gc versions): a report is the worker speaking,
    # so the mark (and its reason) must not survive it.
    task.pop("stale", None)
    task.pop("staleSince", None)
    task.pop("staleReason", None)
    # Card metadata: owner alias + one-line next_action (+ workspace).
    # converged scope: nothing here is mandatory, so a worker can always write
    # its card; a missing field only warns (`--strict` refuses before the write).
    apply_report_contract(task, owner, next_action, now_iso, strict=strict, warnings=warnings)

    if before is None:
        changed = sorted(task.keys())
    else:
        changed = sorted(key for key in set(before) | set(task)
                         if before.get(key) != task.get(key))
    return task, before, changed


def normalize_report_objects(existing, given):
    """卡片的外部对象列表：`mr=<project>!<iid>` / `branch=<name>` / `head=<sha>` / `worker=<alias>`。"""
    out = [str(item) for item in (existing or []) if isinstance(item, str)]
    for spec in given or []:
        text = str(spec).strip()
        if "=" not in text:
            raise ReportError("--object needs <kind>=<value>, got %r" % (spec,))
        kind, _, value = text.partition("=")
        kind, value = kind.strip().lower(), value.strip()
        if kind not in ("mr", "branch", "head", "worker") or not value:
            raise ReportError("--object kind must be mr|branch|head|worker with a value, got %r" % (spec,))
        if kind == "mr" and "!" not in value:
            raise ReportError("--object mr needs <project>!<iid>, got %r" % (value,))
        if text not in out:
            out.append(text)
    return out


def report_lock_timeout():
    raw = os.environ.get("FLEET_LOCK_TIMEOUT")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return REPORT_LOCK_TIMEOUT
    return max(0.05, value)


REPORT_AUTHORITY_FILE = "report-authority.json"


def report_authority_path():
    return os.path.join(HOME, REPORT_AUTHORITY_FILE)


def load_report_authority():
    """task id -> {"reportedAt": iso}; corrupt/missing file means "no authority"."""
    try:
        with open(report_authority_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, dict):
        return {}
    return {key: value for key, value in tasks.items() if isinstance(value, dict)}


def write_report_authority(tasks):
    os.makedirs(HOME, exist_ok=True)
    tmp = report_authority_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "tasks": tasks}, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, report_authority_path())
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def report_authority_covers(entry, task):
    """True when the card still matches the last explicit report.

    The host's `/fleet/api/state` POST path rebuilds tasks from a whitelist, so
    `source` can vanish from state.json; it does preserve `updatedAt`. Only an
    exact `updatedAt == reportedAt` proves the card still holds what report
    wrote. Equality also rejects the stale-snapshot case: the client POSTs a
    task list cached up to 5 s earlier, and such an older card keeps its old
    updatedAt, so a `>=` test would wrongly keep skipping chat reports.
    """
    if not isinstance(entry, dict):
        return False
    reported_at = entry.get("reportedAt")
    if not isinstance(reported_at, str) or reported_at == "":
        return False
    updated_at = task.get("updatedAt")
    if not isinstance(updated_at, str) or updated_at == "":
        return False
    return reported_at == updated_at


def report_owned_task(task, authority):
    """True when `task` belongs to the explicit `fleetd report` command.

    Accepts the same two proofs as the parser's skip rule: the `source` field
    (durable until the host's state POST rebuilds the card from its whitelist)
    and the sidecar-owned `report-authority.json` entry. The 200-card cap uses
    this too, so trimming can never evict a report card.
    """
    if not isinstance(task, dict):
        return False
    if task.get("source") == "fleetd-report":
        return True
    task_id = str(task.get("id", "")).upper()
    return report_authority_covers(authority.get(task_id), task)


def remember_report_authority(task_id, now_iso, tasks, warnings, task=None):
    """Persist the sidecar-owned authority ledger after a successful state write.

    Besides the id it keeps the report-owned note/evidence, because the host's
    state POST rebuilds tasks from its whitelist and drops those fields. Only
    ids still present in the table are kept (small, self-pruning). A failed
    ledger write must not turn a successful report into an error: the task's
    `source` field still carries the rule until the next host rewrite, so warn.
    """
    authority = load_report_authority()
    entry = {"reportedAt": now_iso, "updatedAt": now_iso}
    if isinstance(task, dict):
        if isinstance(task.get("note"), str):
            entry["note"] = task["note"]
            entry["noteAt"] = task.get("noteAt") if isinstance(task.get("noteAt"), str) else now_iso
        if isinstance(task.get("evidence"), list):
            entry["evidence"] = [item for item in task["evidence"] if isinstance(item, dict)]
        # Same host-whitelist reason as note/evidence: `workspace`/`waiting_on`
        # would otherwise be dropped by a `/fleet/api/state` POST round-trip.
        if isinstance(task.get("workspace"), str) and task.get("workspace"):
            entry["workspace"] = task["workspace"]
        if isinstance(task.get("waiting_on"), str) and task.get("waiting_on"):
            entry["waiting_on"] = task["waiting_on"]
    authority[task_id] = entry
    live = {str(task.get("id", "")).upper() for task in tasks if isinstance(task, dict)}
    authority = {key: value for key, value in authority.items() if key in live}
    try:
        write_report_authority(authority)
    except OSError as error:
        warnings.append("report-authority.json not updated (source field still applies): %s" % error)


# ---------------------------------------------------------------------------
# Report -> commander wake-up (relay queue, hook + next-turn delivery)
#
# A finished worker must not wait for the operator. The instant a card lands
# (explicit `fleetd report`, or the markdown parser) ONE notice is queued for
# the commander session in `relay-queue.jsonl`; the host's existing 1.5 s relay
# drain delivers it with `followup`, which wakes the agent for its next turn.
# This is the gptme pattern (the completion hook fires and the orchestrator is
# alerted next round instead of polling) on an AutoGen-style mailbox: the queue
# is the inbox, `relay-dead.jsonl` is the dead-letter queue, and neither side
# throws into the other's turn.
#
# Idempotency key = `<TASK>:<round>`, claimed once per card per round. Both the
# sidecar ledger (`report-notify.jsonl`) and the host-owned turn-end ledger
# (`relay-wake.jsonl`) are read, so an explicit report and the host's
# turn-end notice cannot both wake the commander for the same round: the first
# trigger claims the key, the later one sees it and stays silent. Ledgers are
# append-only (`state` = pending|sent|dead|skipped|ignored); the last line per
# key wins, which needs no cross-process rewrite and tolerates a torn line.
#
# Self-write guard: a report whose reporter resolves to the commander is
# NOT a wake-up — `--reporter` defaults to the commander, so an un-annotated
# `fleetd report` is the commander writing its own summary. Such a trigger is
# recorded as `skipped` (reason self/no worker/worker is commander) and queues
# nothing. A markdown block written by the commander itself never wakes it
# either; only worker-authored blocks and worker-reporter `report` calls do.
#
# Degradation: a queue append that fails records the key as `pending` with an
# attempt counter; the next `report`/scan retries it. After
# MAX_NOTIFY_ATTEMPTS the key is dead-lettered to `relay-dead.jsonl` (the same
# file the host uses for expired relay lines) and the ledger says so. The card
# itself is already durable in state.json, so a lost notice can cost a wake-up,
# never a card.
# ---------------------------------------------------------------------------

REPORT_NOTIFY_FILE = "report-notify.jsonl"
REPORT_NOTIFY_LOCK_FILE = "report-notify.lock"
REPORT_WAKE_FILE = "relay-wake.jsonl"
MAX_NOTIFY_ATTEMPTS = 5

# R1: append-only "待办摘要" (pending summary). The DSH host writes turn-end
# suppressions here, the sidecar writes blocked/unreported reminders and the
# relay fallback. Last line per key wins; `state=resolved` removes an item.
PENDING_SUMMARY_FILE = "pending-summary.jsonl"
# R2: block notices get their own dedupe ledger, keyed by task+round+last
# activity so a later stall is a new event, not a replay.
BLOCK_NOTIFY_FILE = "blocked-notify.jsonl"
BLOCK_NOTIFY_LOCK_FILE = "blocked-notify.lock"
# R4/R5: digest cursor + one-shot reminder ledger.
DIGEST_CURSOR_FILE = "digest-cursor.json"
REMINDER_FILE = "reminder-alerts.jsonl"
UNREPORTED_MINUTES_DEFAULT = 10
BLOCK_MINUTES_DEFAULT = 10


def relay_queue_path():
    return os.path.join(HOME, "relay-queue.jsonl")


def relay_dead_path():
    return os.path.join(HOME, "relay-dead.jsonl")


def notify_ledger_path():
    return os.path.join(HOME, REPORT_NOTIFY_FILE)


def notify_lock_path():
    return os.path.join(HOME, REPORT_NOTIFY_LOCK_FILE)


def wake_ledger_path():
    return os.path.join(HOME, REPORT_WAKE_FILE)


def pending_summary_path():
    return os.path.join(HOME, PENDING_SUMMARY_FILE)


def block_notify_path():
    return os.path.join(HOME, BLOCK_NOTIFY_FILE)


def block_notify_lock_path():
    return os.path.join(HOME, BLOCK_NOTIFY_LOCK_FILE)


def reminder_ledger_path():
    return os.path.join(HOME, REMINDER_FILE)


def digest_cursor_path():
    return os.path.join(HOME, DIGEST_CURSOR_FILE)


def report_notify_key(task):
    """Idempotency key: one wake-up per task card per round."""
    try:
        round_number = int(task.get("round") or 0)
    except (TypeError, ValueError):
        round_number = 0
    return "%s:%d" % (str(task.get("id", "")).upper(), round_number)


def notify_message_id(key):
    """Stable relay id, so the host can also drop a replay of this same notice."""
    return "fleet-report-" + key.replace(":", "-r").lower()


def read_notify_entries(path):
    """key -> last ledger line for that key; a torn/corrupt line is ignored."""
    entries = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                key = entry.get("key") if isinstance(entry, dict) else None
                if isinstance(key, str) and key != "":
                    entries[key] = entry
    except OSError:
        return entries
    return entries


NOTIFY_TERMINAL_STATES = ("sent", "dead", "ignored")


def notify_terminal_entry(key, ledger=None, wake=None):
    """A terminal (`sent`/`dead`/`ignored`) entry for `key` from either ledger."""
    ledger = read_notify_entries(notify_ledger_path()) if ledger is None else ledger
    wake = read_notify_entries(wake_ledger_path()) if wake is None else wake
    for entry in (ledger.get(key), wake.get(key)):
        if isinstance(entry, dict) and entry.get("state") in NOTIFY_TERMINAL_STATES:
            return entry
    return None


def append_notify_entry(path, entry):
    os.makedirs(HOME, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def report_notify_text(task):
    acceptance = task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {}
    worker = task.get("workerSessionId") or "-"
    return "【Fleet 汇报】%s 第%s轮 状态=%s ✅%s/❌%s worker=%s；请查看并验收。" % (
        str(task.get("id", "")).upper(),
        task.get("round"),
        task.get("status"),
        acceptance.get("passed", 0),
        acceptance.get("failed", 0),
        worker,
    )


def enqueue_relay_notice(session_id, text, message_id, extra=None):
    record = {"id": message_id, "sessionId": session_id, "text": text}
    if isinstance(extra, dict):
        record.update(extra)
    os.makedirs(HOME, exist_ok=True)
    with open(relay_queue_path(), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def dead_letter_notice(entry, reason):
    try:
        append_notify_entry(relay_dead_path(), {
            "at": iso_now(),
            "id": entry.get("messageId"),
            "reason": reason,
            "key": entry.get("key"),
            "taskId": entry.get("taskId"),
            "round": entry.get("round"),
            "attempts": entry.get("attempts"),
            "sessionId": entry.get("sessionId"),
            "via": entry.get("via"),
        })
    except OSError:
        pass  # the ledger still records `dead`; never stall the report on this


def record_skipped_notify(task, commander_session_id, via, reporter, reason, warnings=None):
    """Record a deliberate non-notification (`state=skipped`) in the ledger.

    Skipped is NOT terminal for the sidecar's own dedupe: if a real worker
    later reports the same taskId+round, that report still notifies. It only
    documents why this trigger stayed silent. Never overwrite a terminal key.
    """
    key = report_notify_key(task)
    entry = {
        "key": key,
        "taskId": str(task.get("id", "")).upper(),
        "round": task.get("round"),
        "messageId": notify_message_id(key),
        "sessionId": commander_session_id,
        "reporterSessionId": reporter,
        "via": via,
        "state": "skipped",
        "reason": reason,
        "attempts": 0,
        "at": iso_now(),
    }
    try:
        with file_lock(notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(notify_ledger_path())
            terminal = notify_terminal_entry(key, ledger=ledger)
            if terminal is not None:
                return {"state": "duplicate", "key": key, "via": terminal.get("via")}
            append_notify_entry(notify_ledger_path(), entry)
    except (FleetdError, OSError) as error:
        if warnings is not None:
            warnings.append("notify skip not recorded: %s" % error)
    return {"state": "skipped", "key": key, "reason": reason}


def notify_report(task, commander_session_id, via="report", pending=None, warnings=None,
                  reporter=None):
    """Queue ONE wake-up for `task` into the commander's inbox.

    Returns a small dict whose `state` is `sent`, `duplicate`, `pending`,
    `dead` or `skipped`. `duplicate` is the idempotency win: the key was
    already claimed by this sidecar or by the host's turn-end notice.

    Self-write guard: a card written BY the commander must never wake
    the commander. `--reporter` defaults to `state.commanderSessionId`, so an
    un-annotated `fleetd report` is a self-write by definition; the card also
    needs a real worker binding that is not the commander. Skipped triggers are
    recorded as `state=skipped` instead of silently vanishing.
    """
    if not isinstance(task, dict):
        return {"state": "skipped", "reason": "no task"}
    if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
        return {"state": "skipped", "reason": "no commander session pinned"}
    if not isinstance(reporter, str) or reporter.strip() == "":
        stored_reporter = task.get("reporterSessionId")
        reporter = stored_reporter if isinstance(stored_reporter, str) else commander_session_id
    worker = task.get("workerSessionId")
    worker = worker if isinstance(worker, str) else ""
    commander_key = session_key(commander_session_id.strip())
    skip_reason = None
    if session_key(reporter.strip()) == commander_key:
        skip_reason = "self"
    elif worker.strip() == "":
        skip_reason = "no worker"
    elif session_key(worker.strip()) == commander_key:
        skip_reason = "worker is commander"
    if skip_reason is not None:
        return record_skipped_notify(task, commander_session_id, via, reporter, skip_reason, warnings)
    key = report_notify_key(task)
    message_id = notify_message_id(key)
    # `attempts` is only meaningful after the ledger is read; keep a defined
    # value for the error paths below the lock.
    attempts = 0
    try:
        with file_lock(notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(notify_ledger_path())
            terminal = notify_terminal_entry(key, ledger=ledger)
            if terminal is not None:
                return {"state": "duplicate", "key": key, "via": terminal.get("via")}
            # A key already waiting for a retry keeps counting, even when the
            # caller (an explicit `report`) did not pass the pending entry: that
            # is what bounds the retries instead of looping forever.
            stored = ledger.get(key)
            if not isinstance(pending, dict) and isinstance(stored, dict) \
                    and stored.get("state") == "pending":
                pending = stored
            previous = pending if isinstance(pending, dict) else {}
            try:
                attempts = int(previous.get("attempts") or 0) + 1
            except (TypeError, ValueError):
                attempts = 1
            base = {
                "key": key,
                "taskId": str(task.get("id", "")).upper(),
                "round": task.get("round"),
                "messageId": message_id,
                "sessionId": commander_session_id,
                "reporterSessionId": reporter,
                "via": via,
                "status": task.get("status"),
                "attempts": attempts,
            }
            text = report_notify_text(task)
            append_notify_entry(notify_ledger_path(), dict(base, state="pending", at=iso_now(), text=text))
            try:
                enqueue_relay_notice(commander_session_id, text, message_id, {
                    "source": "fleet-report",
                    "taskId": base["taskId"],
                    "round": base["round"],
                })
            except OSError as error:
                reason = "relay queue write failed: %s" % error
                append_notify_entry(notify_ledger_path(), dict(base, state="pending", at=iso_now(), error=reason))
                if attempts >= MAX_NOTIFY_ATTEMPTS:
                    dead = dict(base, state="dead", at=iso_now(), reason=reason)
                    append_notify_entry(notify_ledger_path(), dead)
                    dead_letter_notice(dead, reason)
                    return {"state": "dead", "key": key, "attempts": attempts, "error": reason}
                return {"state": "pending", "key": key, "attempts": attempts, "error": reason}
            append_notify_entry(notify_ledger_path(), dict(base, state="sent", at=iso_now()))
            # R4/R5: a delivered report clears the "nobody told the commander"
            # reminder for this card; the card itself stays on the board.
            resolve_pending_summary(task_id=base["taskId"], kinds=("unreported",))
            resolve_reminder_entries(base["taskId"], base.get("round"),
                                     "resolved: a report was delivered")
            return {"state": "sent", "key": key, "messageId": message_id}
    except FleetdError as error:
        # A stuck notify lock must not fail the report itself.
        if warnings is not None:
            warnings.append("commander wake not queued (notify lock): %s" % error)
        return {"state": "pending", "key": key, "attempts": attempts, "error": str(error)}
    except OSError as error:
        if warnings is not None:
            warnings.append("commander wake not queued (ledger write): %s" % error)
        return {"state": "pending", "key": key, "attempts": attempts, "error": str(error)}


def retry_pending_notifications(tasks=None, commander_session_id=None, warnings=None):
    """Re-attempt every `pending` notify intent whose key is not yet terminal.

    Called once per scan cycle (and after an explicit report), so a queue file
    that was temporarily unwritable is retried up to MAX_NOTIFY_ATTEMPTS, then
    dead-lettered instead of retrying forever. A pending key whose card is gone
    is dropped: there is nothing left to wake the commander about.
    """
    ledger = read_notify_entries(notify_ledger_path())
    pending = {key: entry for key, entry in ledger.items()
               if isinstance(entry, dict) and entry.get("state") == "pending"}
    if not pending:
        return []
    if tasks is None:
        try:
            state = _decode_state(_read_state_bytes())
        except (OSError, ValueError):
            state = {}
        tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
        if commander_session_id is None:
            commander_session_id = state.get("commanderSessionId")
    by_id = {str(task.get("id", "")).upper(): task for task in tasks if isinstance(task, dict)}
    results = []
    for key in sorted(pending):
        entry = pending[key]
        if notify_terminal_entry(key, ledger=ledger) is not None:
            continue
        task = by_id.get(str(entry.get("taskId", "")).upper())
        if task is None:
            continue
        results.append(notify_report(
            task,
            entry.get("sessionId") or commander_session_id,
            via=entry.get("via") or "report",
            pending=entry,
            warnings=warnings,
            reporter=entry.get("reporterSessionId"),
        ))
    return results


# ---------------------------------------------------------------------------
# Proactive reporting (R1-R5)
#
# R1  every turn-end decision reaching the host is recorded; suppressed ones
#     also land in `pending-summary.jsonl` (append-only, last line per key wins).
# R2  a worker that is explicitly blocked, or whose last event is older than
#     `FLEET_BLOCK_MINUTES` (default 10) while the card is non-terminal, gets a
#     "阻塞通知" queued for the commander.
# R3  the host relay resumes an idle/closed session before giving up; if it
#     cannot, the item stays in the pending summary (the command-center pinned
#     reminder) and the relay log says why.
# R4  `fleetd digest [--since ISO] [--json]` lists status changes since the
#     previous digest (or the explicit timestamp).
# R5  completed/blocked items that nobody reported for `FLEET_UNREPORTED_MINUTES`
#     (default 10) get a pinned reminder + one queued message to the commander.
# ---------------------------------------------------------------------------

def _read_jsonl(path):
    entries = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    entries.append(entry)
    except OSError:
        return entries
    return entries


def parse_iso_timestamp(value):
    """ISO-8601 (with `Z`/offset) or epoch ms -> aware datetime, else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.datetime.fromtimestamp(float(value) / 1000.0).astimezone()
    if not isinstance(value, str) or value.strip() == "":
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp


def iso_from_timestamp(value):
    stamp = parse_iso_timestamp(value)
    return stamp.isoformat(timespec="seconds") if stamp is not None else None


def minutes_since(value, now=None):
    stamp = parse_iso_timestamp(value)
    if stamp is None:
        return None
    now = now or datetime.datetime.now().astimezone()
    return max(0.0, (now - stamp).total_seconds() / 60.0)


def positive_minutes_from_env(name, default):
    raw = os.environ.get(name)
    if not isinstance(raw, str) or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def unreported_minutes_from_env(default=UNREPORTED_MINUTES_DEFAULT):
    return positive_minutes_from_env("FLEET_UNREPORTED_MINUTES", default)


def block_minutes_from_env(default=BLOCK_MINUTES_DEFAULT):
    return positive_minutes_from_env("FLEET_BLOCK_MINUTES", default)


# -- R1: pending summary ----------------------------------------------------

def read_pending_summary():
    """Open pending-summary items, last line per key wins (`resolved` removes)."""
    latest = {}
    for entry in _read_jsonl(pending_summary_path()):
        key = entry.get("key")
        if not isinstance(key, str) or key == "":
            continue
        if entry.get("state") == "resolved":
            latest.pop(key, None)
        else:
            latest[key] = entry
    return sorted(latest.values(),
                  key=lambda item: str(item.get("updatedAt") or item.get("at") or ""))


def append_pending_summary(entry):
    """Append one summary line; never breaks the caller when HOME is unwritable."""
    record = dict(entry)
    record.setdefault("at", iso_now())
    record.setdefault("updatedAt", record["at"])
    try:
        append_notify_entry(pending_summary_path(), record)
    except OSError:
        pass
    return record


def pending_key(kind, task_id, round_number, extra=None):
    key = "%s:%s:%s" % (kind, str(task_id).upper(), int(round_number or 0))
    if extra is not None:
        key += ":" + str(extra)
    return key


def open_pending_summary(kind, task=None, reason="", extra=None, **fields):
    task_id = str((task or {}).get("id", "")).upper()
    round_number = (task or {}).get("round") or 0
    entry = {
        "key": pending_key(kind, task_id, round_number, extra),
        "kind": kind,
        "taskId": task_id,
        "round": round_number,
        "title": (task or {}).get("title") or "",
        "status": (task or {}).get("status") or "",
        "workerSessionId": (task or {}).get("workerSessionId") or "",
        "reason": reason,
        "state": "open",
    }
    entry.update(fields)
    return append_pending_summary(entry)


def resolve_pending_summary(task_id=None, kinds=None, key=None, reason="delivered"):
    """Resolve matching open summary items; returns the keys it closed."""
    resolved = []
    for entry in read_pending_summary():
        if key is not None and entry.get("key") != key:
            continue
        if task_id is not None and entry.get("taskId") != str(task_id).upper():
            continue
        if kinds is not None and entry.get("kind") not in kinds:
            continue
        append_notify_entry(pending_summary_path(), {
            "key": entry.get("key"),
            "kind": entry.get("kind"),
            "taskId": entry.get("taskId"),
            "round": entry.get("round"),
            "state": "resolved",
            "reason": reason,
            "at": iso_now(),
            "resolvedAt": iso_now(),
        })
        resolved.append(entry.get("key"))
    return resolved


# -- R2: blocked detection + notification -----------------------------------

def _task_last_activity_ms(task):
    for field in ("lastActivityAt", "lastActivityMs", "updatedAt", "reportedAt", "noteAt"):
        value = task.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
        stamp = parse_iso_timestamp(value)
        if stamp is not None:
            return int(stamp.timestamp() * 1000)
    return None


def detect_blocked_tasks(tasks, commander=None, threshold_minutes=None, now=None,
                         task_filter=None, session_filter=None, index=None,
                         read_summary=None, include_ended=False):
    """Find workers that are explicitly blocked or silent past the threshold.

    `session/turn` is the discriminator: a log whose newest boundary is
    `turn/end` is a completed worker (the sweep/turn-end path owns it), not a
    stalled one. `turn=start` or no boundary with a stale last event is a stall.
    Pure decisions plus read-only session-log access; never writes state.
    """
    threshold_minutes = (block_minutes_from_env() if threshold_minutes is None
                         else max(0.0, float(threshold_minutes)))
    now = now or datetime.datetime.now().astimezone()
    now_iso = now.isoformat(timespec="seconds")
    index = session_file_index() if index is None else index
    read_summary = session_turn_state if read_summary is None else read_summary
    commander_key = session_key(commander) if isinstance(commander, str) and commander.strip() else None
    blocked, skipped = [], []
    stats = {"cards": 0, "nonTerminal": 0, "sessionsRead": 0, "blocked": 0,
             "active": 0, "ended": 0}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        stats["cards"] += 1
        task_id = str(task.get("id", "")).upper()
        status = str(task.get("status") or "")
        if task_filter and task_id not in task_filter:
            continue
        explicit = status == "blocked"
        if status in REPORT_TERMINAL_STATUSES:
            continue
        stats["nonTerminal"] += 1
        worker = task.get("workerSessionId")
        worker = worker if isinstance(worker, str) else ""
        if worker.strip() == "":
            if explicit:
                stamp_ms = _task_last_activity_ms(task)
                entry = {
                    "taskId": task_id, "title": task.get("title") or "",
                    "status": status, "round": task.get("round") or 0,
                    "workerSessionId": "", "lastEvent": None,
                    "lastActivityMs": stamp_ms,
                    "lastActivityAt": iso_from_ms(stamp_ms) if stamp_ms else None,
                    "detectedAt": now_iso,
                    "reason": "explicit-blocked",
                    "detail": "卡片状态为 blocked（无 worker 绑定）",
                }
                blocked.append(entry)
                stats["blocked"] += 1
            else:
                skipped.append({"taskId": task_id, "reason": "no worker binding"})
            continue
        if commander_key is not None and session_key(worker) == commander_key:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "worker binding is the commander session"})
            continue
        if session_filter and session_key(worker) != session_key(session_filter):
            continue
        path = index.get(session_key(worker))
        summary = None
        last_ms = _task_last_activity_ms(task)
        if path is not None:
            stats["sessionsRead"] += 1
            summary = read_summary(path)
            if summary.get("error") is None:
                if summary.get("lastTimeMs") is not None:
                    last_ms = summary["lastTimeMs"]
                else:
                    try:
                        last_ms = int(os.path.getmtime(path) * 1000)
                    except OSError:
                        pass
        elif not explicit:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "session log not found under %s" % SESSIONS})
            continue
        if summary is not None and summary.get("error") is not None and not explicit:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "path": path, "reason": summary["error"]})
            continue
        last_at = iso_from_ms(last_ms) if last_ms is not None else None
        age = minutes_since(last_at, now=now) if last_at else None
        turn = (summary or {}).get("turn")
        last_event = (summary or {}).get("lastType")
        entry = {
            "taskId": task_id, "title": task.get("title") or "",
            "status": status, "round": task.get("round") or 0,
            "workerSessionId": worker, "sessionPath": path,
            "lastEvent": last_event, "lastActivityMs": last_ms,
            "lastActivityAt": last_at, "detectedAt": now_iso,
        }
        if explicit:
            entry["reason"] = "explicit-blocked"
            entry["detail"] = "卡片状态为 blocked"
            blocked.append(entry)
            stats["blocked"] += 1
            continue
        if turn == "ended" and not include_ended:
            stats["ended"] += 1
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "turn/end with no acceptance: completion path, not a stall"})
            continue
        if age is None:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "no readable last-event time"})
            continue
        if age < threshold_minutes:
            stats["active"] += 1
            continue
        entry["reason"] = "no-activity"
        entry["ageMinutes"] = round(age, 1)
        entry["detail"] = "最后事件 %s 于 %s，已 %.0f 分钟无活动（阈值 %g 分钟）" % (
            last_event or "unknown", last_at or "unknown", age, threshold_minutes)
        blocked.append(entry)
        stats["blocked"] += 1
    blocked.sort(key=lambda item: (item["reason"], item["taskId"]))
    return blocked, skipped, stats


def blocked_notify_key(entry):
    stamp = entry.get("lastActivityMs")
    return "BLOCK:%s:%d:%s" % (str(entry.get("taskId", "")).upper(),
                               int(entry.get("round") or 0),
                               int(stamp) if isinstance(stamp, (int, float)) else 0)


def blocked_notify_text(entry, age_minutes=None):
    age = entry.get("ageMinutes")
    if age is None:
        age = age_minutes
    age_text = "%.0f 分钟" % age if isinstance(age, (int, float)) else "未知"
    return ("【Fleet 阻塞通知】%s 第%s轮 状态=%s；原因=%s；最后活动=%s（%s 无活动）；worker=%s；"
            "请查看并处理（fleetd digest 可看变化）。" % (
                str(entry.get("taskId", "")).upper(),
                entry.get("round") or 0,
                entry.get("status") or "unknown",
                entry.get("reason") or "unknown",
                entry.get("lastActivityAt") or "unknown",
                age_text,
                entry.get("workerSessionId") or "-",
            ))


def _report_notice_covers(entry):
    """True when a delivered report already told the commander about this stall."""
    task = {"id": entry.get("taskId"), "round": entry.get("round")}
    delivered = notify_terminal_entry(report_notify_key(task))
    if not isinstance(delivered, dict) or delivered.get("state") != "sent":
        return False
    delivered_at = parse_iso_timestamp(delivered.get("at"))
    activity = parse_iso_timestamp(entry.get("lastActivityAt"))
    if delivered_at is None or activity is None:
        return False
    if delivered.get("status") != "blocked":
        return False
    return delivered_at.timestamp() >= activity.timestamp() - 2.0


def resolve_block_notice(entry, reason):
    """Mark the block notice for this stall resolved and clear the pinned item."""
    key = blocked_notify_key(entry)
    append_notify_entry(block_notify_path(), {
        "key": key,
        "taskId": str(entry.get("taskId", "")).upper(),
        "round": int(entry.get("round") or 0),
        "state": "resolved",
        "reason": reason,
        "at": iso_now(),
        "resolvedAt": iso_now(),
    })
    resolve_pending_summary(task_id=entry.get("taskId"), kinds=("block",), reason=reason)
    return key


def notify_blocked(entry, commander_session_id, warnings=None, state=None):
    """Queue ONE block notice for the commander (or record why it was suppressed)."""
    task_id = str(entry.get("taskId", "")).upper()
    round_number = int(entry.get("round") or 0)
    if state is not None and _task_is_terminal_or_archived(_task_by_id(state, task_id)):
        key = resolve_block_notice(entry, "resolved: task terminal/archived before delivery")
        return {"state": "resolved", "taskId": task_id, "key": key,
                "reason": "task-terminal"}
    if _report_notice_covers(entry):
        return {"state": "duplicate", "taskId": task_id, "reason": "report already delivered"}
    if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
        open_pending_summary("block", {"id": task_id, "round": round_number,
                                       "title": entry.get("title"),
                                       "status": entry.get("status"),
                                       "workerSessionId": entry.get("workerSessionId")},
                             reason="no commander session pinned",
                             lastActivityAt=entry.get("lastActivityAt"),
                             detail=entry.get("detail"))
        return {"state": "skipped", "taskId": task_id, "reason": "no commander session pinned"}
    key = blocked_notify_key(entry)
    message_id = "fleet-block-" + key.replace(":", "-").lower()
    attempts = 0
    try:
        with file_lock(block_notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(block_notify_path())
            previous = ledger.get(key) or {}
            if previous.get("state") in NOTIFY_TERMINAL_STATES + ("resolved",):
                return {"state": "duplicate", "taskId": task_id, "key": key}
            attempts = int(previous.get("attempts") or 0) + 1 if previous.get("state") == "pending" else 1
            base = {
                "key": key, "taskId": task_id, "round": round_number,
                "messageId": message_id, "sessionId": commander_session_id,
                "via": "blocked", "attempts": attempts,
                "reason": entry.get("reason"), "lastActivityAt": entry.get("lastActivityAt"),
                "detectedAt": entry.get("detectedAt"),
            }
            text = blocked_notify_text(entry)
            try:
                enqueue_relay_notice(commander_session_id, text, message_id, {
                    "source": "fleet-block", "taskId": task_id, "round": round_number,
                    "kind": "blocked", "ledger": "blocked", "ledgerKey": key,
                })
            except OSError as error:
                reason = "relay queue write failed: %s" % error
                append_notify_entry(block_notify_path(), dict(base, state="pending", at=iso_now(), error=reason))
                open_pending_summary("block", {"id": task_id, "round": round_number,
                                               "title": entry.get("title"),
                                               "status": entry.get("status"),
                                               "workerSessionId": entry.get("workerSessionId")},
                                     reason=reason, lastActivityAt=entry.get("lastActivityAt"),
                                     detail=entry.get("detail"), notifyState="pending")
                if attempts >= MAX_NOTIFY_ATTEMPTS:
                    append_notify_entry(block_notify_path(), dict(base, state="dead", at=iso_now(), reason=reason))
                    return {"state": "dead", "taskId": task_id, "key": key, "error": reason}
                return {"state": "pending", "taskId": task_id, "key": key, "error": reason}
            append_notify_entry(block_notify_path(), dict(base, state="sent", at=iso_now(), text=text))
            resolve_pending_summary(task_id=task_id, kinds=("block",))
            return {"state": "sent", "taskId": task_id, "key": key, "messageId": message_id}
    except FleetdError as error:
        if warnings is not None:
            warnings.append("block notice not queued: %s" % error)
        open_pending_summary("block", {"id": task_id, "round": round_number,
                                       "title": entry.get("title"),
                                       "status": entry.get("status"),
                                       "workerSessionId": entry.get("workerSessionId")},
                             reason="notify lock: %s" % error,
                             lastActivityAt=entry.get("lastActivityAt"),
                             detail=entry.get("detail"))
        return {"state": "pending", "taskId": task_id, "key": key, "error": str(error)}


# -- R4: digest -------------------------------------------------------------

def _digest_category(status):
    if status == "passed":
        return "completed"
    if status in ("failed", "paused"):
        return "failed"
    if status == "blocked":
        return "blocked"
    return "produced"


def _task_evidence_count(task):
    evidence = task.get("evidence")
    return len(evidence) if isinstance(evidence, list) else 0


def collect_digest(state, since, now=None, threshold_minutes=None, task_filter=None):
    """Changes since `since`: completed / failed / blocked / produced + pending."""
    now = now or datetime.datetime.now().astimezone()
    since_stamp = parse_iso_timestamp(since)
    if since_stamp is None:
        raise FleetdError("--since must be ISO-8601, e.g. 2026-11-30T10:00:00+08:00")
    since_ms = since_stamp.timestamp()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    completed, failed, blocked, produced = [], [], [], []
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        stamp = parse_iso_timestamp(task.get("updatedAt") or task.get("reportedAt"))
        if stamp is None or stamp.timestamp() < since_ms - 1.0:
            continue
        status = str(task.get("status") or "")
        item = {
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": task.get("workerSessionId") or "",
            "updatedAt": iso_from_ms(int(stamp.timestamp() * 1000)),
            "note": task.get("note") or "",
            "evidenceCount": _task_evidence_count(task),
            "acceptance": task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {},
        }
        category = _digest_category(status)
        if category == "completed":
            completed.append(item)
        elif category == "failed":
            failed.append(item)
        elif category == "blocked":
            blocked.append(item)
        else:
            produced.append(item)
        seen.add(task_id)
    # A worker that finished but never wrote a card still changed state: the
    # host's turn-end ledger is the only durable trace. Surface it as
    # "completed awaiting acceptance" instead of losing it because state.json
    # still says running.
    for entry in _read_jsonl(wake_ledger_path()):
        if entry.get("state") != "sent" or entry.get("via") != "turn-end":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is None or stamp.timestamp() < since_ms - 1.0:
            continue
        task_id = str(entry.get("taskId", "")).upper()
        if not task_id:
            continue
        if task_filter and task_id not in task_filter:
            continue
        existing = next((item for item in completed if item.get("taskId") == task_id), None)
        if existing is not None:
            continue
        if task_id in seen:
            terminal = [item for item in completed + failed + blocked
                        if item.get("taskId") == task_id]
            if terminal:
                continue
            produced = [item for item in produced if item.get("taskId") != task_id]
        completed.append({
            "taskId": task_id,
            "title": "",
            "status": "awaiting-acceptance",
            "round": entry.get("round") or 0,
            "workerSessionId": entry.get("workerSessionId") or "",
            "updatedAt": iso_from_ms(int(stamp.timestamp() * 1000)),
            "note": "worker 已结束本轮但未写卡（turn-end 通知已送达）",
            "evidenceCount": 0,
            "acceptance": {},
            "source": "turn-end",
        })
        seen.add(task_id)
    # A stalled card may not have been re-reported, so its state.json timestamp
    # is old. The detection itself is the change worth surfacing.
    detected, skipped, stats = detect_blocked_tasks(
        tasks, commander=state.get("commanderSessionId"),
        threshold_minutes=threshold_minutes, now=now, task_filter=task_filter)
    for entry in detected:
        stamp = parse_iso_timestamp(entry.get("lastActivityAt") or entry.get("detectedAt"))
        if stamp is not None and stamp.timestamp() < since_ms - 1.0:
            continue
        entry = dict(entry, category="blocked")
        if entry["taskId"] in seen:
            blocked = [item for item in blocked if item.get("taskId") != entry["taskId"]]
            # A running card that is also reported this window belongs to the
            # actionable "blocked" bucket, not to a vanilla "new output" row.
            produced = [item for item in produced if item.get("taskId") != entry["taskId"]]
        blocked.append(entry)
        seen.add(entry["taskId"])
    pending = []
    for entry in read_pending_summary():
        stamp = parse_iso_timestamp(entry.get("at") or entry.get("updatedAt"))
        if stamp is not None and stamp.timestamp() < since_ms - 1.0:
            continue
        pending.append(entry)
    notices = []
    for entry in _read_jsonl(block_notify_path()):
        if entry.get("state") != "sent":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is not None and stamp.timestamp() >= since_ms - 1.0:
            notices.append(entry)
    return {
        "ok": True,
        "since": since_stamp.isoformat(timespec="seconds"),
        "generatedAt": now.isoformat(timespec="seconds"),
        "completed": completed,
        "failed": failed,
        "blocked": blocked,
        "produced": produced,
        "pending": pending,
        "blockNotices": notices,
        "blockedSkipped": skipped,
        "stats": stats,
        "counts": {
            "completed": len(completed),
            "failed": len(failed),
            "blocked": len(blocked),
            "produced": len(produced),
            "pending": len(pending),
            "total": len(completed) + len(failed) + len(blocked) + len(produced),
        },
    }


def read_digest_cursor():
    try:
        with open(digest_cursor_path(), "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_digest_cursor(payload):
    try:
        with file_lock(os.path.join(HOME, "digest-cursor.lock"), timeout=2.0):
            tmp = digest_cursor_path() + ".tmp-%d" % os.getpid()
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, digest_cursor_path())
    except (OSError, FleetdError):
        pass


def resolve_digest_since(explicit):
    since = parse_iso_timestamp(explicit)
    if since is not None:
        return since, "explicit"
    cursor = read_digest_cursor().get("lastRunAt")
    since = parse_iso_timestamp(cursor)
    if since is not None:
        return since, "cursor"
    # First run: a bounded 24h window beats "everything since the epoch".
    return (datetime.datetime.now().astimezone() - datetime.timedelta(hours=24)), "default-24h"


def print_digest(payload):
    print("Fleet digest since %s (generated %s)" % (payload["since"], payload["generatedAt"]))
    labels = (("completed", "完成"), ("failed", "失败"), ("blocked", "阻塞"), ("produced", "新产出"))
    for key, label in labels:
        items = payload.get(key) or []
        print("%s %d:" % (label, len(items)))
        for item in items:
            detail = ""
            if item.get("reason"):
                detail = "  原因=%s" % item["reason"]
            if item.get("note"):
                detail += "  note=%s" % str(item["note"])[:120]
            if item.get("evidenceCount"):
                detail += "  evidence=%s" % item["evidenceCount"]
            print("  %s  %s  round=%s  %s%s" % (
                item.get("taskId"), item.get("status"), item.get("round"),
                item.get("title", ""), detail))
    pending = payload.get("pending") or []
    print("待办摘要 %d:" % len(pending))
    for item in pending:
        print("  %s  %s  %s" % (item.get("taskId"), item.get("kind"),
                                item.get("reason") or ""))
    return payload


# -- R5: unreported reminder ------------------------------------------------

def _sent_times(entries):
    latest = {}
    for entry in entries:
        if entry.get("state") != "sent":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is None:
            continue
        key = str(entry.get("taskId", "")).upper()
        if key and (key not in latest or stamp > latest[key]):
            latest[key] = stamp
    return latest


def _task_is_terminal_or_archived(task):
    """True when a reminder/block notice must be dropped for this card."""
    if not isinstance(task, dict):
        return True
    if task.get("archivedAt"):
        return True
    return str(task.get("status") or "") in REPORT_TERMINAL_STATUSES


def _task_by_id(state, task_id):
    tasks = state.get("tasks") if isinstance(state, dict) and isinstance(state.get("tasks"), list) else []
    wanted = str(task_id).upper()
    for task in tasks:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == wanted:
            return task
    return None


def resolve_reminder_entries(task_id, round_number, reason, ledger=None):
    """Close every unresolved reminder key for one task+round (including old keys)."""
    resolved = []
    entries = read_notify_entries(reminder_ledger_path()) if ledger is None else ledger
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("state") not in ("pending", "sent"):
            continue
        if str(entry.get("taskId", "")).upper() != str(task_id).upper():
            continue
        if int(entry.get("round") or 0) != int(round_number or 0):
            continue
        append_notify_entry(reminder_ledger_path(), {
            "key": key,
            "taskId": str(task_id).upper(),
            "round": int(round_number or 0),
            "state": "resolved",
            "reason": reason,
            "at": iso_now(),
            "resolvedAt": iso_now(),
        })
        resolved.append(key)
    if resolved:
        resolve_pending_summary(task_id=task_id, kinds=("unreported",), reason=reason)
    return resolved


def resolve_stale_reminders(state):
    """Resolve unanswered reminders whose card is already terminal/archived/gone."""
    resolved = []
    entries = read_notify_entries(reminder_ledger_path())
    for key, entry in entries.items():
        if not isinstance(entry, dict) or entry.get("state") not in ("pending", "sent"):
            continue
        task = _task_by_id(state, entry.get("taskId"))
        if not _task_is_terminal_or_archived(task):
            continue
        resolved.extend(resolve_reminder_entries(
            entry.get("taskId"), entry.get("round"),
            "stale: task is terminal/archived (delivery revalidation)",
            ledger={key: entry}))
    return resolved


def compute_unreported(tasks, minutes=None, now=None, task_filter=None,
                       blocked=None, state=None):
    """Completed/blocked cards older than `minutes` with no delivered notice."""
    minutes = unreported_minutes_from_env() if minutes is None else max(0.0, float(minutes))
    now = now or datetime.datetime.now().astimezone()
    task_filter = task_filter or set()
    delivered_reports = _sent_times(_read_jsonl(notify_ledger_path()))
    delivered_blocks = _sent_times(_read_jsonl(block_notify_path()))
    if blocked is None:
        blocked, _skipped, _stats = detect_blocked_tasks(
            tasks, commander=(state or {}).get("commanderSessionId"),
            now=now, task_filter=task_filter)
    blocked_by_id = {str(item.get("taskId", "")).upper(): item for item in blocked}
    items = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        if _task_is_terminal_or_archived(task):
            continue
        status = str(task.get("status") or "")
        blocked_item = blocked_by_id.get(task_id)
        # R5 covers work that is waiting for the commander (completed but not
        # accepted, blocked, or bounced). A passed/failed/archived card is done:
        # a reminder sent before the operator updated it must not be re-sent.
        if status not in ("verifying", "needs_decision", "rework", "blocked") \
                and blocked_item is None:
            continue
        stamp = parse_iso_timestamp(
            (blocked_item or {}).get("lastActivityAt")
            or task.get("updatedAt") or task.get("reportedAt"))
        if stamp is None:
            continue
        age = (now - stamp).total_seconds() / 60.0
        if age < minutes:
            continue
        delivered_at = max(
            [value for value in (delivered_reports.get(task_id), delivered_blocks.get(task_id))
             if value is not None],
            default=None,
        )
        if delivered_at is not None and delivered_at.timestamp() >= stamp.timestamp() - 2.0:
            continue
        kind = "block" if (status == "blocked" or blocked_item is not None) else status
        items.append({
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": task.get("workerSessionId") or "",
            "kind": kind,
            "reason": (blocked_item or {}).get("reason")
            or ("%s 已 %s 分钟" % (status, int(age))),
            "lastActivityAt": stamp.isoformat(timespec="seconds"),
            "ageMinutes": round(age, 1),
            "detail": (blocked_item or {}).get("detail") or "",
        })
    return items


def reminder_key(item):
    """Stable one-unresolved-reminder key per card+round (not per activity time)."""
    return "REMINDER:%s:%d" % (str(item.get("taskId", "")).upper(),
                               int(item.get("round") or 0))


def find_unresolved_reminder(ledger, task_id, round_number):
    """Any sent/pending reminder for this card+round, including legacy keys."""
    task_key = str(task_id).upper()
    round_key = int(round_number or 0)
    for entry in ledger.values():
        if not isinstance(entry, dict) or entry.get("state") not in ("pending", "sent"):
            continue
        if str(entry.get("taskId", "")).upper() != task_key:
            continue
        if int(entry.get("round") or 0) != round_key:
            continue
        return entry
    return None


def reminder_text(item):
    return ("【Fleet 提醒】%s 第%s轮 状态=%s 已 %.0f 分钟未汇报（原因=%s）；"
            "请立即运行 fleetd digest 查看变化并主动汇报。" % (
                item.get("taskId"), item.get("round") or 0, item.get("status"),
                float(item.get("ageMinutes") or 0), item.get("reason") or "-"))


def _dead_pending_summary(item, reason):
    """Append a `dead` line for the pinned pending-summary entry (same key)."""
    task_id = str(item.get("taskId", "")).upper()
    round_number = int(item.get("round") or 0)
    append_pending_summary({
        "key": pending_key("unreported", task_id, round_number),
        "kind": "unreported",
        "taskId": task_id,
        "round": round_number,
        "title": item.get("title") or "",
        "status": item.get("status") or "",
        "workerSessionId": item.get("workerSessionId") or "",
        "state": "dead",
        "reason": reason,
    })


def remind_unreported(items, commander_session_id, warnings=None, state=None):
    """One unresolved reminder per card+round; retry a failed queue write.

    A `pending` reminder is retried on the next pass, up to MAX_NOTIFY_ATTEMPTS
    (the same budget as report notifications). On exhaustion it is dead-lettered
    to `relay-dead.jsonl` and the pinned pending-summary entry is marked `dead`,
    so it neither retries forever nor silently disappears.
    """
    results = []
    ledger = read_notify_entries(reminder_ledger_path())
    for item in items:
        task_id = str(item.get("taskId", "")).upper()
        round_number = int(item.get("round") or 0)
        # Delivery-time revalidation: the card may have been accepted/archived
        # between the scan and this send. A terminal card is dropped and every
        # unresolved reminder key for it is marked `resolved`.
        if state is not None:
            current = _task_by_id(state, task_id)
            if _task_is_terminal_or_archived(current):
                resolved = resolve_reminder_entries(
                    task_id, round_number,
                    "resolved: task is terminal/archived before delivery")
                results.append({"taskId": task_id, "state": "resolved",
                                "reason": "task-terminal", "resolvedKeys": resolved})
                continue
        previous = find_unresolved_reminder(ledger, task_id, round_number)
        if isinstance(previous, dict) and previous.get("state") == "sent":
            # One unresolved reminder per card+round, even if lastActivityAt
            # changed or a legacy timestamped key exists.
            continue
        previous_attempts = int(previous.get("attempts") or 0) if isinstance(previous, dict) else 0
        task = {"id": task_id, "round": round_number,
                "title": item.get("title"), "status": item.get("status"),
                "workerSessionId": item.get("workerSessionId")}
        key = reminder_key(item)
        message_id = "fleet-reminder-" + key.replace(":", "-").lower()
        base = {"key": key, "taskId": task_id, "round": round_number,
                "messageId": message_id, "sessionId": commander_session_id,
                "via": "reminder", "attempts": previous_attempts or 1}
        if previous is None:
            open_pending_summary("unreported", task, reason=item.get("reason"),
                                 lastActivityAt=item.get("lastActivityAt"),
                                 ageMinutes=item.get("ageMinutes"),
                                 detail=item.get("detail"))
        if isinstance(previous, dict) and previous.get("state") == "pending" \
                and previous_attempts >= MAX_NOTIFY_ATTEMPTS:
            reason = "retry limit reached (%d attempts)" % previous_attempts
            dead = dict(base, attempts=previous_attempts, state="dead", at=iso_now(),
                        reason=reason, error=previous.get("error"))
            append_notify_entry(reminder_ledger_path(), dead)
            dead_letter_notice(dead, reason)
            _dead_pending_summary(item, reason)
            results.append({"taskId": task_id, "state": "dead", "key": key,
                            "attempts": previous_attempts, "reason": reason})
            continue
        attempts = previous_attempts + 1 if isinstance(previous, dict) else 1
        base["attempts"] = attempts
        if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
            results.append({"taskId": task_id, "state": "skipped",
                            "reason": "no commander session pinned", "pending": key})
            continue
        try:
            enqueue_relay_notice(commander_session_id, reminder_text(item), message_id, {
                "source": "fleet-reminder", "taskId": task_id,
                "round": round_number, "kind": "unreported",
                "ledger": "reminder", "ledgerKey": key,
            })
        except OSError as error:
            reason = "relay queue write failed: %s" % error
            append_notify_entry(reminder_ledger_path(),
                                dict(base, state="pending", at=iso_now(), error=reason))
            if warnings is not None:
                warnings.append("unreported reminder not queued: %s" % error)
            if attempts >= MAX_NOTIFY_ATTEMPTS:
                dead = dict(base, state="dead", at=iso_now(),
                            reason="retry limit reached (%d attempts)" % attempts,
                            error=reason)
                append_notify_entry(reminder_ledger_path(), dead)
                dead_letter_notice(dead, dead["reason"])
                _dead_pending_summary(item, dead["reason"])
                results.append({"taskId": task_id, "state": "dead", "key": key,
                                "attempts": attempts, "error": reason})
            else:
                results.append({"taskId": task_id, "state": "pending",
                                "key": key, "attempts": attempts, "error": reason})
            continue
        # One terminal line per reminder key: the pinned pending-summary entry is
        # the durable "still open" marker, so the ledger does not need a
        # pre-write `pending` line for a successful send (that looked like a
        # duplicate write to the operator and is only meaningful on failure).
        append_notify_entry(reminder_ledger_path(), dict(base, state="sent", at=iso_now(),
                                                        text=reminder_text(item)))
        results.append({"taskId": task_id, "state": "sent", "messageId": message_id,
                        "attempts": attempts})
    return results


def patrol_once(minutes=None, notify=True, task_filter=None, now=None,
                threshold_minutes=None):
    """One proactive pass: detect blocks, notify the commander, remind unreported."""
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError:
        state = empty_state()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    commander = state.get("commanderSessionId")
    resolved_stale = resolve_stale_reminders(state) if notify else []
    blocked, skipped, stats = detect_blocked_tasks(
        tasks, commander=commander, threshold_minutes=threshold_minutes,
        now=now, task_filter=task_filter)
    block_results = []
    if notify:
        with_warnings = []
        for entry in blocked:
            block_results.append(notify_blocked(entry, commander, warnings=with_warnings,
                                                state=state))
        if with_warnings:
            skipped = list(skipped) + [{"reason": warning} for warning in with_warnings]
    unreported = compute_unreported(tasks, minutes=minutes, now=now,
                                    task_filter=task_filter, blocked=blocked, state=state)
    reminder_results = []
    if notify and unreported:
        reminder_results = remind_unreported(unreported, commander, state=state)
    # Silent-worker net: the same 2-strike rule `sweep` uses, so the watch loop
    # (which only runs patrol) still nudges a worker that ended its turn silently.
    silence = {"strikes": lifecycle().sweep_strikes(None),
               "observed": [], "waiting": [], "nudged": [], "skipped": [], "warnings": []}
    try:
        silence = lifecycle().patrol_silence(
            sys.modules[__name__], state, notify=notify, now=now, minutes=None,
            task_filter=task_filter, persist=notify)
    except (FleetdError, OSError) as error:
        silence["warnings"].append("silence net failed: %s" % error)
    return {
        "ok": True,
        "generatedAt": (now or datetime.datetime.now().astimezone()).isoformat(timespec="seconds"),
        "thresholdMinutes": (block_minutes_from_env() if threshold_minutes is None
                             else threshold_minutes),
        "unreportedMinutes": (unreported_minutes_from_env() if minutes is None else minutes),
        "stats": stats,
        "blocked": blocked,
        "skipped": skipped,
        "blockNotified": block_results,
        "unreported": unreported,
        "reminded": reminder_results,
        "resolvedStale": resolved_stale,
        "silence": silence,
        "pendingSummary": read_pending_summary(),
    }


def command_digest(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    try:
        since, source = resolve_digest_since(getattr(args, "since", None))
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    task_filter = {normalize_task_id(value) for value in getattr(args, "task", None) or []}
    now = datetime.datetime.now().astimezone()
    try:
        payload = collect_digest(state, since.isoformat(timespec="seconds"), now=now,
                                 threshold_minutes=getattr(args, "minutes", None),
                                 task_filter=task_filter)
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    payload["sinceSource"] = source
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
    else:
        print_digest(payload)
    write_digest_cursor({"lastRunAt": payload["generatedAt"], "since": payload["since"]})
    return 0


def command_patrol(args):
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        payload = patrol_once(
            minutes=getattr(args, "minutes", None),
            notify=not (getattr(args, "no_notify", False) or dry_run),
            task_filter={normalize_task_id(value) for value in getattr(args, "task", None) or []},
        )
    except FleetdError as error:
        print("patrol: %s" % error, file=sys.stderr)
        return 1
    payload["dryRun"] = dry_run
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    blocked = payload["blocked"]
    unreported = payload["unreported"]
    prefix = "[dry-run] " if dry_run else ""
    print(prefix + "patrol: blocked=%d unreported=%d pending=%d (threshold=%g min, unreported=%g min)"
          % (len(blocked), len(unreported), len(payload["pendingSummary"]),
             payload["thresholdMinutes"], payload["unreportedMinutes"]))
    for item in blocked:
        print("  blocked %s round=%s reason=%s last=%s"
              % (item["taskId"], item.get("round"), item.get("reason"),
                 item.get("lastActivityAt") or "-"))
    for item in unreported:
        print("  unreported %s status=%s age=%.0fm reason=%s"
              % (item["taskId"], item.get("status"), item.get("ageMinutes") or 0,
                 item.get("reason") or "-"))
    for item in payload["blockNotified"]:
        print("  notify %s -> %s" % (item.get("taskId"), item.get("state")))
    for item in payload["reminded"]:
        print("  remind %s -> %s" % (item.get("taskId"), item.get("state")))
    lifecycle().print_silence(payload.get("silence") or {}, prefix="  ")
    if not blocked and not unreported:
        print("  nothing needs the commander's attention")
    return 0


def apply_report(task_id, status, title=None, acceptance=None, note=None, evidence=None,
                 worker=None, round_number=None, reporter=None, force=False,
                 dry_run=False, strict_evidence=False, lock_timeout=None, objects=None,
                 workspace=None, waiting_on=None, owner=None, next_action=None, strict=False):
    """Read-modify-write one task card under `state.lock`.

    Returns a result dict (never a bare task) so the CLI can show the dry-run
    diff and machine consumers get `before/after/changed`.
    """
    task_id = normalize_task_id(task_id)
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        index = None
        if worker is not None and isinstance(worker, str) and worker.strip() != "":
            index = session_dir_index()
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            now_iso = iso_now()
            warnings = []
            task, before, changed = report_task_update(
                state, task_id, status, title=title, acceptance=acceptance, note=note,
                evidence=evidence, worker=worker, round_number=round_number,
                reporter=reporter, force=force, strict_evidence=strict_evidence,
                index=index, now_iso=now_iso, warnings=warnings, objects=objects,
                workspace=workspace, waiting_on=waiting_on,
                owner=owner, next_action=next_action, strict=strict,
            )
            result = {
                "ok": True,
                "dryRun": bool(dry_run),
                "taskId": task["id"],
                "created": before is None,
                "changed": changed,
                "before": before,
                "task": task,
                "stateFile": state_path(),
                "warnings": warnings,
                "attempts": attempt,
            }
            if dry_run:
                return result
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            new_tasks = []
            replaced = False
            for item in tasks:
                if (not replaced and isinstance(item, dict)
                        and str(item.get("id", "")).upper() == task_id):
                    new_tasks.append(task)
                    replaced = True
                else:
                    new_tasks.append(item)
            if not replaced:
                new_tasks.append(task)
            new_tasks.sort(key=lambda item: str(item.get("id", "")) if isinstance(item, dict) else str(item))
            state["version"] = 2
            state["tasks"] = new_tasks
            state["updatedAt"] = now_iso
            try:
                written = _write_state_atomic(state, guard_raw=raw_before)
            except OSError as error:
                raise FleetdError("cannot write %s: %s" % (state_path(), error))
            if written:
                remember_report_authority(task_id, now_iso, new_tasks, result["warnings"], task)
                # Wake the commander on the next relay tick (hook + next-turn
                # delivery); one notice per taskId+round, retried on failure.
                result["notify"] = notify_report(
                    task, state.get("commanderSessionId"), via="report",
                    warnings=result["warnings"],
                    reporter=task.get("reporterSessionId"),
                )
                if result["notify"].get("state") in ("pending", "dead"):
                    result["warnings"].append("commander wake %s: %s"
                                              % (result["notify"]["state"],
                                                 result["notify"].get("error")))
                elif (result["notify"].get("state") == "skipped"
                        and result["notify"].get("reason") == "no commander session pinned"):
                    # Self/no-worker skips are normal; only an unpinned commander
                    # is worth telling the operator about.
                    result["warnings"].append("commander wake skipped: %s"
                                              % result["notify"].get("reason"))
                retry_pending_notifications(
                    tasks=new_tasks, commander_session_id=state.get("commanderSessionId"),
                    warnings=result["warnings"],
                )
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts" % REPORT_WRITE_ATTEMPTS)


def report_payload(result):
    return {
        "ok": True,
        "dryRun": result["dryRun"],
        "taskId": result["taskId"],
        "created": result["created"],
        "changed": result["changed"],
        "before": result["before"],
        "after": result["task"],
        "stateFile": result["stateFile"],
        "warnings": result["warnings"],
        # How the commander wake-up was handed off: sent/duplicate/pending/dead.
        "notify": result.get("notify"),
    }


def command_report(args):
    """Exit codes: 0 written (or dry-run), 1 invalid input, 3 state/lock failure.

    Display must never turn a successful write into a failure: on a GBK console
    (cp936, the default on zh-CN Windows) the check-mark line raised
    UnicodeEncodeError after state.json had already been written. The human line
    is ASCII-only and the JSON is ASCII-escaped; as a last resort both streams
    replace unencodable characters instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    workspace_value = None
    waiting_on_value = None
    try:
        if getattr(args, "workspace", None) is not None:
            workspace_value = normalize_workspace(args.workspace)
        if getattr(args, "waiting_on", None) is not None:
            waiting_on_value = normalize_waiting_on(args.waiting_on)
    except ReportError as error:
        print("report: %s" % error, file=sys.stderr)
        return 1
    try:
        result = apply_report(
            task_id=args.task, status=args.status, title=args.title,
            acceptance=args.acceptance, note=args.note, evidence=args.evidence,
            worker=args.worker, round_number=getattr(args, "round_number", None),
            reporter=args.reporter, force=args.force, dry_run=args.dry_run,
            strict_evidence=getattr(args, "strict_evidence", False),
            objects=getattr(args, "object", None),
            workspace=workspace_value, waiting_on=waiting_on_value,
            owner=getattr(args, "owner", None),
            next_action=getattr(args, "next_action", None),
            strict=getattr(args, "strict", False),
        )
    except ReportError as error:
        print("report: %s" % error, file=sys.stderr)
        return 1
    except FleetdError as error:
        print("report: error: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        # Unreadable state.json / unwritable state.lock are state failures (3),
        # not invalid input (1): automation must be able to tell them apart.
        print("report: state/lock error: %s" % error, file=sys.stderr)
        return 3
    for warning in result["warnings"]:
        print("warn: %s" % warning, file=sys.stderr)
    if args.json:
        print(json.dumps(report_payload(result), ensure_ascii=True, indent=2))
        return 0
    task = result["task"]
    acceptance = task.get("acceptance") or {}
    if result["dryRun"]:
        print("dry-run: %s %s (state not written)"
              % (result["taskId"], "created" if result["created"] else "updated"))
        print("  changed: %s" % (", ".join(result["changed"]) or "(none)"))
        print("  after:   %s" % json.dumps(task, ensure_ascii=True, sort_keys=True))
        return 0
    print("%s %s  status=%s  round=%s  passed=%s  failed=%s%s" % (
        "created" if result["created"] else "updated",
        result["taskId"], task.get("status"), task.get("round"),
        acceptance.get("passed", 0), acceptance.get("failed", 0),
        ("  worker=" + task["workerSessionId"]) if task.get("workerSessionId") else "",
    ))
    if result["changed"]:
        print("  changed: %s" % ", ".join(result["changed"]))
    if task.get("workspace"):
        print("  workspace: %s" % task["workspace"])
    if task.get("waiting_on"):
        print("  waiting_on: %s" % WAITING_ON_VALUES.get(task["waiting_on"], task["waiting_on"]))
    if task.get("owner"):
        print("  owner:   %s" % task["owner"])
    if task.get("next_action"):
        print("  next:    %s" % _short(task["next_action"], 90))
    print("  state:   %s" % result["stateFile"])
    return 0


# ---------------------------------------------------------------------------
# Archive / restore (visibility without deletion)
#
# `archivedAt` is a durable mark on the card; the host timer and the client
# filter both read it, and neither they nor `archive` ever remove a task.
#   * archive: state write only. `updatedAt` is NOT touched, so the card keeps
#     its age and round; a new report or an explicit restore is the way back.
#   * restore: clear `archivedAt` and bump `updatedAt`, otherwise the host's
#     sweep would immediately re-archive the same old terminal card. The bump
#     changes the report-authority anchor (`reportedAt == updatedAt` is what
#     proves the card still holds what `report` wrote), so restore re-anchors
#     that entry in the same step; archive only mirrors `archivedAt` into it.
# Cards written by the chat parser have no authority entry and need none.
# ---------------------------------------------------------------------------

def _sync_archive_authority(task, tasks, anchor_iso, restore, warnings):
    """Keep report-authority.json consistent with an archive/restore write.

    Without this, a restore's `updatedAt` bump would break the coverage rule
    (`reportedAt == updatedAt`) and the next chat report could overwrite a
    report-owned card. Archive keeps the anchor and only records the flag.
    """
    task_id = str(task.get("id", "")).upper()
    authority = load_report_authority()
    entry = authority.get(task_id)
    report_owned = task.get("source") == "fleetd-report" or isinstance(entry, dict)
    if not report_owned:
        return
    if restore:
        # Restore re-anchors reportedAt/updatedAt. Seed the note/evidence from
        # the existing ledger entry: the card itself may have lost those fields
        # in a host state round-trip, and remember_report_authority copies from
        # `task`, so re-anchoring with a bare card would erase them.
        merged = dict(task)
        if isinstance(entry, dict):
            if "note" not in merged and isinstance(entry.get("note"), str):
                merged["note"] = entry["note"]
            if "noteAt" not in merged and isinstance(entry.get("noteAt"), str):
                merged["noteAt"] = entry["noteAt"]
            if "evidence" not in merged and isinstance(entry.get("evidence"), list):
                merged["evidence"] = [dict(item) for item in entry["evidence"]
                                      if isinstance(item, dict)]
        remember_report_authority(task_id, anchor_iso, tasks, warnings, merged)
    elif not isinstance(entry, dict):
        # `source` says report-owned but the ledger entry is missing (a host
        # rewrite can drop unknown task fields). Recreate it anchored at the
        # UNCHANGED updatedAt: archive must not widen the coverage window.
        updated = task.get("updatedAt")
        anchor = updated if isinstance(updated, str) and updated != "" else anchor_iso
        remember_report_authority(task_id, anchor, tasks, warnings, task)
    authority = load_report_authority()
    entry = authority.get(task_id)
    if not isinstance(entry, dict):
        return
    archived = task.get("archivedAt")
    if isinstance(archived, str) and archived != "":
        entry["archivedAt"] = archived
    else:
        entry.pop("archivedAt", None)
    try:
        write_report_authority(authority)
    except OSError as error:
        warnings.append("report-authority.json not updated: %s" % error)


def archive_task(task_id, restore=False, now_iso=None, lock_timeout=None):
    """Set/clear `archivedAt` on one card under `state.lock`; never deletes it.

    Returns a result dict, including `changed` so an idempotent repeat is
    observable. Unknown task ids raise ReportError (operator error), matching
    the `report` command's exit-code split.
    """
    task_id = normalize_task_id(task_id)
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            target = None
            for task in tasks:
                if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id:
                    target = task
                    break
            if target is None:
                raise ReportError("task %s not found in %s" % (task_id, state_path()))
            now_iso = now_iso or iso_now()
            warnings = []
            current = target.get("archivedAt")
            archived_now = isinstance(current, str) and current != ""
            if restore:
                changed = archived_now
                if changed:
                    target.pop("archivedAt", None)
                    # Grace window: the 24h sweep must not refold the card at once.
                    target["updatedAt"] = now_iso
            else:
                changed = not archived_now
                if changed:
                    target["archivedAt"] = now_iso
            result = {
                "ok": True,
                "taskId": task_id,
                "restored": bool(restore),
                "changed": bool(changed),
                "archivedAt": None if restore else target.get("archivedAt"),
                "task": target,
                "stateFile": state_path(),
                "warnings": warnings,
                "attempts": attempt,
            }
            if not changed:
                return result
            state["version"] = 2
            state["tasks"] = tasks
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                _sync_archive_authority(target, tasks, now_iso, bool(restore), warnings)
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts"
                          % REPORT_WRITE_ATTEMPTS)


def archive_payload(result):
    return {
        "ok": True,
        "taskId": result["taskId"],
        "restored": result["restored"],
        "changed": result["changed"],
        "archivedAt": result["archivedAt"],
        "after": result["task"],
        "stateFile": result["stateFile"],
        "warnings": result["warnings"],
    }


def command_archive(args):
    """Exit codes: 0 written/unchanged, 1 invalid input or unknown task, 3 state failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        result = archive_task(task_id=args.task, restore=bool(getattr(args, "restore", False)))
    except ReportError as error:
        print("archive: %s" % error, file=sys.stderr)
        return 1
    except FleetdError as error:
        print("archive: error: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        print("archive: state/lock error: %s" % error, file=sys.stderr)
        return 3
    for warning in result["warnings"]:
        print("warn: %s" % warning, file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps(archive_payload(result), ensure_ascii=True, indent=2))
        return 0
    if not result["changed"]:
        print("unchanged %s (%s)" % (
            result["taskId"], "not archived" if result["restored"] else "already archived"))
        return 0
    if result["restored"]:
        print("restored %s  state=%s" % (result["taskId"], result["stateFile"]))
    else:
        print("archived %s  archivedAt=%s  state=%s"
              % (result["taskId"], result["archivedAt"], result["stateFile"]))
    return 0


# ---------------------------------------------------------------------------
# Lifecycle garbage collection (`fleetd gc`)
#
# Rules live in `fleet_lifecycle` (shared with the watch loop and patrol):
#   * passed + older than --archive-hours (24h)        -> archive (kept, queryable)
#   * any card without `next_action`                   -> sidebar 「待补充下一步」
# Stuck-worker detection is intentionally NOT here: `sweep` / `patrol` own the
# `turn/end` + silence rules. Dry-run is the default; `--apply` writes state.json.
# ---------------------------------------------------------------------------

def command_gc(args):
    """Exit codes: 0 clean, 2 drift (dry-run plan / skipped apply), 3 state failure."""
    return lifecycle().command_gc(sys.modules[__name__], args)


def load_offsets():
    try:
        with open(offsets_path(), "r", encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return {"version": 1, "sessions": {}}, None
    try:
        offsets = json.loads(raw)
    except ValueError:
        # A corrupt offsets file is recoverable: full reread of every session.
        return {"version": 1, "sessions": {}}, None
    if not isinstance(offsets, dict):
        return {"version": 1, "sessions": {}}, None
    if not isinstance(offsets.get("sessions"), dict):
        offsets["sessions"] = {}
    offsets.setdefault("version", 1)
    return offsets, raw


def save_offsets(offsets, previous_raw):
    os.makedirs(HOME, exist_ok=True)
    data = json.dumps(offsets, ensure_ascii=False, indent=2, sort_keys=True)
    if previous_raw is not None:
        try:
            if json.dumps(json.loads(previous_raw), ensure_ascii=False, indent=2, sort_keys=True) == data:
                return False
        except ValueError:
            pass
    tmp = offsets_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, offsets_path())
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return True


# ---------------------------------------------------------------------------
# Incremental multi-frame zstd scanning
# ---------------------------------------------------------------------------

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _is_frame_start(prefix):
    if prefix[:4] == ZSTD_MAGIC:
        return True
    # Skippable frames: 0x184D2A50..0x184D2A5F, little-endian.
    if len(prefix) >= 4 and prefix[1:4] == b"\x2a\x4d\x18" and 0x50 <= prefix[0] <= 0x5F:
        return True
    return False


def _decompress_frames(data):
    """Decompress complete concatenated zstd frames.

    Returns (frames, consumed_bytes, error). `frames` holds complete frames as
    (start, end, payload); a trailing partial frame is not consumed, so the next
    scan retries it once the writer finishes it.

    Frame ends are found by scanning for the zstd magic instead of handing the
    remaining tail to zstd again for every frame (that is quadratic: a 76 MB /
    30k-frame log took minutes). A candidate boundary is accepted only when
    decompressing exactly [pos:candidate] yields one complete frame, so a magic
    byte sequence inside compressed payload cannot split a frame.
    """
    decompressor = zstd.ZstdDecompressor()
    view = memoryview(data)
    total = len(data)
    starts = [0]
    index = 1
    while True:
        index = data.find(ZSTD_MAGIC, index)
        if index < 0:
            break
        starts.append(index)
        index += 4
    starts.append(total)
    frames = []
    position = 0
    cursor = 1
    last_error = None
    while position < total:
        while cursor < len(starts) and starts[cursor] <= position:
            cursor += 1
        chosen = None
        for candidate in range(cursor, len(starts)):
            end = starts[candidate]
            obj = decompressor.decompressobj()
            try:
                payload = obj.decompress(view[position:end])
            except zstd.ZstdError as error:
                last_error = str(error)
                continue
            if obj.eof and len(obj.unused_data) == 0:
                chosen = (end, payload)
                cursor = candidate
                break
        if chosen is None:
            return frames, position, last_error
        frames.append((position, chosen[0], chosen[1]))
        position = chosen[0]
    return frames, position, None


def scan_session_file(path, record, force_full=False, since_ms=None):
    """Read newly appended frames of one session log.

    Returns (events, new_record, error). The stored byte offset is only trusted
    when the bytes there start a zstd frame; otherwise the whole session is
    re-read (covers offset drift, log rewrites and truncated files).
    `since_ms` filters by the event's own timestamp, so a long-lived file that
    was touched today cannot resurrect last week's report blocks.
    """
    stat = os.stat(path)
    size = stat.st_size
    try:
        offset = 0 if force_full else int(record.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0 or offset > size:
        offset = 0
    if offset > 0:
        with open(path, "rb") as handle:
            handle.seek(offset)
            prefix = handle.read(4)
        if not _is_frame_start(prefix):
            offset = 0  # not on a frame boundary -> full reread
    pending = b""
    if offset > 0:
        try:
            pending = base64.b64decode(record.get("pending") or "")
        except (ValueError, TypeError):
            pending = b""
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read()
    frames, consumed, error = _decompress_frames(data)
    payload = pending + b"".join(frame[2] for frame in frames)
    parts = payload.split(b"\n")
    pending_new = parts.pop() if parts else b""
    events = []
    session_id = os.path.basename(os.path.dirname(path))
    fallback_time_ms = int(stat.st_mtime * 1000)
    for raw_line in parts:
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue  # garbled line: ignore, never invent a task
        text = assistant_message_text(event)
        if text is None or "汇报" not in text:
            continue
        reports = parse_reports(text)
        if not reports:
            continue
        seq = event.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, (int, float)):
            seq = None
        event_time = event.get("time")
        if isinstance(event_time, bool) or not isinstance(event_time, (int, float)):
            event_time = fallback_time_ms
        if since_ms is not None and int(event_time) < since_ms:
            continue
        events.append({
            "sessionId": session_id,
            "seq": int(seq) if seq is not None else None,
            "timeMs": int(event_time),
            "reports": reports,
            "path": path,
        })
    new_offset = offset + consumed
    new_record = {
        "offset": new_offset,
        "pending": base64.b64encode(pending_new).decode("ascii") if pending_new else "",
        "size": new_offset,
        "mtime_ns": os.stat(path).st_mtime_ns,
    }
    return events, new_record, error


def discover_session_files(since_date=None, all_files=False):
    paths = glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd"))
    if all_files or since_date is None:
        return sorted(paths)
    cutoff = datetime.datetime.combine(since_date, datetime.time.min).timestamp()
    selected = []
    for path in paths:
        try:
            if os.path.getmtime(path) >= cutoff:
                selected.append(path)
        except OSError:
            continue
    return sorted(selected)


def session_file_index():
    """One glob pass: {session key: session.v4.jsonl.zstd path}."""
    paths = {}
    for path in glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd")):
        paths[session_key(os.path.basename(os.path.dirname(path)))] = path
    return paths


def session_turn_state(path):
    """Summarise one session log without modifying it.

    Returns {"events", "lastType", "lastTimeMs", "turn", "error", "warning"}.
    `turn` is "ended" only when the newest turn boundary event is `turn/end`,
    i.e. the worker is idle and will not append again until it is prompted.
    A partial trailing zstd frame is a warning (the committed frames still
    count); an unreadable file or a log with no complete frame is an error.
    """
    result = {"events": 0, "lastType": None, "lastTimeMs": None,
              "turn": "unknown", "error": None, "warning": None}
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as error:
        result["error"] = "log unreadable: %s" % error
        return result
    frames, _consumed, decompress_error = _decompress_frames(data)
    if decompress_error is not None:
        message = "zstd: %s" % decompress_error
        if frames:
            result["warning"] = message
        else:
            result["error"] = message
            return result
    if not frames:
        result["error"] = "no complete zstd frame in the log"
        return result
    last_turn = None
    for raw_line in b"".join(frame[2] for frame in frames).split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue  # a garbled line never invents a turn boundary
        if not isinstance(event, dict):
            continue
        result["events"] += 1
        kind = event.get("type")
        if isinstance(kind, str) and kind != "":
            result["lastType"] = kind
            if kind in ("turn/end", "turn/start"):
                last_turn = kind
        stamp = event.get("time")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            result["lastTimeMs"] = int(stamp)
    if last_turn == "turn/end":
        result["turn"] = "ended"
    elif last_turn == "turn/start":
        result["turn"] = "running"
    else:
        result["turn"] = "unknown"
    return result


SWEEP_NOTE = "worker 已结束，待验收"
# Cards --apply may move to verifying. `verifying` is already in the acceptance
# queue and needs_decision is waiting for the operator: neither is rewritten.
SWEEP_MARK_STATUSES = frozenset({"queued", "dispatched", "running", "rework"})
SWEEP_KEEP_STATUSES = frozenset({"verifying", "needs_decision"})


def sweep_suggested_action(status):
    if status == "verifying":
        return "人工验收后 report passed/failed"
    if status == "needs_decision":
        return "先拍板，再派回 worker"
    if status in SWEEP_MARK_STATUSES:
        return "sweep --apply 标 verifying（不判 passed/failed）"
    return "检查卡片状态"


def _iso_from_ms(milliseconds):
    try:
        return datetime.datetime.fromtimestamp(int(milliseconds) / 1000.0).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def scan_worker_sessions(tasks, commander=None, task_filter=None, session_filter=None):
    """Find cards whose bound worker is idle at a `turn/end` but not terminal.

    Returns (candidates, skipped, stats). Only reads session logs; the caller
    decides whether to apply anything. Missing/corrupt logs are reported in
    `skipped` with a reason instead of aborting the whole sweep.
    """
    paths = session_file_index()
    candidates = []
    skipped = []
    stats = {"cards": 0, "nonTerminal": 0, "sessionsRead": 0, "ended": 0, "stillRunning": 0}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        stats["cards"] += 1
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        status = str(task.get("status") or "")
        worker = task.get("workerSessionId")
        worker = worker if isinstance(worker, str) else ""
        if worker.strip() == "" or status in REPORT_TERMINAL_STATUSES:
            continue
        stats["nonTerminal"] += 1
        if session_filter and session_key(worker) != session_key(session_filter):
            continue
        if isinstance(commander, str) and commander.strip() != "" \
                and session_key(worker) == session_key(commander):
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "worker binding is the commander session"})
            continue
        path = paths.get(session_key(worker))
        if path is None:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "session log not found under %s" % SESSIONS})
            continue
        stats["sessionsRead"] += 1
        summary = session_turn_state(path)
        if summary["error"] is not None:
            skipped.append({"taskId": task_id, "workerSessionId": worker, "path": path,
                            "reason": summary["error"]})
            continue
        if summary["turn"] == "running":
            stats["stillRunning"] += 1
            continue
        if summary["turn"] != "ended":
            skipped.append({"taskId": task_id, "workerSessionId": worker, "path": path,
                            "reason": "no complete turn boundary in the log (last=%s)"
                                      % summary["lastType"]})
            continue
        stats["ended"] += 1
        last_ms = summary["lastTimeMs"]
        if last_ms is None:
            try:
                last_ms = int(os.path.getmtime(path) * 1000)
            except OSError:
                last_ms = None
        entry = {
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": worker,
            "sessionPath": path,
            "lastEvent": summary["lastType"],
            "lastActivityAt": _iso_from_ms(last_ms),
            "lastActivityMs": last_ms,
            "suggestedAction": sweep_suggested_action(status),
            "apply": status in SWEEP_MARK_STATUSES,
        }
        if summary["warning"] is not None:
            entry["warning"] = summary["warning"]
        candidates.append(entry)
    candidates.sort(key=lambda item: (item["status"] in SWEEP_KEEP_STATUSES, item["taskId"]))
    return candidates, skipped, stats


def apply_sweep_marks(candidates, note=SWEEP_NOTE, lock_timeout=None):
    """Move the selected cards to `verifying` and write `note`; nothing else.

    Deliberately never writes passed/failed: acceptance is the operator's call.
    Cards already `verifying`/`needs_decision` are returned as unchanged, and a
    card that changed status since the scan is skipped instead of overwritten.
    """
    wanted = {item["taskId"] for item in candidates if item.get("apply")}
    unchanged = [{"taskId": item["taskId"], "status": item["status"]}
                 for item in candidates if not item.get("apply")]
    if not wanted:
        return {"applied": [], "unchanged": unchanged, "warnings": []}
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    applied = []
    warnings = []
    with file_lock(state_lock_path(), timeout=timeout):
        for _attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            now_iso = iso_now()
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            applied = []
            changed_any = False
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id", "")).upper()
                if task_id not in wanted:
                    continue
                current = str(task.get("status") or "")
                if current in SWEEP_MARK_STATUSES:
                    task["status"] = "verifying"
                    task["note"] = note
                    task["noteAt"] = now_iso
                    task["updatedAt"] = now_iso
                    applied.append({"taskId": task_id, "from": current, "to": "verifying", "note": note})
                    changed_any = True
                else:
                    unchanged.append({"taskId": task_id, "status": current})
            if not changed_any:
                return {"applied": [], "unchanged": unchanged, "warnings": warnings}
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                return {"applied": applied, "unchanged": unchanged, "warnings": warnings}
            warnings.append("state.json changed during the sweep; retried")
    raise FleetdError("state.json kept changing; gave up after %d attempts" % REPORT_WRITE_ATTEMPTS)


SWEEP_COLUMNS = ("TASK", "STATUS", "ROUND", "WORKER SESSION", "LAST ACTIVITY", "SUGGESTED ACTION")


def _print_sweep_table(candidates):
    rows = []
    for item in candidates:
        rows.append((
            item["taskId"],
            item["status"],
            str(item["round"]),
            item["workerSessionId"],
            item["lastActivityAt"] or "-",
            item["suggestedAction"],
        ))
    widths = [len(header) for header in SWEEP_COLUMNS]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(SWEEP_COLUMNS)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))


def command_sweep(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("sweep: %s" % error, file=sys.stderr)
        return 1
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    task_filter = None
    if getattr(args, "task", None):
        task_filter = {normalize_task_id(value) for value in args.task}
    commander = state.get("commanderSessionId")
    candidates, skipped, stats = scan_worker_sessions(
        tasks, commander=commander, task_filter=task_filter,
        session_filter=getattr(args, "session", None),
    )
    applied = {"applied": [], "unchanged": [], "warnings": []}
    if getattr(args, "apply", False) and candidates:
        try:
            applied = apply_sweep_marks(candidates)
        except FleetdError as error:
            print("sweep --apply: %s" % error, file=sys.stderr)
            return 1
    # Silent-worker net: the worker ended a turn and did not report. The
    # same pass runs inside patrol, so the watch loop enforces it too.
    silence = {"strikes": lifecycle().sweep_strikes(getattr(args, "strikes", None)),
               "observed": [], "waiting": [], "nudged": [], "skipped": [], "warnings": []}
    try:
        silent = lifecycle().detect_silent_workers(
            sys.modules[__name__], tasks, candidates,
            minutes=getattr(args, "minutes", None), task_filter=task_filter)
        silence = lifecycle().record_and_escalate_silence(
            sys.modules[__name__], silent, notify=bool(getattr(args, "nudge", True)),
            strikes=getattr(args, "strikes", None), commander=commander)
        silence["silent"] = silent
    except (FleetdError, OSError) as error:
        silence["warnings"].append("silence net failed: %s" % error)
    payload = {
        "ok": True,
        "generatedAt": iso_now(),
        "home": HOME,
        "sessions": SESSIONS,
        "apply": bool(getattr(args, "apply", False)),
        "stats": stats,
        "candidates": candidates,
        "skipped": skipped,
        "applied": applied["applied"],
        "unchanged": applied["unchanged"],
        "warnings": applied["warnings"],
        "silence": silence,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not candidates:
        print("sweep: no card is waiting for acceptance (%d cards, %d non-terminal, %d session logs read)"
              % (stats["cards"], stats["nonTerminal"], stats["sessionsRead"]))
    else:
        print("sweep: %d card(s) whose worker ended a turn but is not accepted yet "
              "(%d cards, %d non-terminal, %d session logs read)"
              % (len(candidates), stats["cards"], stats["nonTerminal"], stats["sessionsRead"]))
        _print_sweep_table(candidates)
    if skipped:
        print()
        print("skipped %d card(s):" % len(skipped))
        for item in skipped:
            print("  %s  %s  %s" % (item.get("taskId", "?"), item.get("workerSessionId", "?"),
                                    item.get("reason", "")))
    if applied["applied"]:
        print()
        for item in applied["applied"]:
            print("applied %s: %s -> %s (%s)" % (item["taskId"], item["from"], item["to"], item["note"]))
    elif getattr(args, "apply", False):
        print()
        print("apply: nothing changed (cards already verifying/needs_decision are left to the operator)")
    lifecycle().print_silence(silence)
    for warning in applied["warnings"]:
        print("  warning: %s" % warning, file=sys.stderr)
    for warning in silence.get("warnings") or []:
        print("  warning: %s" % warning, file=sys.stderr)
    return 0


def scan_once(since_date=None, all_files=False, force_full=False, verbose=False,
              respect_reported=True):
    """One scan pass: decompress new bytes, apply reports, persist offsets."""
    if since_date is None and not all_files:
        since_date = datetime.date.today()
    since_ms = None
    if since_date is not None and not all_files:
        since_ms = int(datetime.datetime.combine(since_date, datetime.time.min).timestamp() * 1000)
    with file_lock(parse_lock_path(), timeout=30.0):
        offsets, previous_raw = load_offsets()
        sessions = offsets["sessions"]
        paths = discover_session_files(since_date, all_files)
        events = []
        read_count = 0
        errors = []
        for path in paths:
            try:
                stat = os.stat(path)
            except OSError as error:
                errors.append("%s: %s" % (path, error))
                continue
            record = sessions.get(path) or {}
            if not isinstance(record, dict):
                record = {}
            if (not force_full
                    and record.get("size") == stat.st_size
                    and record.get("mtime_ns") == stat.st_mtime_ns):
                continue
            try:
                file_events, new_record, error = scan_session_file(
                    path, record, force_full, since_ms=since_ms)
            except OSError as error:
                errors.append("%s: %s" % (path, error))
                continue
            read_count += 1
            sessions[path] = new_record
            events.extend(file_events)
            if error:
                errors.append("%s: %s" % (path, error))
                if verbose:
                    print("warn: %s: %s" % (path, error), file=sys.stderr)
        events.sort(key=lambda item: (item["timeMs"], item["seq"] if item["seq"] is not None else -1))
        report_count = sum(len(item["reports"]) for item in events)
        if force_full or read_count > 0:
            result = apply_report_events(events, respect_reported=respect_reported)
            offsets_saved = save_offsets(offsets, previous_raw)
        else:
            result = {"written": False, "tasks": None, "attempts": 0, "skipped_report_source": 0,
                      "notified": 0}
            offsets_saved = False
    # Every watch cycle retries any wake-up whose queue append failed earlier;
    # after MAX_NOTIFY_ATTEMPTS it is dead-lettered instead of retried forever.
    retried_notifications = 0
    try:
        retried_notifications = len(retry_pending_notifications())
    except (OSError, FleetdError):
        retried_notifications = 0
    return {
        "session_files": len(paths),
        "files_read": read_count,
        "events": len(events),
        "reports": report_count,
        "state_written": bool(result.get("written")),
        "tasks": result.get("tasks"),
        "offsets_saved": offsets_saved,
        "skipped_report_source": int(result.get("skipped_report_source") or 0),
        "notified": int(result.get("notified") or 0),
        "notifications_retried": retried_notifications,
        "errors": errors,
        "updated_task_ids": sorted({report["taskId"] for item in events for report in item["reports"]}),
    }


def _print_scan_result(result, verbose=False):
    line = (
        "parse-reports: sessions=%d read=%d events=%d reports=%d state_written=%s "
        "offsets_saved=%s skipped_report_source=%d"
        % (
            result["session_files"],
            result["files_read"],
            result["events"],
            result["reports"],
            "yes" if result["state_written"] else "no",
            "yes" if result["offsets_saved"] else "no",
            result["skipped_report_source"],
        )
    )
    print(line)
    tasks = result.get("tasks") or []
    wanted = set(result.get("updated_task_ids") or [])
    shown = 0
    for task in tasks:
        if wanted and task.get("id") not in wanted:
            continue
        acceptance = task.get("acceptance") or {}
        print(
            "  %s  %-14s round=%s worker=%s  ✅%s/❌%s  %s"
            % (
                task.get("id"),
                task.get("status"),
                task.get("round"),
                task.get("workerSessionId") or "-",
                acceptance.get("passed", 0),
                acceptance.get("failed", 0),
                task.get("title", ""),
            )
        )
        shown += 1
        if shown >= 20:
            print("  ... (more tasks omitted)")
            break
    for error in result.get("errors") or []:
        print("warn: %s" % error, file=sys.stderr)


def command_parse_reports(args):
    since_date = None
    if args.since:
        try:
            since_date = datetime.datetime.strptime(args.since, "%Y-%m-%d").date()
        except ValueError:
            raise SystemExit("--since must be YYYY-MM-DD")
    if args.all:
        since_date = None
    if not args.watch:
        try:
            result = scan_once(since_date=since_date, all_files=args.all, force_full=args.full,
                               respect_reported=not args.overwrite_reported)
        except FleetdError as error:
            print("parse-reports: error: %s" % error, file=sys.stderr)
            return 1
        _print_scan_result(result, args.verbose)
        return 0
    print(
        "parse-reports: watching %s every %.1fs (Ctrl+C to stop)"
        % (SESSIONS, args.interval),
        flush=True,
    )
    started_epoch = fleet_identity.process_start_epoch(os.getpid()) if fleet_identity else None
    # Lifetime per-home lock: one watcher per FLEET_HOME. Two homes may each run
    # one watcher; a second watcher on the same home exits instead of racing on
    # parse-offsets.json. The lock dies with the process (no stale-lock cleanup).
    try:
        with file_lock(watch_lock_path(), timeout=1.0):
            return _watch_loop(args, started_epoch, since_date)
    except FleetdError as error:
        print("parse-reports: another watcher already owns %s: %s"
              % (watch_lock_path(), error), file=sys.stderr, flush=True)
        return 2


def _watch_loop(args, started_epoch, since_date):
    cycle = 0
    last_patrol = 0.0
    last_gc = 0.0
    write_watch_heartbeat(0, args.interval, state="starting", started_epoch=started_epoch)
    try:
        while True:
            if os.path.exists(watch_stop_path()):
                print("parse-reports: stop request seen", flush=True)
                break
            cycle += 1
            stamp = datetime.datetime.now().strftime("%H:%M:%S")
            cycle_since = since_date if (args.since or args.all) else datetime.date.today()
            try:
                result = scan_once(since_date=cycle_since, all_files=args.all,
                                   respect_reported=not args.overwrite_reported)
                print(
                    "[%s] #%d sessions=%d read=%d events=%d reports=%d state_written=%s "
                    "skipped_report_source=%d"
                    % (
                        stamp,
                        cycle,
                        result["session_files"],
                        result["files_read"],
                        result["events"],
                        result["reports"],
                        "yes" if result["state_written"] else "no",
                        result["skipped_report_source"],
                    ),
                    flush=True,
                )
                if result["state_written"]:
                    _print_scan_result(result, args.verbose)
                for error in result["errors"]:
                    print("[%s] warn: %s" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, result=result,
                                      started_epoch=started_epoch)
            except FleetdError as error:
                print("[%s] error: %s (retrying)" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, state="error", error=error,
                                      started_epoch=started_epoch)
            except OSError as error:
                print("[%s] error: %s (retrying)" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, state="error", error=error,
                                      started_epoch=started_epoch)
            # R2/R5 proactive pass: block detection and stale-unreported
            # reminders are relatively expensive (one session-log read per
            # active card), so run them on their own slower cadence. Both are
            # idempotent through their ledgers.
            if not getattr(args, "no_patrol", False):
                patrol_interval = max(5.0, float(getattr(args, "patrol_interval", 30.0)))
                if time.monotonic() - last_patrol >= patrol_interval:
                    try:
                        patrol = patrol_once(
                            minutes=getattr(args, "unreported_minutes", None),
                            notify=True,
                        )
                        last_patrol = time.monotonic()
                        if patrol["blocked"] or patrol["unreported"]:
                            print("[%s] patrol: blocked=%d unreported=%d pending=%d"
                                  % (stamp, len(patrol["blocked"]),
                                     len(patrol["unreported"]),
                                     len(patrol["pendingSummary"])), flush=True)
                    except (FleetdError, OSError) as error:
                        last_patrol = time.monotonic()
                        print("[%s] patrol error: %s (retrying)" % (stamp, error),
                              file=sys.stderr, flush=True)
            # Lifecycle pass: the same rules as `fleetd gc`, applied on a slow
            # cadence so the board cleans itself without an operator. Archiving
            # and the `stale` mark are view flags on the card (never a delete).
            if not getattr(args, "no_gc", False):
                gc_interval = max(30.0, float(getattr(args, "gc_interval", 300.0)))
                if time.monotonic() - last_gc >= gc_interval:
                    try:
                        gc_result = lifecycle().gc_cycle(sys.modules[__name__], apply=True)
                        last_gc = time.monotonic()
                        # Converged rule set: gc only archives passed cards; the
                        # payload is {"plan", "window", "result": {"archived", ...}}.
                        archived = gc_result["result"]["archived"]
                        if archived:
                            print("[%s] gc: archived=%d plan=%d"
                                  % (stamp, len(archived), len(gc_result["plan"])), flush=True)
                    except (FleetdError, OSError) as error:
                        last_gc = time.monotonic()
                        print("[%s] gc error: %s (retrying)" % (stamp, error),
                              file=sys.stderr, flush=True)
            time.sleep(max(args.interval, 0.2))
    except KeyboardInterrupt:
        print("parse-reports: stopped", flush=True)
        return 0
    finally:
        mark_watch_stopped(cycle, args.interval, started_epoch)


# ---------------------------------------------------------------------------
# 工作区总览 / 接班简报 / 现在该做的三件事（收敛版）
#
# 真实痛点不是「卡片状态机」，而是：同时开多个工作区长期干活，却要来回切会话、
# 切大脑。所以这里只做两件事——「工作区总览」和「接班」：
#   * overview  每工作区一行：正在做什么 / 是否需要你 / 下一步；末尾「跨工作区
#               待办」≤5 条。全文 ≤800 字；--json 机读；--write 覆盖 state\overview.md。
#   * brief     ≤1200 字接班简报，新会话 30 秒接上
#               （当前目标 / 各工作区状态 / 待决策 / 硬规矩）。
#   * next      极简：只列 3 条「现在就该问用户 / 就该派」，不排队、不做依赖图。
#
# 数据（全部只读、不联网）：state.json（卡片）+ worker 会话日志尾部（事件+时间）
# + state\fleet_watch\state.json（MR 评审/pipeline 事实）+ heartbeat.json
# + state\fleet_watch\targets.json（工作区登记表，只用来取名字，T179 维护）。
# 卡片字段只加两个：workspace（工作区路径/简称）、waiting_on（user/dev/prod/无）。
# ---------------------------------------------------------------------------

OVERVIEW_TEXT_BUDGET = 800
BRIEF_TEXT_BUDGET = 1200
NEXT_LIMIT = 3
OVERVIEW_TODO_LIMIT = 5
OVERVIEW_FILE = "overview.md"
# 工作区根目录：库里其他命令（watch/inbox/threads）也读它，别删。
FLEET_WORKSPACE = os.path.expanduser(
    str(os.environ.get("FLEET_WORKSPACE") or _config_path("core", "workspace") or HOME))
# waiting_on 的合法值："" = 无（不等人）。中英文写法都收。
WAITING_ON_VALUES = {"user": "用户", "dev": "dev 环境", "prod": "生产环境", "": "无"}
WAITING_ON_ALIASES = {
    "user": "user", "用户": "user", "你": "user", "等用户": "user",
    "dev": "dev", "开发": "dev", "dev环境": "dev", "dev 环境": "dev", "测试": "dev", "beta": "dev",
    "prod": "prod", "生产": "prod", "生产环境": "prod", "线上": "prod",
    "": "", "none": "", "no": "", "无": "", "-": "", "none（无）": "",
}
_SESSION_TAIL_CACHE = {}
# 会话日志事件类型 -> 人话（简报是给人看的，认不出的类型原样显示）。
EVENT_LABELS = {
    "turn/start": "回合开始",
    "turn/end": "回合结束",
    "step/start": "步骤开始",
    "step/end": "步骤结束",
    "user/message": "收到指令",
    "assistant/message": "输出中",
    "job/registered": "任务已登记",
    "agent/inbox/splice": "收件箱更新",
    "session/start": "会话开始",
    "session/end": "会话结束",
}
# 硬规矩（与仓库级规则一致；改这里要同步 docs/orchestrator-protocol.md §11）。
BRIEF_HARD_RULES = (
    "派发任务书写清【任务】【工作区】【验收标准】；worker 只在该工作区目录内改动。",
    "推送前先跑项目自己的测试/评审；没有证据就写「未验证」，不得声称已评审。",
    "部署/发布由总监工决定；worker 不自行触发部署或发布。",
    "收尾写卡：每轮结束用 `fleetd report` 写状态与证据，交班靠文件不靠上下文。",
)


def overview_path():
    """`--write` 的落点：state\\overview.md（可用 FLEET_OVERVIEW_OUT 覆盖）。"""
    override = os.environ.get("FLEET_OVERVIEW_OUT")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    if os.environ.get("FLEET_HOME"):
        # 测试/并排验证用独立 FLEET_HOME 时，不往真实工作区写快照。
        return os.path.join(HOME, OVERVIEW_FILE)
    return os.path.join(FLEET_WORKSPACE, "state", OVERVIEW_FILE)


def _now_local():
    return datetime.datetime.now().astimezone()


def _local_iso(now=None):
    return (now or _now_local()).astimezone().isoformat(timespec="seconds")


def _short(text, limit):
    text = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[:max(1, limit - 1)] + "…"


def _fmt_age(minutes):
    if minutes is None:
        return "?"
    minutes = int(round(minutes))
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return "%dm" % minutes
    hours, rest = divmod(minutes, 60)
    if hours < 24:
        return "%dh%02dm" % (hours, rest)
    return "%dd%02dh" % (hours // 24, hours % 24)


def _fmt_ago(minutes):
    if minutes is None:
        return "时间未知"
    if int(round(minutes)) < 1:
        return "刚刚"
    return "%s前" % _fmt_age(minutes)


def _fmt_clock(value):
    try:
        stamp = parse_iso_timestamp(value)
    except (OSError, OverflowError, ValueError):
        return "-"
    if stamp is None:
        return "-"
    return stamp.astimezone().strftime("%H:%M")


def _ms_of(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    try:
        stamp = parse_iso_timestamp(value)
    except (OSError, OverflowError, ValueError):
        return None
    return int(stamp.timestamp() * 1000) if stamp is not None else None


def _minutes_since_ms(milliseconds, now=None):
    if milliseconds is None:
        return None
    now = now or _now_local()
    return max(0.0, (now.timestamp() * 1000 - milliseconds) / 60000.0)


def _task_id(task):
    return str((task or {}).get("id", "")).upper()


# -- 卡片字段：workspace / waiting_on ---------------------------------------

def normalize_workspace(value):
    """`--workspace` 输入 -> 存进卡片的字符串（路径或简称，≤160 字）。"""
    if value is None:
        return None
    text = " ".join(str(value).split())
    if len(text) > 160:
        raise ReportError("--workspace is too long (%d chars; max 160)" % len(text))
    return text


def normalize_waiting_on(value):
    """`--waiting-on` -> user|dev|prod|""（空串=无）。未知值直接报错，不猜。"""
    if value is None:
        return None
    key = str(value).strip().lower()
    if key in WAITING_ON_ALIASES:
        return WAITING_ON_ALIASES[key]
    raise ReportError("--waiting-on must be one of user/dev/prod/none (or 用户/开发/生产/无), got %r"
                      % (value,))


def card_workspace(task):
    value = task.get("workspace") if isinstance(task, dict) else None
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def card_waiting_on(task):
    value = task.get("waiting_on") if isinstance(task, dict) else None
    if not isinstance(value, str):
        return ""
    return WAITING_ON_ALIASES.get(value.strip().lower(), "")


# -- 工作区：登记表 + 会话目录名还原 ---------------------------------------

def workspace_registry_path():
    override = os.environ.get("FLEET_WORKSPACES_FILE")
    if isinstance(override, str) and override.strip() != "":
        return os.path.expanduser(override.strip())
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "targets.json")


def load_workspace_registry():
    """工作区登记表：{path 归一化 -> {name, path, mrs, ...}} + 列表。"""
    path = workspace_registry_path()
    by_path, rows = {}, []
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return by_path, rows, {"path": path, "exists": os.path.exists(path)}
    for item in (data.get("workspaces") or []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("path") or "").strip()
        ws_path = str(item.get("path") or "").strip()
        if not name and not ws_path:
            continue
        row = dict(item, name=name, path=ws_path)
        rows.append(row)
        for key in {name, ws_path}:
            if key:
                by_path[_workspace_key(key)] = row
    return by_path, rows, {"path": path, "exists": True}


def _workspace_key(text):
    return str(text or "").replace("/", "\\").rstrip("\\").strip().lower()


WORKSPACE_DIR_PREFIX = "--"


def _split_workspace_dir(name):
    """`--D-fleetcord--` -> ("D:", ["dsh", "fleet"])；不是工作区目录名就返回 None。"""
    text = str(name or "")
    if not (text.startswith(WORKSPACE_DIR_PREFIX) and text.endswith(WORKSPACE_DIR_PREFIX)
            and len(text) > 4):
        return None
    body = text[len(WORKSPACE_DIR_PREFIX):-len(WORKSPACE_DIR_PREFIX)]
    if len(body) < 2 or not body[0].isalpha() or body[1] != "-":
        return None
    return body[0].upper() + ":", [part for part in body[2:].split("-") if part]


def decode_workspace_dir(name):
    """会话目录名 -> 工作区路径（尽力还原：用 isdir 验证哪种切分真实存在）。

    还原不出来就退回目录名本身（`--demo-drill--` -> `demo-drill`），只当分组标签用。
    """
    parsed = _split_workspace_dir(name)
    if parsed is None:
        return str(name or "").strip("-")
    drive, tokens = parsed

    def walk(index, built):
        if index == len(tokens):
            return built if os.path.isdir(built) else None
        for end in range(index + 1, len(tokens) + 1):
            candidate = os.path.join(built, "-".join(tokens[index:end]))
            if not os.path.isdir(candidate):
                continue
            found = walk(end, candidate)
            if found:
                return found
        return None

    found = walk(0, drive + "\\")
    return found or "-".join(tokens)


def workspace_label(path, registry_by_path):
    """工作区显示名：登记表优先（前端 !554），否则路径末段，再否则原样。"""
    row = registry_by_path.get(_workspace_key(path))
    if row and row.get("name"):
        return row["name"]
    text = str(path or "").rstrip("\\")
    if text == "":
        return "未标注工作区"
    tail = re.split(r"[\\/]", text)[-1] or text
    return tail if len(tail) <= 24 else tail[:23] + "…"


# -- `fleetd ls`：按工作区分组的只读视图 ------------------------------------
#
# Default grouping is the workspace path stored on the card (T181 field), with
# the registry (`state\fleet_watch\targets.json`) only supplying a display name.
# A card with no workspace falls into 「未标注工作区」. Only passed/paused cards
# and explicit `archivedAt` folds are hidden by default; `--all` brings them back.
# The row contract is exactly: card id, status, one-line title, owner,
# waiting_on, last activity time.

LS_HIDDEN_BY_DEFAULT = ("passed", "paused")


def _ls_last_activity_at(task):
    for field in ("lastActivityAt", "updatedAt", "reportedAt", "noteAt", "ownerAt"):
        value = task.get(field) if isinstance(task, dict) else None
        if isinstance(value, str) and value.strip() != "":
            return value
    return ""


def _ls_workspace(task, registry_rows, aliases):
    """Card workspace, falling back to the registry row for its owner/worker.

    Cheap and offline: cards written before T181 have no `workspace`, but the
    workspace registry already ties backend/frontend to their worker aliases.
    """
    workspace = card_workspace(task)
    if workspace:
        return workspace
    candidates = []
    owner = str(task.get("owner") or "").strip().lower()
    if owner:
        candidates.append(owner)
    worker_session = task.get("workerSessionId")
    if isinstance(worker_session, str) and worker_session.strip():
        key = session_key(worker_session)
        candidates.extend(alias for alias, sid in aliases.items()
                          if isinstance(sid, str) and session_key(sid) == key)
    for row in registry_rows:
        if not isinstance(row, dict):
            continue
        needles = {str(row.get("worker") or "").strip().lower(),
                   str(row.get("session") or "").strip().lower()}
        needles.discard("")
        if needles.intersection(candidates):
            return str(row.get("path") or "")
    return ""


def build_ls_row(task, now=None):
    now = now or _now_local()
    stamp = _ms_of(_ls_last_activity_at(task))
    age = _minutes_since_ms(stamp, now)
    return {
        "taskId": _task_id(task),
        "status": str(task.get("status") or ""),
        "title": _short(task.get("title") or task.get("id") or "-", 60),
        "owner": str(task.get("owner") or "-"),
        "waitingOn": card_waiting_on(task) or "-",
        "lastActivityAt": _ls_last_activity_at(task),
        "lastActivity": _fmt_ago(age),
        "ageMinutes": round(age, 1) if age is not None else None,
        "workspace": card_workspace(task),
        "archived": bool(task.get("archivedAt")),
    }


def _ls_group_label(path, registry_by_path):
    label = workspace_label(path, registry_by_path)
    if label.endswith("fleetcord") or label == "fleetcord":
        return "Fleet 自身"
    return label


def build_ls_groups(state, include_all=False, now=None):
    """Group visible cards by their workspace path; registry only names groups."""
    now = now or _now_local()
    registry_by_path, registry_rows, _meta = load_workspace_registry()
    aliases = _alias_table()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    groups = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        status = str(task.get("status") or "")
        archived = bool(task.get("archivedAt"))
        if not include_all and (status in LS_HIDDEN_BY_DEFAULT or archived):
            continue
        path = _ls_workspace(task, registry_rows, aliases)
        key = _workspace_key(path)
        group = groups.setdefault(key, {"path": path, "cards": []})
        row = build_ls_row(task, now)
        row["workspace"] = path
        group["cards"].append(row)
    registry_order = {_workspace_key(row.get("path")): index
                      for index, row in enumerate(registry_rows) if row.get("path")}
    registry_order.pop("", None)

    def sort_key(item):
        key = item[0]
        if key == "":
            return (2, 0, "")
        if key in registry_order:
            return (0, registry_order[key], "")
        return (1, key, "")

    ordered = []
    for key, group in sorted(groups.items(), key=sort_key):
        # Most recent activity first inside a workspace; unknown timestamps last.
        cards = sorted(group["cards"],
                       key=lambda row: row["ageMinutes"] if row["ageMinutes"] is not None else float("inf"))
        ordered.append({
            "key": key or "unassigned",
            "label": _ls_group_label(group["path"], registry_by_path) if key else "未标注工作区",
            "path": group["path"],
            "cards": cards,
        })
    return ordered


def print_ls(groups, flat=False):
    row_format = "  %-6s  %-12s  %-50s  %-10s  %-9s  %s"
    flat_format = "  %-14s  %-6s  %-12s  %-42s  %-10s  %-9s  %s"
    empty = "（没有进行中的卡；--all 看 passed/paused/归档）"
    total = 0
    if flat:
        print(flat_format % ("工作区", "卡 id", "状态", "一句话标题",
                             "owner", "waiting_on", "最后活动"))
        for group in groups:
            for row in group["cards"]:
                total += 1
                print(flat_format % (group["label"], row["taskId"], row["status"], row["title"],
                                     row["owner"], row["waitingOn"], row["lastActivity"]))
        if not groups:
            print(empty)
    else:
        for group in groups:
            print("%s（%d）" % (group["label"], len(group["cards"])))
            print(row_format % ("卡 id", "状态", "一句话标题", "owner", "waiting_on", "最后活动"))
            for row in group["cards"]:
                total += 1
                print(row_format % (row["taskId"], row["status"], row["title"],
                                    row["owner"], row["waitingOn"], row["lastActivity"]))
            print()
        if not groups:
            print(empty)
    print("共 %d 张 · %d 个工作区" % (total, len(groups)))


def command_ls(args):
    """Default `--by-workspace` grouped view; `--flat` one line per card; `--all`. """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("ls: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        print("ls: state error: %s" % error, file=sys.stderr)
        return 3
    include_all = bool(getattr(args, "all", False))
    groups = build_ls_groups(state, include_all=include_all)
    counts = {group["key"]: len(group["cards"]) for group in groups}
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": True,
            "generatedAt": _local_iso(),
            "byWorkspace": not bool(getattr(args, "flat", False)),
            "includeAll": include_all,
            "groups": groups,
            "counts": counts,
        }, ensure_ascii=True, indent=2))
        return 0
    print_ls(groups, flat=bool(getattr(args, "flat", False)))
    return 0


# -- 外部对象：worker 会话日志 / MR 事实 ------------------------------------

def tail_session_events(path, tail_bytes=262144, max_events=80):
    """只读会话日志尾部：不整文件解压，够拿「最后一个事件」就行。"""
    try:
        stat = os.stat(path)
        size = stat.st_size
        start = max(0, size - int(tail_bytes))
        with open(path, "rb") as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return None
    position = 0
    if start > 0:
        index = data.find(ZSTD_MAGIC)
        if index < 0:
            return None
        position = index
    frames, _consumed, _error = _decompress_frames(data[position:])
    if not frames:
        return None
    payload = b"".join(frame[2] for frame in frames)
    events = []
    for raw_line in payload.split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events[-max_events:]


def session_summary(path):
    """一次会话日志的「最后外部事实」：{lastType,lastTimeMs,turn,mtimeMs,events}。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (path, stat.st_size, int(stat.st_mtime * 1000))
    cached = _SESSION_TAIL_CACHE.get(key)
    if cached is not None:
        return cached
    summary = {"path": path, "mtimeMs": int(stat.st_mtime * 1000), "lastType": None,
               "lastTimeMs": None, "turn": "unknown", "events": 0}
    events = tail_session_events(path)
    if events:
        summary["events"] = len(events)
        last_turn = None
        for event in events:
            kind = event.get("type")
            if isinstance(kind, str) and kind != "":
                summary["lastType"] = kind
                if kind in ("turn/end", "turn/start"):
                    last_turn = kind
            stamp = event.get("time")
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                summary["lastTimeMs"] = int(stamp)
        if last_turn == "turn/end":
            summary["turn"] = "ended"
        elif last_turn == "turn/start":
            summary["turn"] = "running"
    _SESSION_TAIL_CACHE[key] = summary
    return summary


def session_summary_for(session_id, path_index):
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None, None
    path = (path_index or {}).get(session_key(session_id.strip()))
    if path is None:
        return None, None
    return path, session_summary(path)


def session_workspace_dir_name(path):
    """`.../sessions/<workspace dir>/<session dir>/session.v4.jsonl.zstd` -> 工作区目录名。"""
    try:
        return os.path.basename(os.path.dirname(os.path.dirname(path)))
    except (TypeError, ValueError):
        return ""


def fleet_watch_state_path():
    override = os.environ.get("FLEET_WATCH_STATE")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "state.json")


MR_URL_RE = re.compile(r"^(?P<base>.*?)/(?P<project>[^/]+(?:/[^/]+)*?)/-/merge_requests/(?P<iid>\d+)")
MR_TITLE_REF_RE = re.compile(r"#(\d{3,6})")
CARD_MR_REF_RE = re.compile(r"!(\d{2,6})")


def load_mr_facts():
    """读 fleet_watch 采集的 MR 外部事实（只读；缺失/损坏返回空）。"""
    path = fleet_watch_state_path()
    facts = []
    meta = {"path": path, "exists": os.path.exists(path), "mtimeMs": None,
            "count": 0, "lastAtMs": None, "error": None}
    try:
        meta["mtimeMs"] = int(os.stat(path).st_mtime * 1000)
    except OSError:
        return facts, meta
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        meta["error"] = str(error)
        return facts, meta
    mrs = data.get("mrs") if isinstance(data, dict) else None
    if not isinstance(mrs, dict):
        return facts, meta
    for name, entry in mrs.items():
        if not isinstance(entry, dict):
            continue
        review = entry.get("latest_review") if isinstance(entry.get("latest_review"), dict) else {}
        url = str(review.get("url") or entry.get("url") or "")
        project, iid = "", None
        match = MR_URL_RE.match(url)
        if match is not None:
            project = match.group("project")
            iid = int(match.group("iid"))
        title = str(entry.get("title") or "")
        review_at = review.get("created_at")
        fact = {
            "name": name,
            "iid": iid,
            "project": project,
            "title": title,
            "verdict": str(review.get("verdict") or ""),
            "blocking": int(review.get("blocking") or 0) if str(review.get("blocking") or "0").lstrip("-").isdigit() else 0,
            "suggestions": int(review.get("suggestions") or 0) if str(review.get("suggestions") or "0").isdigit() else 0,
            "pipeline": str(entry.get("pipeline") or ""),
            "reviewAt": review_at if isinstance(review_at, str) else None,
            "reviewAtMs": _ms_of(review_at),
            "refs": set(MR_TITLE_REF_RE.findall(title)),
        }
        facts.append(fact)
        if fact["reviewAtMs"] and (meta["lastAtMs"] is None or fact["reviewAtMs"] > meta["lastAtMs"]):
            meta["lastAtMs"] = fact["reviewAtMs"]
    facts.sort(key=lambda item: item["reviewAtMs"] or 0, reverse=True)
    meta["count"] = len(facts)
    return facts, meta


def match_mr_fact(task, facts):
    """卡 -> 外部 MR 事实：备注里出现 `!<iid>`，或标题/备注里的 `#<issue>` 命中 MR 标题。"""
    if not facts:
        return None
    text = "%s\n%s" % (task.get("title") or "", task.get("note") or "")
    mentioned = {int(value) for value in CARD_MR_REF_RE.findall(text)}
    issues = set(MR_TITLE_REF_RE.findall(text))
    best = None
    for fact in facts:
        hit = (fact["iid"] is not None and fact["iid"] in mentioned) or bool(fact["refs"] & issues)
        if not hit:
            continue
        if best is None or (fact["reviewAtMs"] or 0) > (best["reviewAtMs"] or 0):
            best = fact
    return best


def mr_fact_text(fact, with_pipeline=False):
    """`!12 打回 阻塞1`（pipeline 默认不显示，避免占版面；--json 里有）。"""
    if not fact:
        return ""
    iid = fact.get("iid")
    head = "!%s" % iid if iid is not None else (fact.get("name") or "MR")
    bits = [head]
    verdict = fact.get("verdict") or ""
    if verdict:
        bits.append(verdict)
        if fact.get("blocking"):
            bits.append("阻塞%d" % fact["blocking"])
    else:
        bits.append("无评审")
    if with_pipeline and fact.get("pipeline"):
        bits.append("pipe=%s" % fact["pipeline"])
    return " ".join(bits)


def alias_by_session(targets):
    mapping = {}
    for alias in sorted(targets or {}):
        mapping.setdefault(session_key(targets[alias]), alias)
    return mapping


# -- 视图：卡片 -> 工作区 -> 「正在做什么 / 是否需要你 / 下一步」--------------

ACTION_ASK_USER = "ask_user"
ACTION_DISPATCH = "dispatch"
ACTION_WAIT_ENV = "wait_env"
ACTION_INFLIGHT = "inflight"
ACTION_ZOMBIE = "zombie"
ACTION_DONE = "done"
ACTION_ORDER = (ACTION_ASK_USER, ACTION_DISPATCH, ACTION_WAIT_ENV, ACTION_INFLIGHT)


def collect_workspace_view(state, now=None, session_index=None):
    """把卡片按工作区分组，并给每张卡一个「现在算什么」的简单分类（无状态机）。"""
    now = now or _now_local()
    targets = load_targets()
    session_alias = alias_by_session(targets)
    paths = session_file_index() if session_index is None else session_index
    facts, mr_meta = load_mr_facts()
    registry_by_path, registry_rows, registry_meta = load_workspace_registry()
    tasks = [task for task in (state.get("tasks") or []) if isinstance(task, dict)]

    cards = []
    for task in tasks:
        task_id = _task_id(task)
        status = str(task.get("status") or "")
        worker = task.get("workerSessionId") if isinstance(task.get("workerSessionId"), str) else ""
        archived = isinstance(task.get("archivedAt"), str) and task.get("archivedAt") != ""
        terminal = status in REPORT_TERMINAL_STATUSES
        path, session = session_summary_for(worker, paths) if worker else (None, None)
        workspace_path = card_workspace(task)
        if workspace_path == "" and path:
            workspace_path = decode_workspace_dir(session_workspace_dir_name(path))
        fact = match_mr_fact(task, facts)
        last_ms = None
        last_text = ""
        if session:
            stamp = session.get("lastTimeMs") or session.get("mtimeMs")
            last_ms = stamp
            last_text = "%s@%s" % (EVENT_LABELS.get(session.get("lastType") or "",
                                                    session.get("lastType") or "日志"),
                                   _fmt_clock(stamp))
        if fact and (fact.get("reviewAtMs") or 0) > (last_ms or 0):
            last_ms = fact["reviewAtMs"]
            last_text = mr_fact_text(fact)
        updated_ms = _ms_of(task.get("updatedAt") or task.get("reportedAt"))
        waiting_on = card_waiting_on(task)
        blocking = (fact or {}).get("blocking") or 0
        verdict = (fact or {}).get("verdict") or ""
        turn = (session or {}).get("turn")
        # 分类：只回答「现在这事卡在谁那儿」，不做队列/不做依赖图。
        # archived 先分流（归档=已收走）；paused 在 terminal 之前分流（挂起等外部条件）。
        if archived:
            action = ACTION_DONE if terminal else ACTION_ZOMBIE
        elif status == "paused":
            action = ACTION_WAIT_ENV
        elif terminal:
            action = ACTION_DONE
        elif waiting_on == "user" or status == "needs_decision":
            action = ACTION_ASK_USER
        elif status in ("queued", "dispatched", "rework"):
            action = ACTION_DISPATCH
        elif not worker or session is None:
            action = ACTION_DISPATCH
        elif status == "verifying" and verdict == "打回" and blocking > 0 and turn == "ended":
            action = ACTION_DISPATCH
        elif waiting_on in ("dev", "prod"):
            action = ACTION_WAIT_ENV
        else:
            action = ACTION_INFLIGHT
        # 「等多久」：打回按评审落地时间算，其余按卡片最后一次改动算。
        if action == ACTION_DISPATCH and verdict == "打回" and fact and fact.get("reviewAtMs"):
            wait_anchor = fact["reviewAtMs"]
        else:
            wait_anchor = updated_ms
        cards.append({
            "taskId": task_id,
            "title": " ".join(str(task.get("title") or task_id).split()),
            "status": status,
            "round": task.get("round") or 0,
            "workspacePath": workspace_path,
            "owner": session_alias.get(session_key(worker)) if worker else "",
            "workerSessionId": worker,
            "workerTurn": turn,
            "archived": archived,
            "terminal": terminal,
            "waitingOn": waiting_on,
            "action": action,
            "mrFact": fact,
            "lastFact": last_text or ("卡片更新 %s" % _fmt_clock(updated_ms)),
            "lastFactAtMs": last_ms or updated_ms,
            "silenceMinutes": _minutes_since_ms(last_ms or updated_ms, now),
            "waitAnchorMs": wait_anchor,
            "waitingMinutes": _minutes_since_ms(wait_anchor or updated_ms, now),
            "updatedAt": task.get("updatedAt"),
            "updatedMs": updated_ms,
            "acceptance": task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {},
            "note": str(task.get("note") or ""),
            "task": task,
        })

    groups = {}
    for card in cards:
        if card["action"] == ACTION_DONE:
            continue
        key = _workspace_key(card["workspacePath"]) or "未标注工作区"
        group = groups.setdefault(key, {"path": card["workspacePath"], "cards": []})
        group["cards"].append(card)
    workspaces = []
    for key, group in groups.items():
        name = workspace_label(group["path"], registry_by_path)
        active = [card for card in group["cards"]
                  if card["action"] in (ACTION_ASK_USER, ACTION_DISPATCH,
                                        ACTION_WAIT_ENV, ACTION_INFLIGHT)]
        zombies = [card for card in group["cards"] if card["action"] == ACTION_ZOMBIE]
        if not active:
            continue
        workspaces.append(build_workspace_row(name, group["path"], active, zombies, now))
    workspaces.sort(key=lambda row: (row["needsYou"] is not True, -row["updatedMs"]))
    todos = collect_todos(cards, registry_by_path)
    counts = {
        "cards": len(cards),
        "workspaces": len(workspaces),
        "askUser": sum(1 for card in cards if card["action"] == ACTION_ASK_USER),
        "dispatch": sum(1 for card in cards if card["action"] == ACTION_DISPATCH),
        "waitEnv": sum(1 for card in cards if card["action"] == ACTION_WAIT_ENV),
        "inflight": sum(1 for card in cards if card["action"] == ACTION_INFLIGHT),
        "zombies": sum(1 for card in cards if card["action"] == ACTION_ZOMBIE),
    }
    return {
        "generatedAt": _local_iso(now),
        "generatedAtMs": int(now.timestamp() * 1000),
        "workspaces": workspaces,
        "todos": todos,
        "cards": cards,
        "counts": counts,
        "mrFacts": facts,
        "mrMeta": mr_meta,
        "registry": {"rows": registry_rows, "meta": registry_meta,
                     "byPath": {k: v.get("name") for k, v in registry_by_path.items()}},
        "sessionPaths": paths,
        "now": now,
    }


def build_workspace_row(name, path, active, zombies, now):
    """一个工作区一句话 + 是否要你 + 下一步。"""
    by_action = {action: [card for card in active if card["action"] == action]
                 for action in ACTION_ORDER}
    # 「正在做什么」优先说最该被看到的那张：等你回话 > 等你派 > 等环境 > 在跑。
    ordered = [card for action in ACTION_ORDER for card in by_action[action]]
    top = ordered[0] if ordered else max(active, key=lambda card: card.get("updatedMs") or 0)
    # 不在这里贴 MR 结论：卡片可能属于别的工作区（备注里可能提到别的 !iid），
    # 贴上去会误导；打回/流水线事实只用于分类与「为什么能派」。
    doing = _short(top["title"], 30)
    if len(active) > 1:
        doing += "（+%d 张）" % (len(active) - 1)
    needs_you = bool(by_action[ACTION_ASK_USER] or by_action[ACTION_DISPATCH])
    if by_action[ACTION_ASK_USER]:
        asked = by_action[ACTION_ASK_USER]
        reason = "等你回话：%s" % "；".join(_short(card["title"], 18) for card in asked[:2])
        next_step = "你回一句 → %s" % (
            "派 " + by_action[ACTION_DISPATCH][0]["taskId"] if by_action[ACTION_DISPATCH] else "我继续派")
    elif by_action[ACTION_DISPATCH]:
        card = by_action[ACTION_DISPATCH][0]
        reason = "等你派：%s（%s）" % (card["taskId"], _dispatch_reason(card))
        next_step = "派 %s → %s" % (card["taskId"], _assignee_hint(card))
    elif by_action[ACTION_WAIT_ENV]:
        card = by_action[ACTION_WAIT_ENV][0]
        if card["waitingOn"]:
            env = WAITING_ON_VALUES.get(card["waitingOn"], card["waitingOn"])
            reason = "不用你——等 %s（%s 已挂 %s）" % (env, card["taskId"],
                                                    _fmt_age(card.get("silenceMinutes")))
            next_step = "%s条件满足后 → 点部署/解冻 %s" % (env, card["taskId"])
        else:
            reason = "不用你——等外部条件（%s 已挂 %s）" % (card["taskId"],
                                                    _fmt_age(card.get("silenceMinutes")))
            next_step = "外部条件满足后 → 解冻 %s" % card["taskId"]
    else:
        card = by_action[ACTION_INFLIGHT][0]
        reason = "不用你——worker 在跑（%s）" % _short(card.get("owner") or "外部会话", 12)
        next_step = "等 %s 回合结束 → 验收" % card["taskId"]
    return {
        "name": name,
        "path": path,
        "cards": [card["taskId"] for card in active],
        "zombies": [card["taskId"] for card in zombies],
        "doing": doing,
        "needsYou": needs_you,
        "needsYouWhy": reason,
        "next": next_step,
        "updatedMs": top.get("updatedMs") or 0,
    }


def _dispatch_reason(card):
    fact = card.get("mrFact") or {}
    waited = _fmt_age(card.get("waitingMinutes"))
    if not card.get("workerSessionId"):
        return "worker 丢了 %s" % waited
    if fact.get("verdict") == "打回" and fact.get("blocking"):
        return "打回 %s 未派" % waited
    return "等派 %s" % waited


def _assignee_hint(card):
    owner = card.get("owner") or ""
    if owner and card.get("workerTurn") != "running":
        return "复用 %s（原 worker）" % owner
    return "新会话（spawn）"


def collect_todos(cards, registry_by_path):
    """跨工作区待办：先「等你回话」，再「等你派」，最多 5 条（不做排序算法）。"""
    groups = {ACTION_ASK_USER: [], ACTION_DISPATCH: []}
    for card in cards:
        if card["action"] in groups:
            groups[card["action"]].append(card)
    groups[ACTION_ASK_USER].sort(key=lambda card: -(card.get("silenceMinutes") or 0))
    groups[ACTION_DISPATCH].sort(key=lambda card: -(card.get("waitingMinutes") or 0))
    todos = []
    for card in groups[ACTION_ASK_USER][:3]:
        todos.append({
            "taskId": card["taskId"],
            "workspace": workspace_label(card["workspacePath"], registry_by_path),
            "kind": "ask_user",
            "text": "等你定：%s（已挂 %s）" % (_short(card["title"], 22),
                                             _fmt_age(card.get("silenceMinutes"))),
            "next": "你回一句 → 派 %s" % card["taskId"],
        })
    for card in groups[ACTION_DISPATCH]:
        if len(todos) >= OVERVIEW_TODO_LIMIT:
            break
        todos.append({
            "taskId": card["taskId"],
            "workspace": workspace_label(card["workspacePath"], registry_by_path),
            "kind": "dispatch",
            "text": "%s：%s（%s）" % (card["taskId"], _short(card["title"], 20),
                                     _dispatch_reason(card)),
            "next": "派给 %s" % _assignee_hint(card),
        })
    return todos[:OVERVIEW_TODO_LIMIT]


def _heartbeat_age_minutes(heartbeat, now):
    """heartbeat.json 的 lastBeatAtEpoch 是「秒」，其余字段可能是毫秒或 ISO。"""
    value = heartbeat.get("lastBeatAtEpoch")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp_ms = int(value * 1000) if value < 1e11 else int(value)
        return _minutes_since_ms(stamp_ms, now)
    return _minutes_since_ms(_ms_of(heartbeat.get("lastBeatAt")), now)


def freshness_warning(view):
    """只挑一条值得提醒的：MR 采集停了 / watcher 心跳断了。没有就返回 None。"""
    now = view["now"]
    meta = view.get("mrMeta") or {}
    age = _minutes_since_ms(meta.get("mtimeMs"), now)
    if meta.get("exists") and age is not None and age > 15:
        return "MR 采集已停 %s（state\\fleet_watch\\state.json 没更新）" % _fmt_age(age)
    try:
        with open(heartbeat_path(), "r", encoding="utf-8") as handle:
            heartbeat = json.load(handle) or {}
    except (OSError, ValueError):
        return None
    beat = _heartbeat_age_minutes(heartbeat, now)
    if beat is not None and beat > 10:
        return "watcher 心跳断了 %s（parse-reports 可能已停）" % _fmt_age(beat)
    return None


# -- 渲染：overview / brief / next -----------------------------------------

def _overview_lines(view, doing_limit=34, why_limit=32, next_limit=30, todo_limit=OVERVIEW_TODO_LIMIT):
    counts = view["counts"]
    head = "工作区总览 · %s · %d 个工作区｜在跑 %d｜等你 %d（问 %d/派 %d）｜等环境 %d｜僵尸 %d" % (
        view["generatedAt"][:16].replace("T", " "), counts["workspaces"], counts["inflight"],
        counts["askUser"] + counts["dispatch"], counts["askUser"], counts["dispatch"],
        counts["waitEnv"], counts["zombies"])
    lines = [head, "| 工作区 | 正在做什么 | 是否需要你 | 下一步 |", "|---|---|---|---|"]
    for row in view["workspaces"]:
        lines.append("| %s | %s | %s——%s | %s |" % (
            _short(row["name"], 14), _short(row["doing"], doing_limit),
            "是" if row["needsYou"] else "否", _short(row["needsYouWhy"], why_limit),
            _short(row["next"], next_limit)))
    warn = freshness_warning(view)
    if warn:
        lines.append("! %s" % warn)
    todos = view["todos"][:max(0, int(todo_limit))]
    lines.append("跨工作区待办（%d）" % len(todos))
    if not todos:
        lines.append("  无——各工作区都在自己跑，等回合结束再验收")
    for index, todo in enumerate(todos, start=1):
        lines.append("  %d. %s [%s] %s" % (index, todo["taskId"], _short(todo["workspace"], 10),
                                           _short(todo["text"], 46)))
    return lines


def render_overview(view):
    """≤800 字：工作区一行一句 + 跨工作区待办。"""
    tries = [
        {},
        {"doing_limit": 26, "why_limit": 26, "next_limit": 24, "todo_limit": 4},
        {"doing_limit": 20, "why_limit": 22, "next_limit": 20, "todo_limit": 3},
        {"doing_limit": 16, "why_limit": 18, "next_limit": 16, "todo_limit": 2},
    ]
    text = ""
    for options in tries:
        lines = _overview_lines(view, **options)
        text = "\n".join(lines)
        if len(text) <= OVERVIEW_TEXT_BUDGET:
            return text
    suffix = "\n…（超预算，--json 看全量）"
    return text[:max(0, OVERVIEW_TEXT_BUDGET - len(suffix))].rstrip() + suffix


def overview_payload(view):
    return {
        "ok": True,
        "generatedAt": view["generatedAt"],
        "counts": view["counts"],
        "workspaces": [{
            "name": row["name"],
            "path": row["path"],
            "cards": row["cards"],
            "doing": row["doing"],
            "needsYou": row["needsYou"],
            "needsYouWhy": row["needsYouWhy"],
            "next": row["next"],
        } for row in view["workspaces"]],
        "todos": view["todos"],
        "freshnessWarning": freshness_warning(view),
        "mrFacts": [{"iid": fact.get("iid"), "project": fact.get("project"),
                     "verdict": fact.get("verdict"), "blocking": fact.get("blocking"),
                     "suggestions": fact.get("suggestions"), "pipeline": fact.get("pipeline"),
                     "reviewAt": fact.get("reviewAt")} for fact in view.get("mrFacts") or []],
        "cards": [{
            "taskId": card["taskId"], "title": card["title"], "status": card["status"],
            "workspace": card["workspacePath"], "waitingOn": card["waitingOn"],
            "action": card["action"], "owner": card["owner"],
            "lastFact": card["lastFact"],
            "silenceMinutes": round(card["silenceMinutes"], 1) if card.get("silenceMinutes") is not None else None,
        } for card in view["cards"]],
        "overviewFile": overview_path(),
        "stateFile": state_path(),
    }


def render_brief(view):
    """≤1200 字接班简报：新会话 30 秒接上。"""
    counts = view["counts"]
    lines = ["【接班简报 · %s】你接手总监工。下面是文件快照，别靠上下文回忆。" %
             view["generatedAt"][:16].replace("T", " ")]
    goals = []
    for row in view["workspaces"]:
        if len(goals) >= 3:
            break
        goals.append("%s：%s" % (row["name"], _short(row["doing"], 20)))
    lines.append("① 当前在忙：" + ("；".join(goals) or "无活跃工作区"))
    lines.append("② 各工作区（%d）：" % counts["workspaces"])
    for row in view["workspaces"]:
        lines.append("  %s｜%s｜%s" % (
            row["name"], _short(row["doing"], 22),
            _short(("%s——%s" if row["needsYou"] else "否——%s") % (
                "要你" if row["needsYou"] else "", row["needsYouWhy"])
                if row["needsYou"] else row["needsYouWhy"], 30)))
        lines.append("    下一步：%s" % _short(row["next"], 34))
    asks = [card for card in view["cards"] if card["action"] == ACTION_ASK_USER]
    if asks:
        lines.append("③ 待决策（%d）：" % len(asks))
        for card in asks[:4]:
            lines.append("  %s %s —— %s" % (card["taskId"], _short(card["title"], 20),
                                            _short(card["note"], 60) or "（见卡片 note）"))
    else:
        lines.append("③ 待决策：无")
    lines.append("④ 硬规矩：")
    for index, rule in enumerate(BRIEF_HARD_RULES, start=1):
        lines.append("  %d) %s" % (index, rule))
    nxt = [row for row in view["todos"]][:NEXT_LIMIT]
    lines.append("⑤ 现在做：%s" % ("；".join("%s %s" % (row["kind"] == "ask_user" and "问" or "派",
                                                       row["taskId"]) for row in nxt) or "无"))
    lines.append("⑥ 之后每轮：overview 看局面 → next 取 3 件事 → 做完 report 写卡。")
    text = "\n".join(lines)
    if len(text) > BRIEF_TEXT_BUDGET:
        # 降级：各工作区只留名字+是否要你，note 截短。
        lines = ["【接班简报 · %s】你接手总监工。下面是文件快照，别靠上下文回忆。" %
                 view["generatedAt"][:16].replace("T", " ")]
        lines.append("① 当前在忙：" + ("；".join(goals) or "无活跃工作区"))
        lines.append("② 各工作区（%d）：" % counts["workspaces"])
        for row in view["workspaces"]:
            lines.append("  %s｜%s｜%s" % (row["name"], _short(row["doing"], 16),
                                          ("要你" if row["needsYou"] else "不用你")))
        asks = [card for card in view["cards"] if card["action"] == ACTION_ASK_USER]
        lines.append("③ 待决策（%d）：%s" % (len(asks), "、".join(
            "%s %s" % (card["taskId"], _short(card["title"], 14)) for card in asks[:4]) or "无"))
        lines.append("④ 硬规矩：")
        for index, rule in enumerate(BRIEF_HARD_RULES, start=1):
            lines.append("  %d) %s" % (index, rule))
        lines.append("⑤ 现在做：%s" % ("；".join(
            "%s %s" % ("问" if row["kind"] == "ask_user" else "派", row["taskId"])
            for row in view["todos"][:NEXT_LIMIT]) or "无"))
        lines.append("⑥ 之后每轮：overview → next 3 件 → 做完 report 写卡。")
        text = "\n".join(lines)
    if len(text) > BRIEF_TEXT_BUDGET:
        suffix = "\n…（超预算，见 overview --json）"
        text = text[:max(0, BRIEF_TEXT_BUDGET - len(suffix))].rstrip() + suffix
    return text


def collect_next(view, limit=NEXT_LIMIT):
    """极简：把待办里最该动手的 3 条翻成「问用户 / 派」两个动作。"""
    rows = []
    for todo in view["todos"][:max(0, int(limit))]:
        card = next((item for item in view["cards"] if item["taskId"] == todo["taskId"]), None)
        if card is None:
            continue
        if todo["kind"] == "ask_user":
            rows.append({
                "taskId": card["taskId"], "action": "ask_user", "workspace": todo["workspace"],
                "line": "问用户：%s —— %s" % (_short(card["title"], 24),
                                            _short(card["note"], 46) or "见卡片 note"),
                "why": "已挂 %s" % _fmt_age(card.get("silenceMinutes")),
                "assignee": None,
            })
        else:
            rows.append({
                "taskId": card["taskId"], "action": "dispatch", "workspace": todo["workspace"],
                "line": "派：%s %s → %s" % (card["taskId"], _short(card["title"], 20),
                                           _assignee_hint(card)),
                "why": _dispatch_reason(card),
                "assignee": card.get("owner") or "",
            })
    return rows


def _command_situation_alias(args):
    """旧命令名兼容：situation 已收敛为 overview（不写 situation.md）。"""
    print("situation 已收敛为 overview，本次按 overview 输出；"
          "请改用 `fleetd overview`。", file=sys.stderr)
    if getattr(args, "write", False):
        print("注：--write 现在落 state\\overview.md。", file=sys.stderr)
    return command_overview(args)


def command_overview(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("overview: %s" % error, file=sys.stderr)
        return 3
    view = collect_workspace_view(state)
    text = render_overview(view)
    payload = overview_payload(view)
    payload["text"] = text
    if getattr(args, "write", False):
        path = overview_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp-%d" % os.getpid()
            header = ("# 工作区总览 · %s\n\n> `fleetd overview --write` 生成于 %s；机读 `fleetd overview --json`；"
                      "接班 `fleetd brief`。\n\n" % (
                          view["generatedAt"][:19].replace("T", " "), view["generatedAt"]))
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(header + text + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except OSError as error:
            print("overview: cannot write %s: %s" % (path, error), file=sys.stderr)
            return 3
        payload["writtenTo"] = path
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    print(text)
    if payload.get("writtenTo"):
        print("\n（已写入 %s，%d 字）" % (payload["writtenTo"], len(text)))
    return 0


def command_next(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("next: %s" % error, file=sys.stderr)
        return 3
    limit = NEXT_LIMIT if getattr(args, "limit", None) is None else int(args.limit)
    if limit < 0:
        print("next: --limit must be >= 0", file=sys.stderr)
        return 1
    view = collect_workspace_view(state)
    rows = collect_next(view, limit)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "generatedAt": view["generatedAt"], "limit": limit,
                          "queue": rows, "counts": view["counts"]},
                         ensure_ascii=True, indent=2))
        return 0
    print("现在该做的 %d 件事（就问用户 / 就派，不做排序）" % len(rows))
    for index, row in enumerate(rows, start=1):
        print("%d. [%s] %s（%s）" % (index, row["workspace"], row["line"], row["why"]))
    if not rows:
        print("  （没有：各工作区都在跑或都在等环境，先等回合结束）")
    return 0


def command_brief(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("brief: %s" % error, file=sys.stderr)
        return 3
    view = collect_workspace_view(state)
    text = render_brief(view)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "generatedAt": view["generatedAt"],
                          "charCount": len(text), "budget": BRIEF_TEXT_BUDGET,
                          "counts": view["counts"], "text": text},
                         ensure_ascii=True, indent=2))
        return 0
    print(text)
    return 0


INBOX_STATE_FILE = os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "inbox_state.json")
DEPLOY_JOB_RE = re.compile(r"deploy|release|publish", re.I)


def _workspaces_config():
    # One resolver for every consumer: FLEET_WORKSPACES_FILE must also apply to
    # the watch loop, not only to the overview/ls display path.
    try:
        with open(workspace_registry_path(), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    data.setdefault("workspaces", [])
    data.setdefault("stale_minutes", 20)
    return data


def _adapter():
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from fleet_adapters import gitlab
    return gitlab


def _thread_tail(session):
    """绑定会话的最后一段 assistant 汇报（turn/end 之后的最新摘要）。

    Never raises: an unbound alias, a missing log or an unreadable zstd frame
    all degrade to "no summary" so `threads` can keep printing the other rows.
    """
    if not isinstance(session, str) or session.strip() == "":
        return {"text": "", "at": None, "session": None}
    try:
        sid = resolve_target(session, load_targets())
    except (SystemExit, Exception):  # noqa: BLE001 - 别名解析失败就按原样当 session id
        sid = session.strip()
    if not isinstance(sid, str) or sid.strip() == "":
        return {"text": "", "at": None, "session": None}
    try:
        path = find_session_file(sid)
    except Exception:  # noqa: BLE001 - 目录不可读时按「日志不可达」处理
        path = None
    if not path:
        return {"text": "", "at": None, "session": sid}
    try:
        events = tail_events(path)
    except Exception:  # noqa: BLE001 - 日志读不了就当没有摘要
        events = []
    for event in reversed(events) if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get("type") != "assistant/message":
            continue
        try:
            text = text_of((((event.get("data") or {}).get("message") or {}).get("content")), 400)
            stamp = event.get("at") or event.get("timestamp") or event.get("time") or ""
            return {"text": (text or "").strip(), "at": str(stamp), "session": sid}
        except Exception:  # noqa: BLE001 - 坏事件跳过，继续找上一条
            continue
    return {"text": "", "at": None, "session": sid}


def _one_line(text, limit=120):
    line = re.sub(r"\s+", " ", str(text or "")).strip()
    line = line.lstrip("#>-* ").strip()
    return line[:limit]


def _ws_facts(ws):
    gitlab = _adapter()
    out = []
    for mr in ws.get("mrs") or []:
        if not isinstance(mr, dict) or not mr.get("project") or not mr.get("iid"):
            continue
        spec = "mr=%s!%s" % (mr["project"], mr["iid"])
        try:
            facts = gitlab.facts(spec, repo=ws.get("path"), with_trace=False)
        except Exception as exc:  # noqa: BLE001
            out.append({"object": spec, "error": str(exc)})
            continue
        if not isinstance(facts, dict):
            out.append({"object": spec, "error": "adapter returned %s" % type(facts).__name__})
            continue
        out.append(facts)
    return out


def _deploy_facts(ws):
    """该工作区 deploy_branch 上最近一条 pipeline 里的部署 job（成功 = 待验收）。"""
    from urllib.parse import quote as _quote
    branch = ws.get("deploy_branch")
    if not branch:
        return None
    gitlab = _adapter()
    project = str((ws.get("mrs") or [{}])[0].get("project") or "")
    if not project:
        return None
    try:
        token, base, _src = gitlab.resolve_token()
        enc = _quote(project, safe="")
        pipes, _ = gitlab.api_get(token, base, f"/projects/{enc}/pipelines?ref={_quote(branch, safe='/')}&per_page=5")
        if not isinstance(pipes, list) or not pipes:
            return None
        for pipe in pipes:
            jobs, _ = gitlab.api_get(token, base, f"/projects/{enc}/pipelines/{pipe['id']}/jobs?per_page=100")
            deploys = [j for j in jobs or [] if DEPLOY_JOB_RE.search(str(j.get("name") or ""))]
            ok = [j for j in deploys if j.get("status") == "success"]
            if not ok:
                continue
            return {"object": "deploy:%s#%s" % (project, branch), "project": project, "branch": branch,
                    "pipeline": pipe.get("id"), "status": pipe.get("status"),
                    "jobs": [{"name": j.get("name"), "status": j.get("status")} for j in deploys],
                    "at": pipe.get("updated_at") or pipe.get("created_at"),
                    "url": "%s/%s/-/pipelines/%s" % (base.rstrip("/"), project, pipe.get("id"))}
        return None
    except Exception as exc:  # noqa: BLE001
        return {"object": "deploy:%s#%s" % (project, branch), "error": str(exc)}


def _inbox_state():
    try:
        with open(INBOX_STATE_FILE, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {"seen": []}
    except (OSError, ValueError):
        return {"seen": []}


def _save_inbox_state(state):
    try:
        os.makedirs(os.path.dirname(INBOX_STATE_FILE), exist_ok=True)
        tmp = INBOX_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"seen": state.get("seen", [])[-200:]}, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, INBOX_STATE_FILE)
    except OSError:
        pass


def _workspace_cards(ws, tasks, aliases):
    """Cards that belong to one workspace (path/name, worker session, owner alias)."""
    path_key = _workspace_key(ws.get("path") or "")
    name = str(ws.get("name") or "").strip()
    alias = str(ws.get("worker") or "").strip().lower()
    session_id = aliases.get(alias)
    out = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        workspace = card_workspace(task)
        hit = bool(workspace and ((path_key and _workspace_key(workspace) == path_key)
                                  or (name and workspace == name)))
        if (not hit and session_id
                and isinstance(task.get("workerSessionId"), str)
                and session_key(task["workerSessionId"]) == session_key(session_id)):
            hit = True
        if not hit and alias and str(task.get("owner") or "").strip().lower() == alias:
            hit = True
        if hit:
            out.append(task)
    return out


def _cards_all_terminal(cards):
    """True when every associated card is passed or archived (silence is moot)."""
    if not cards:
        return False
    for task in cards:
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") != "passed":
            return False
    return True


def _collect_inbox(cfg):
    """只汇总「需要用户/总监工动手」的事项（不做状态机、不改卡）。"""
    items = []
    stale = float(cfg.get("stale_minutes") or 20)
    status_map = _worker_status_map()
    aliases = _alias_table()
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError):
        state = {}
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = str(ws.get("name") or ws.get("path") or "workspace")
        facts_list = _ws_facts(ws)
        for facts in facts_list:
            if facts.get("error"):
                continue
            verdict = facts.get("verdict") or {}
            value = str(verdict.get("value") or "")
            sha = str(facts.get("remote_head") or "")[:8]
            reviewed = str(verdict.get("head_sha") or "")
            review_stale = (bool(reviewed) and bool(sha)
                            and not str(facts.get("remote_head") or "").startswith(reviewed[:8]))
            if value in ("打回", "需验证") and not review_stale:
                items.append({
                    "kind": "review", "workspace": name,
                    "text": "评审 %s（阻塞%s 建议%s，note %s）" % (value, verdict.get("blocking"),
                                                              verdict.get("suggestions"), verdict.get("note_id")),
                    "action": "按评审修完再重评 / 回复评审",
                    "link": facts.get("web_url") or "", "head": sha, "at": verdict.get("at") or "",
                    "key": "review:%s:%s" % (facts.get("object"), verdict.get("note_id")),
                })
            pipe = facts.get("pipeline") or {}
            failed = pipe.get("failed") or []
            if pipe.get("status") in ("failed", "canceled") and failed:
                names = "、".join(str(j.get("name")) for j in failed)
                items.append({
                    "kind": "pipeline", "workspace": name,
                    "text": "流水线 %s（失败 job：%s）" % (pipe.get("status"), names),
                    "action": "看失败 job 的 trace 并返工",
                    "link": facts.get("web_url") or "", "head": sha, "at": facts.get("at") or "",
                    "key": "pipeline:%s:%s:%s" % (facts.get("object"), pipe.get("id"), pipe.get("status")),
                })
            # 本地 review 覆盖：仅当工作区显式开启 review_gate 时才检查（默认关闭；
            # 用户取消本地 review 要求后，这条检查只会产生噪音）。
            review_head = str(facts.get("remote_head") or facts.get("local_head") or "").strip()
            repo_path = ws.get("path")
            if review_head and repo_path and ws.get("review_gate", True) is not False and local_review_dir():
                covered, _artifact = local_review_coverage(repo_path, review_head)
                if not covered:
                    items.append({
                        "kind": "review-missing", "workspace": name,
                        "text": "该提交未经本地 review（head %s，无 approve 产物）" % review_head[:8],
                        "action": "先跑 fleetd review --repo %s（首轮 --base auto，之后 --since <上一轮 head>）"
                                  % repo_path,
                        "link": facts.get("web_url") or "", "head": review_head[:8],
                        "at": facts.get("at") or "",
                        "key": "review-missing:%s:%s" % (facts.get("object"), review_head[:8]),
                    })
        deploy = _deploy_facts(ws)
        if deploy and not deploy.get("error"):
            done = [j for j in deploy.get("jobs") or [] if j.get("status") == "success"]
            if done:
                items.append({
                    "kind": "deploy", "workspace": name,
                    "text": "部署完成（%s：%s）" % (deploy.get("branch"),
                                                "、".join("%s=%s" % (j["name"], j["status"]) for j in done)),
                    "action": "人工验收部署结果", "link": deploy.get("url") or "",
                    "head": "", "at": deploy.get("at") or "",
                    "key": "deploy:%s:%s" % (deploy.get("object"), deploy.get("pipeline")),
                })
        worker = str(ws.get("worker") or "").strip()
        if worker:
            # Guard: a workspace worker that is no longer in tools/targets.json
            # (or whose cards are all passed/archived) must not be reported as
            # silent. `threads` surfaces the unbound binding instead.
            bound, _issue = _worker_binding(worker, aliases)
            if not bound:
                continue
            if _cards_all_terminal(_workspace_cards(ws, tasks, aliases)):
                continue
            snap = status_map.get(worker)
            if snap:
                age = _minutes_since(snap[0])
                if age is not None and age >= stale:
                    items.append({
                        "kind": "silent", "workspace": name,
                        "text": "worker %s 已 %d 分钟无事件（last=%s %s）" % (worker, int(age), snap[1], snap[0]),
                        "action": "问一下进度，或接管", "link": "", "head": "", "at": snap[0],
                        "key": "silent:%s:%s" % (worker, snap[0]),
                    })
    items.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    deduped, seen = [], set()
    for item in items:
        if item["key"] in seen:
            continue
        seen.add(item["key"])
        deduped.append(item)
    return deduped[:20]


def _alias_table():
    """targets.json 别名表（小写 -> session id）；读不到就空表，绝不抛。"""
    try:
        data = load_targets()
    except Exception:  # noqa: BLE001 - 别名表坏了也不能让 threads/inbox 退出
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key).lower(): value for key, value in data.items() if isinstance(key, str)}


def _worker_binding(worker, aliases):
    """(bound, issue)：工作区 worker 能否在 fleetd 别名表里解析。"""
    key = str(worker or "").strip()
    if key == "":
        return False, "未配置"
    if key.lower() not in aliases:
        return False, "不在 tools/targets.json"
    return True, None


def command_threads(args):
    """fleetd threads：一个工作区一条线程（最后一段汇报 + 外部事实提示）。

    Contract: never exit non-zero for a missing summary, an unreachable log or a
    workspace whose worker alias is gone. Those degrade to a printed line, so a
    single broken workspace cannot take the whole board down.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    cfg = _workspaces_config()
    aliases = _alias_table()
    beats = read_beats()
    rows = []
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = str(ws.get("name") or ws.get("path") or "workspace")
        worker = str(ws.get("worker") or "").strip()
        bound, issue = _worker_binding(worker, aliases)
        try:
            facts_list = _ws_facts(ws)
        except Exception as exc:  # noqa: BLE001 - adapter/import 失败也要降级
            facts_list = [{"error": "外部事实采集不可用：%s" % exc}]
        try:
            tail = _thread_tail(ws.get("session"))
        except Exception as exc:  # noqa: BLE001 - 兜底：tail 自身再坏也不崩
            tail = {"text": "", "at": None, "session": None}
        ext = []
        for facts in facts_list:
            if not isinstance(facts, dict):
                ext.append("采集失败：adapter 返回 %s" % type(facts).__name__)
                continue
            if facts.get("error"):
                ext.append("采集失败：%s" % _one_line(facts.get("error"), 60))
                continue
            try:
                verdict = facts.get("verdict") or {}
                pipe = facts.get("pipeline") or {}
                ext.append("评审 %s/%s · 流水线 %s · head %s（%s）" % (
                    verdict.get("value"), verdict.get("blocking"), pipe.get("status"),
                    str(facts.get("remote_head") or "")[:8], facts.get("head_rel")))
            except Exception:  # noqa: BLE001 - facts 结构异常只影响这一行
                ext.append("采集失败：facts 结构异常")
        rows.append({"workspace": name, "path": ws.get("path"),
                     "session": tail.get("session"), "summary": _one_line(tail.get("text")),
                     "at": tail.get("at"), "facts": ext,
                     "worker": worker or None, "workerBound": bound, "workerIssue": issue})
    if getattr(args, "json", False):
        payload = {"generated_at": iso_now(), "threads": rows}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    for row in rows:
        try:
            print("· %s%s" % (row["workspace"],
                              ("（" + str(row["session"])[-8:] + "）") if row.get("session") else ""))
            if not row.get("workerBound"):
                print("  · worker 未绑定（%s：%s）" % (row.get("worker") or "未配置",
                                                    row.get("workerIssue") or "unknown"))
            print("  %s" % (row["summary"] or "（该会话还没有可读的汇报摘要）"))
            for line in row["facts"]:
                print("  · %s" % line)
        except Exception as exc:  # noqa: BLE001 - 渲染失败也继续下一行
            print("· %s（渲染失败：%s）" % (row.get("workspace"), exc))
    return 0


def command_inbox(args):
    """fleetd inbox：只列需要人动手的事项（新项标 [NEW]，去重、最多 20 条）。"""
    cfg = _workspaces_config()
    items = _collect_inbox(cfg)
    saved = _inbox_state()
    seen = set(saved.get("seen", []))
    new_items = []
    for item in items:
        item["new"] = item["key"] not in seen
        if item["new"]:
            new_items.append(item)
    if getattr(args, "notify", None) and new_items:
        target = args.notify
        text = "\n".join("· %s · %s · 需要：%s%s" % (i["workspace"], i["text"], i["action"],
                                                     (" · " + i["link"]) if i.get("link") else "")
                         for i in new_items[:8])[:1500]
        subprocess.run([sys.executable, os.path.abspath(__file__), "send", target, text],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not getattr(args, "dry_run", False):
        saved["seen"] = list(dict.fromkeys(list(seen) + [i["key"] for i in items]))[-200:]
        _save_inbox_state(saved)
    if getattr(args, "json", False):
        print(json.dumps({"generated_at": iso_now(), "items": items,
                          "new": [i["key"] for i in new_items]}, ensure_ascii=False, indent=2, default=str))
        return 0
    if not items:
        print("收件箱：没有需要你动手的事")
        return 0
    for item in items:
        flag = "[NEW] " if item["new"] else "      "
        print("%s%s · %s · 需要：%s%s" % (flag, item["workspace"], item["text"], item["action"],
                                         (" · " + item["link"]) if item.get("link") else ""))
    print("\n共 %d 条（新 %d 条），按时间倒序" % (len(items), len(new_items)))
    return 0


# ---------------------------------------------------------------------------
# 心跳（passive + active）与 interject（运行中插话）
# ---------------------------------------------------------------------------
#
# 两层心跳：
#   passive  `fleetd beat --once`  —— 不依赖 worker 配合，直接读会话日志最后事件；
#   active   `fleetd beat --task T07 --note "..."` —— worker 自己报一句进度。
# 快照落在 <workspace>/state/fleet_watch/beats.jsonl（一个 worker 一行，覆盖式），
# 事件推 lead，并追加到 beat-events.jsonl 供复盘。
#
# interject 走 DSH 的原生 `session/prompt` (mode="steer")：agent.steer ->
# inbox.splice("next-step")，在**同一个 turn 的下一个 step 边界**生效，不会新开
# turn。依据见 dsh-agent-loop/lib/index.js:582 (`steer`) 与
# dsh-api-session-controller/lib/types/commands.js:351 (`agent.steer(message)`).
# 侧车通过本机 DSH 的 `/api/session/prompt` HTTP RPC 调用；鉴权使用
# `$DSH_HOME/.credentials.yaml` 里的 browser-session 签名密钥，按 DSH
# client-connection 的 cookie 格式现签一个一小时有效的本地浏览器 cookie
# (dsh-client-connection/lib/index.js:335-356)。不写 DSH 配置、不重启 DSH。
# 不能用 steer 时：先 `session/cancel` 再 `session/prompt` mode="queue"（降级为
# 新 turn）；连 RPC 都不可用时退回 relay 队列（下一 turn 生效），都明确标记
# degraded 并以退出码 3 告知调用方。
BEAT_STALE_SECONDS_DEFAULT = 300.0   # 5 分钟
BEAT_DEAD_SECONDS_DEFAULT = 900.0    # 15 分钟
BEAT_SCHEMA = 1
BEAT_ACTIVE_STATUSES = ("queued", "dispatched", "running", "verifying", "rework", "needs_decision")
INTERJECT_SCHEMA = 1
INTERJECT_TEXT_LIMIT = 8000
DSH_API_TIMEOUT_DEFAULT = 15.0
DSH_PROMPT_REQUEST_PREFIX = "fleetd-interject-"


def beats_path():
    return os.path.join(watch_dir(), "beats.jsonl")


def beat_events_path():
    return os.path.join(watch_dir(), "beat-events.jsonl")


def beat_alert_state_path():
    return os.path.join(watch_dir(), "beat-alerts.json")


def interject_log_path():
    return os.path.join(watch_dir(), "interject.jsonl")


def _atomic_write_lines(path, lines):
    """tmp + rename so a reader never sees a half-written beats snapshot."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            for line in lines:
                handle.write(str(line).rstrip("\n") + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _append_jsonl(path, record):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def read_beats(path=None):
    """Latest snapshot per worker: {sessionId|taskId: record} (last line wins)."""
    path = path or beats_path()
    latest = {}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if line == "":
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                key = record.get("sessionId") or record.get("taskId") or ""
                if key:
                    latest[str(key)] = record
    except OSError:
        pass
    return latest


def beat_for_session(session_id, beats=None):
    """Latest beat snapshot for a session id, tolerant of `session-` spelling."""
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None
    beats = read_beats() if beats is None else beats
    key = session_key(session_id.strip())
    for candidate, record in beats.items():
        if session_key(str(candidate)) == key:
            return record
    return None


def _beat_seconds(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def beat_thresholds(args=None):
    stale = _beat_seconds(os.environ.get("FLEET_BEAT_STALE_SECONDS"), BEAT_STALE_SECONDS_DEFAULT)
    dead = _beat_seconds(os.environ.get("FLEET_BEAT_DEAD_SECONDS"), BEAT_DEAD_SECONDS_DEFAULT)
    if args is not None:
        if getattr(args, "stale_seconds", None) is not None:
            stale = _beat_seconds(args.stale_seconds, stale)
        if getattr(args, "dead_seconds", None) is not None:
            dead = _beat_seconds(args.dead_seconds, dead)
    if dead < stale:
        dead = stale
    return stale, dead


def beat_level(idle_seconds, stale, dead):
    if idle_seconds is None:
        return "unknown"
    if idle_seconds > dead:
        return "dead"
    if idle_seconds > stale:
        return "stale"
    return "active"


def _event_text(event, limit=400):
    try:
        data = event.get("data") or {}
        message = data.get("message") or {}
        if message:
            return text_of(message.get("content"), limit)
        for message in data.get("inserted") or []:
            body = text_of((message or {}).get("content"), limit)
            if body:
                return body
    except (TypeError, AttributeError):
        pass
    return ""


def session_activity(session_id, now_ms=None, tail_bytes=524288, max_events=400):
    """One worker's last-activity snapshot, purely from its session log.

    `lastEventKind` is the last event type; `openTools` names the tool calls that
    have no matching `tool/result` yet, which is what "正在 tool/call" means.
    """
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    snapshot = {
        "sessionId": session_id, "logPath": None, "lastEventAt": None,
        "lastEventMs": None, "lastEventKind": None, "lastTool": None,
        "openTools": [], "lastAssistantAt": None, "idleSeconds": None,
        "events": 0, "error": None,
    }
    try:
        path = find_session_file(session_id) if session_id else None
    except Exception as exc:  # noqa: BLE001 - a bad sessions tree must not kill the beat
        path = None
        snapshot["error"] = str(exc)
    if not path:
        snapshot["error"] = snapshot["error"] or "会话日志不存在"
        return snapshot
    snapshot["logPath"] = path
    try:
        events = tail_session_events(path, tail_bytes=tail_bytes, max_events=max_events) or []
    except Exception as exc:  # noqa: BLE001 - unreadable/partial frames degrade, never raise
        events = []
        snapshot["error"] = str(exc)
    snapshot["events"] = len(events)
    last_ms = None
    last_kind = None
    last_tool = None
    last_assistant_ms = None
    open_tools = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = event.get("time")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            last_ms = int(stamp)
            last_kind = str(event.get("type") or "-")
        kind = event.get("type")
        data = event.get("data") or {}
        if kind == "assistant/message":
            stamp = event.get("time")
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                last_assistant_ms = int(stamp)
        elif kind == "tool/call":
            call_id = str(data.get("callId") or "")
            name = str(data.get("name") or "-")
            if call_id:
                open_tools[call_id] = name
            last_tool = name
        elif kind == "tool/result":
            message = data.get("message") or {}
            call_id = str(data.get("toolCallId") or message.get("toolCallId") or "")
            if call_id:
                open_tools.pop(call_id, None)
    if last_ms is None:
        try:
            last_ms = int(os.path.getmtime(path) * 1000)
            last_kind = last_kind or "mtime"
        except OSError:
            return snapshot
    snapshot["lastEventMs"] = last_ms
    snapshot["lastEventAt"] = iso_from_ms(last_ms)
    snapshot["lastEventKind"] = last_kind
    snapshot["lastTool"] = last_tool
    snapshot["openTools"] = [name for name in open_tools.values() if name]
    snapshot["lastAssistantAt"] = iso_from_ms(last_assistant_ms) if last_assistant_ms else None
    snapshot["idleSeconds"] = max(0, int((now_ms - last_ms) / 1000))
    return snapshot


def _activity_phrase(record):
    """「最后活动 12s 前 · 正在 tool/call (pwsh)」for inbox/threads/beat output."""
    if not isinstance(record, dict):
        return ""
    idle = record.get("idleSeconds")
    if idle is None:
        return "最后活动未知"
    try:
        idle = int(idle)
    except (TypeError, ValueError):
        return "最后活动未知"
    if idle < 60:
        ago = "%ds 前" % idle
    elif idle < 3600:
        ago = "%dm%02ds 前" % (idle // 60, idle % 60)
    else:
        ago = "%dh%02dm 前" % (idle // 3600, (idle % 3600) // 60)
    tools = record.get("openTools") or []
    if tools:
        doing = "正在 tool/call (%s)" % tools[0]
    elif record.get("lastEventKind"):
        doing = "最后事件 %s" % record["lastEventKind"]
    else:
        doing = "无事件"
    return "最后活动 %s · %s" % (ago, doing)


def _active_beat_cards(state):
    cards = []
    for task in (state.get("tasks") if isinstance(state.get("tasks"), list) else []):
        if not isinstance(task, dict):
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") in ("passed", "failed", "paused"):
            continue
        cards.append(task)
    return cards


def collect_beat_targets(state, aliases):
    """sessionId -> {taskIds, aliases, titles, alertable} for every bound worker."""
    by_session = {}
    alias_by_id = {session_key(value): key for key, value in (aliases or {}).items()
                   if isinstance(value, str) and value}
    for task in _active_beat_cards(state):
        worker = task.get("workerSessionId")
        if not isinstance(worker, str) or worker.strip() == "":
            continue
        key = session_key(worker.strip())
        entry = by_session.setdefault(key, {
            "sessionId": worker.strip(), "taskIds": [], "aliases": [],
            "titles": [], "alertable": False,
        })
        entry["taskIds"].append(str(task.get("id") or ""))
        entry["titles"].append(str(task.get("title") or ""))
        alias = alias_by_id.get(key)
        if alias and alias not in entry["aliases"]:
            entry["aliases"].append(alias)
        if str(task.get("status") or "") in ("queued", "dispatched", "running", "rework"):
            entry["alertable"] = True
    return by_session


def _beat_record(entry, activity, stale, dead, source="passive", note=None,
                 last_beat_at=None):
    level = beat_level(activity.get("idleSeconds"), stale, dead)
    record = {
        "schema": BEAT_SCHEMA,
        "at": iso_now(),
        "source": source,
        "sessionId": entry.get("sessionId"),
        "taskIds": entry.get("taskIds") or [],
        "aliases": entry.get("aliases") or [],
        "title": (entry.get("titles") or [""])[0],
        "lastEventAt": activity.get("lastEventAt"),
        "lastEventMs": activity.get("lastEventMs"),
        "lastEventKind": activity.get("lastEventKind"),
        "lastTool": activity.get("lastTool"),
        "openTools": activity.get("openTools") or [],
        "lastAssistantAt": activity.get("lastAssistantAt"),
        "idleSeconds": activity.get("idleSeconds"),
        "state": level,
        "alertable": bool(entry.get("alertable")),
        "logPath": activity.get("logPath"),
        "note": note,
        "lastBeatAt": last_beat_at,
    }
    if activity.get("error"):
        record["error"] = activity["error"]
    return record


def _beat_label(record):
    alias = (record.get("aliases") or [""])[0]
    tasks = ",".join(record.get("taskIds") or [])
    return "%s%s" % (alias or "worker", ("/" + tasks) if tasks else "")


def _load_beat_alerts():
    try:
        with open(beat_alert_state_path(), "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("workers"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "workers": {}}


def _save_beat_alerts(state):
    path = beat_alert_state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _commander_session(state):
    value = state.get("commanderSessionId") if isinstance(state, dict) else None
    if isinstance(value, str) and value.strip() != "":
        return value.strip()
    try:
        return resolve_target("lead", load_targets())
    except SystemExit:
        return None


def _beat_alert_text(record, level):
    label = _beat_label(record)
    idle = int(record.get("idleSeconds") or 0)
    if idle < 120:
        age = "%d 秒" % idle
    elif idle < 3600:
        age = "%d 分 %d 秒" % (idle // 60, idle % 60)
    else:
        age = "%d 小时 %d 分" % (idle // 3600, (idle % 3600) // 60)
    doing = _activity_phrase(record)
    if level == "dead":
        return ("💀 beat-dead: %s 已 %s 无事件（%s）。建议换人：`fleetd spawn` 新 worker，"
                "或先 `fleetd interject` 问一句再决定。" % (label, age, doing))
    return ("⚠️ beat-stale: %s 已 %s 无事件（%s）。让它 `fleetd beat --note` 报一句；"
            "若在跑长命令可忽略，跑飞了就准备换人。" % (label, age, doing))


def _queue_lead_notice(session_id, text, key):
    message_id = "fleet-beat-%s-%d" % (re.sub(r"[^A-Za-z0-9_.-]", "-", str(key))[:60],
                                       int(time.time() * 1000))
    try:
        enqueue_relay_notice(session_id, text, message_id,
                             {"source": "fleetd-beat", "kind": "beat"})
        return {"queued": True, "messageId": message_id, "sessionId": session_id}
    except OSError as exc:
        return {"queued": False, "error": str(exc), "messageId": message_id}


def command_beat(args):
    """`beat --once` (passive) / `beat --task T07 --note ...` (active)."""
    if getattr(args, "task", None):
        return _active_beat(args)
    return _passive_beat(args)


def _passive_beat(args):
    stale, dead = beat_thresholds(args)
    now_ms = int(time.time() * 1000)
    now_iso = iso_from_ms(now_ms)
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError) as exc:
        print("beat: state.json 不可读：%s" % exc, file=sys.stderr)
        return 1
    aliases = _alias_table()
    targets = collect_beat_targets(state, aliases)
    previous = read_beats()
    records = []
    for entry in targets.values():
        activity = session_activity(entry["sessionId"], now_ms=now_ms)
        prior = previous.get(entry["sessionId"]) or {}
        record = _beat_record(entry, activity, stale, dead, source="passive",
                              note=prior.get("note"), last_beat_at=prior.get("lastBeatAt"))
        records.append(record)
    # Keep task-only active notes that have no bound session (still visible in inbox).
    for key, prior in previous.items():
        if key in targets or prior.get("source") != "worker":
            continue
        if prior.get("taskId") and not prior.get("sessionId"):
            records.append(prior)
    records.sort(key=lambda item: (str(item.get("sessionId") or ""), str(item.get("taskId") or "")))
    dry_run = bool(getattr(args, "dry_run", False))
    if not dry_run:
        _atomic_write_lines(beats_path(), [json.dumps(r, ensure_ascii=False) for r in records])
    # Alert transitions (per worker), deduped by the last observed event time.
    alert_state = _load_beat_alerts()
    workers = alert_state.setdefault("workers", {})
    events = []
    commander = _commander_session(state)
    notify = not bool(getattr(args, "no_notify", False)) and not dry_run
    for record in records:
        sid = record.get("sessionId")
        if not sid:
            continue
        level = record.get("state")
        prior = workers.get(sid) if isinstance(workers.get(sid), dict) else {}
        previous_level = str(prior.get("level") or "")
        alertable = bool(record.get("alertable"))
        if not alertable or level not in ("stale", "dead"):
            if previous_level in ("stale", "dead"):
                workers[sid] = {"level": "active", "lastEventMs": record.get("lastEventMs"),
                                "at": now_iso}
            elif level == "active":
                workers[sid] = {"level": "active", "lastEventMs": record.get("lastEventMs"),
                                "at": now_iso}
            continue
        if previous_level == level and prior.get("lastEventMs") == record.get("lastEventMs"):
            continue  # same idle epoch, already reported
        text = _beat_alert_text(record, level)
        delivery = None
        if notify and commander:
            delivery = _queue_lead_notice(commander, text, "%s-%s" % (sid, level))
        event = {
            "schema": BEAT_SCHEMA, "at": now_iso,
            "kind": "beat-%s" % level, "level": level,
            "sessionId": sid, "taskIds": record.get("taskIds") or [],
            "aliases": record.get("aliases") or [],
            "idleSeconds": record.get("idleSeconds"),
            "lastEventAt": record.get("lastEventAt"),
            "lastEventKind": record.get("lastEventKind"),
            "text": text, "notify": delivery,
        }
        events.append(event)
        workers[sid] = {"level": level, "lastEventMs": record.get("lastEventMs"),
                        "at": now_iso, "notifiedAt": now_iso if delivery and delivery.get("queued") else None}
        if not dry_run:
            _append_jsonl(beat_events_path(), event)
    if not dry_run:
        _save_beat_alerts(alert_state)
    payload = {
        "generatedAt": now_iso, "staleSeconds": stale, "deadSeconds": dead,
        "beats": records, "alerts": events,
        "commander": commander, "dryRun": dry_run,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    if not records:
        print("心跳：没有已绑定 worker 的活跃卡")
        return 0
    print("%-10s %-14s %-8s %-28s %s" % ("worker", "task", "idle", "最后活动", "状态"))
    for record in records:
        label = _beat_label(record)
        idle = record.get("idleSeconds")
        idle_text = "-" if idle is None else ("%ds" % int(idle) if int(idle) < 60
                                              else "%dm%02ds" % (int(idle) // 60, int(idle) % 60))
        print("%-10s %-14s %-8s %-28s %s%s" % (
            label, ",".join(record.get("taskIds") or [])[:14], idle_text,
            _activity_phrase(record),
            record.get("state"),
            (" · note: " + str(record.get("note"))[:40]) if record.get("note") else ""))
    for event in events:
        print("\n[%s] %s" % (event["kind"], event["text"]))
        delivery = event.get("notify") or {}
        if delivery.get("queued"):
            print("  -> lead relay queue (%s)" % delivery.get("messageId"))
        elif delivery:
            print("  -> lead 未入队：%s" % delivery.get("error"))
    return 0


def _write_state_card(task_id, mutate):
    """Read-modify-write one card under state.lock with optimistic retry."""
    last_error = None
    for _attempt in range(5):
        try:
            with file_lock(state_lock_path(), timeout=report_lock_timeout()):
                raw = _read_state_bytes()
                state = _decode_state(raw)
                target = None
                for task in state.get("tasks") or []:
                    if isinstance(task, dict) and str(task.get("id") or "").upper() == task_id.upper():
                        target = task
                        break
                if target is None:
                    raise FleetdError("没有这张卡：%s" % task_id)
                result = mutate(target, state)
                state["updatedAt"] = iso_now()
                if _write_state_atomic(state, guard_raw=raw):
                    return state, result
        except FleetdError:
            raise
        except Exception as exc:  # noqa: BLE001 - retry a transient lock/read failure
            last_error = exc
        time.sleep(0.05)
    raise FleetdError("写 state.json 失败（5 次重试后）：%s" % last_error)


def _active_beat(args):
    task_id = normalize_task_id(args.task)
    note = normalize_report_note(args.note)
    if note is None or str(note).strip() == "":
        print("beat: --note 不能为空", file=sys.stderr)
        return 1
    now_iso = iso_now()
    now_ms = int(time.time() * 1000)

    def mutate(task, state):
        task["lastBeatAt"] = now_iso
        task["lastBeatNote"] = note
        return dict(task)

    try:
        state, card = _write_state_card(task_id, mutate)
    except FleetdError as exc:
        print("beat: %s" % exc, file=sys.stderr)
        return 1
    sid = card.get("workerSessionId") or ""
    aliases = _alias_table()
    alias = next((key for key, value in aliases.items()
                  if sid and session_key(value) == session_key(sid)), "")
    entry = {"sessionId": sid, "taskIds": [task_id], "aliases": [alias] if alias else [],
             "titles": [card.get("title") or ""], "alertable": True}
    activity = session_activity(sid, now_ms=now_ms) if sid else {
        "lastEventAt": None, "lastEventMs": None, "lastEventKind": None,
        "lastTool": None, "openTools": [], "lastAssistantAt": None,
        "idleSeconds": None, "logPath": None,
    }
    stale, dead = beat_thresholds(args)
    record = _beat_record(entry, activity, stale, dead, source="worker", note=note,
                          last_beat_at=now_iso)
    record["taskId"] = task_id
    latest = read_beats()
    if sid:
        latest[sid] = record
    else:
        latest[task_id] = record
    lines = [json.dumps(value, ensure_ascii=False) for value in latest.values()]
    _atomic_write_lines(beats_path(), lines)
    # A fresh worker beat clears any stale/dead alert episode for that session.
    alerts = _load_beat_alerts()
    if sid and isinstance(alerts.get("workers"), dict) and sid in alerts["workers"]:
        alerts["workers"][sid] = {"level": "active", "lastEventMs": activity.get("lastEventMs"),
                                  "at": now_iso}
        _save_beat_alerts(alerts)
    payload = {"ok": True, "taskId": task_id, "note": note, "beat": record}
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print("%s <- %s：%s · note: %s" % (
            task_id, _beat_label(record), _activity_phrase(record), note))
    return 0


# -- DSH HTTP RPC: the native `session/prompt` (mode=steer) channel ------------

class DshApiError(Exception):
    """DSH /api RPC unavailable or refused; callers decide the fallback."""


def dsh_base_url(explicit=None):
    for value in (explicit, os.environ.get("FLEET_DSH_URL"), os.environ.get("DSH_WEB_URL")):
        if isinstance(value, str) and value.strip() != "":
            url = value.strip().rstrip("/")
            if "://" not in url:
                url = "http://" + url
            return url
    return "http://127.0.0.1:55350"


def dsh_credentials_path():
    override = os.environ.get("FLEET_CREDENTIALS")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(DSH_HOME, ".credentials.yaml")


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").replace("=", "")


def _b64url_decode(value):
    text = str(value or "").strip()
    if text == "":
        raise ValueError("empty base64url value")
    padding = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text.replace("-", "+").replace("_", "/") + padding)


def dsh_browser_secret():
    """Read DSH's durable browser-session signing key (0600 credentials file)."""
    path = dsh_credentials_path()
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError as exc:
        raise DshApiError("读不到 DSH 凭据文件 %s：%s" % (path, exc))
    match = re.search(
        r"client-connection/browser-session:\s*\n(?:[ \t]+[^\n]*\n)*?[ \t]+secret:\s*([A-Za-z0-9_-]+)",
        text,
    )
    if not match:
        raise DshApiError("凭据文件里没有 client-connection/browser-session 密钥：%s" % path)
    secret = _b64url_decode(match.group(1))
    if len(secret) != 32:
        raise DshApiError("browser-session 密钥长度异常（%d != 32）" % len(secret))
    return secret


def dsh_cookie_header(base_url=None, lifetime_seconds=3600):
    """Mint the exact cookie DSH's connection fence accepts (version 1 browser).

    Uses the same authority-bound name and HMAC as
    `dsh-client-connection/lib/index.js` (cookieName/encodeCookie/signature).
    One hour, localhost only; the secret never leaves this process.
    """
    base = dsh_base_url(base_url)
    authority = urllib.parse.urlsplit(base).netloc
    if authority == "":
        raise DshApiError("DSH URL 没有 authority：%s" % base)
    now_ms = int(time.time() * 1000)
    payload = {
        "version": 1, "authority": authority, "issuedAt": now_ms,
        "expiresAt": now_ms + int(max(60, lifetime_seconds) * 1000),
    }
    body = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signature = _b64url(hmac.new(dsh_browser_secret(), body.encode("ascii"), hashlib.sha256).digest())
    name = "dsh-auth-" + _b64url(hashlib.sha256(authority.encode("utf-8")).digest())
    return "%s=v1.%s.%s" % (name, body, signature)


def dsh_rpc(method, args, base_url=None, timeout=DSH_API_TIMEOUT_DEFAULT):
    """One HTTP RPC on DSH's `/api/<method>` client-request envelope."""
    base = dsh_base_url(base_url)
    authority = urllib.parse.urlsplit(base).netloc
    envelope = {
        "type": "client-request",
        "rpcId": "fleetd-" + uuid.uuid4().hex,
        "method": method,
        "payload": {"args": args},
    }
    request = urllib.request.Request(
        base + "/api/" + method,
        data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cookie": dsh_cookie_header(base),
            "Host": authority,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except OSError:
            pass
        raise DshApiError("DSH API %s HTTP %s：%s" % (method, exc.code, detail))
    except (urllib.error.URLError, OSError) as exc:
        raise DshApiError("DSH API %s 不可达（%s）：%s" % (method, base, exc))
    try:
        decoded = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise DshApiError("DSH API %s 返回非 JSON：%r" % (method, raw[:200]))
    result = decoded.get("result") if isinstance(decoded, dict) else None
    if not isinstance(result, dict):
        raise DshApiError("DSH API %s 返回缺少 result：%r" % (method, decoded))
    if not result.get("ok"):
        error = result.get("error") or {}
        raise DshApiError("DSH API %s 拒绝：%s %s" % (
            method, error.get("code") or "gateway/error", error.get("message") or ""))
    return result.get("value")


def dsh_session_row(session_id, base_url=None, timeout=DSH_API_TIMEOUT_DEFAULT):
    """Read one session from `session/list`; None when the host does not list it."""
    value = dsh_rpc("session/list", {"_request": {}}, base_url=base_url, timeout=timeout)
    items = value.get("items") if isinstance(value, dict) else None
    for item in items or []:
        if isinstance(item, dict) and session_key(str(item.get("sessionId") or "")) == session_key(session_id):
            return item
    return None


def _session_row_active_questions(row):
    values = ((row or {}).get("projections") or {}).get("values") or {}
    questions = values.get("userQuestions") or {}
    active = questions.get("active") if isinstance(questions, dict) else None
    return list(active) if isinstance(active, list) else []


def _pending_question_events(session_id):
    """Offline blocked check: ask_user_question tool/call without a tool/result."""
    path = find_session_file(session_id) if session_id else None
    if not path:
        return []
    events = tail_session_events(path, tail_bytes=1048576, max_events=800) or []
    pending = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        data = event.get("data") or {}
        if kind == "tool/call" and str(data.get("name") or "") == "ask_user_question":
            pending[str(data.get("callId") or "")] = event
        elif kind == "tool/result":
            message = data.get("message") or {}
            call_id = str(data.get("toolCallId") or message.get("toolCallId") or "")
            pending.pop(call_id, None)
    return [event for event in pending.values() if event]


def _session_tail_snapshot(session_id, tail_bytes=1048576, max_events=800):
    path = find_session_file(session_id) if session_id else None
    events = tail_session_events(path, tail_bytes=tail_bytes, max_events=max_events) if path else None
    events = [event for event in (events or []) if isinstance(event, dict)]
    seqs = [event.get("seq") for event in events
            if isinstance(event.get("seq"), int) and not isinstance(event.get("seq"), bool)]
    return {
        "sessionId": session_id, "path": path, "events": events,
        "lastSeq": max(seqs) if seqs else 0,
        "turnStarts": sum(1 for event in events if event.get("type") == "turn/start"),
        "turnEnds": sum(1 for event in events if event.get("type") == "turn/end"),
        "lastTurn": None,
    }


def _inserted_text(message):
    try:
        return text_of((message or {}).get("content"), INTERJECT_TEXT_LIMIT)
    except (TypeError, AttributeError):
        return ""


def _wait_interject_evidence(session_id, token, before, wait_seconds,
                             expected_target=None):
    """Poll the session log for the splice and the same-turn response."""
    started = time.monotonic()
    deadline = started + max(0.0, float(wait_seconds or 0))
    evidence = {
        "spliceSeen": False, "splicedTarget": None, "splicedSeq": None,
        "newTurn": False, "turnStartsAfter": 0, "responded": False,
        "responseText": "", "waitedSeconds": 0.0, "timedOut": False,
        "assistantAfterSplice": None,
    }
    while True:
        current = _session_tail_snapshot(session_id)
        new_events = [event for event in current["events"]
                      if isinstance(event.get("seq"), int) and event["seq"] > int(before.get("lastSeq") or 0)]
        spliced = None
        for event in new_events:
            if event.get("type") != "agent/inbox/spliced":
                continue
            inserted = (event.get("data") or {}).get("inserted") or []
            if any(token in _inserted_text(message) for message in inserted):
                spliced = event
        if spliced is not None and not evidence["spliceSeen"]:
            data = spliced.get("data") or {}
            evidence["spliceSeen"] = True
            evidence["splicedTarget"] = data.get("target")
            evidence["splicedSeq"] = spliced.get("seq")
        starts = [event for event in new_events if event.get("type") == "turn/start"]
        evidence["turnStartsAfter"] = len(starts)
        evidence["newTurn"] = len(starts) > 0
        if spliced is not None:
            splice_seq = spliced.get("seq") or 0
            replies = [event for event in new_events
                       if event.get("type") == "assistant/message" and (event.get("seq") or 0) > splice_seq]
            if replies:
                snippet = _event_text(replies[-1], 400).strip()
                if snippet:
                    evidence["responded"] = True
                    evidence["responseText"] = snippet
                    evidence["assistantAfterSplice"] = iso_from_ms(replies[-1].get("time") or 0)
        evidence["waitedSeconds"] = round(time.monotonic() - started, 1)
        if spliced is not None:
            # `--wait-seconds` is a budget for the response, not for the splice.
            if evidence["responded"] or time.monotonic() >= deadline:
                break
        elif time.monotonic() >= deadline:
            evidence["timedOut"] = True
            break
        time.sleep(0.25)
    if expected_target and evidence["splicedTarget"] and evidence["splicedTarget"] != expected_target:
        evidence["targetMismatch"] = True
    return evidence


def _queue_interject_message(session_id, text, token):
    record = {
        "id": "fleetd-interject-" + token,
        "sessionId": session_id,
        "text": text,
        "source": "fleetd-interject",
        "interjectId": token,
        # Forward-looking: a relay host that understands `mode` can steer; today's
        # installed host ignores unknown fields and queues this for the next turn.
        "mode": "steer",
    }
    os.makedirs(HOME, exist_ok=True)
    with open(QUEUE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record["id"]


def command_interject(args):
    text = " ".join(args.text).strip()
    if text == "":
        print("interject: 指令不能为空", file=sys.stderr)
        return 1
    if len(text) > INTERJECT_TEXT_LIMIT:
        print("interject: 指令超过 %d 字" % INTERJECT_TEXT_LIMIT, file=sys.stderr)
        return 1
    targets = load_targets()
    try:
        session_id = resolve_target(args.target, targets)
    except SystemExit as exc:
        print("interject: %s" % exc, file=sys.stderr)
        return 1
    token = uuid.uuid4().hex[:12]
    message_text = "%s\n[fleetd-interject %s]" % (text, token)
    wait_seconds = 8.0 if args.wait_seconds is None else max(0.0, float(args.wait_seconds))
    before = _session_tail_snapshot(session_id)
    base_url = dsh_base_url(getattr(args, "url", None))
    api_error = None
    row = None
    try:
        row = dsh_session_row(session_id, base_url=base_url)
    except DshApiError as exc:
        api_error = str(exc)
    active_questions = _session_row_active_questions(row) if row else []
    pending_offline = _pending_question_events(session_id) if row is None else []
    if active_questions or pending_offline:
        detail = ""
        if active_questions:
            detail = "active=%d" % len(active_questions)
        elif pending_offline:
            detail = "ask_user_question 未返回（seq %s）" % (pending_offline[-1].get("seq"))
        record = {
            "schema": INTERJECT_SCHEMA, "at": iso_now(), "target": args.target,
            "sessionId": session_id, "text": text, "token": token,
            "midTurn": bool(row.get("running")) if row else None,
            "degraded": False, "path": "blocked-question",
            "api": {"available": row is not None, "error": api_error},
            "result": {"ok": False, "reason": "blocked-question", "detail": detail},
        }
        _append_jsonl(interject_log_path(), record)
        print("interject: 该会话被交互式提问阻塞，建议换人（%s；%s）" % (session_id, detail))
        print("  未投递：不会把指令塞进队列空等。先用 `fleetd send` 回答/取消问题，或换一个 worker。")
        return 2
    mid_turn = bool(row.get("running")) if row else bool(
        before.get("turnStarts", 0) > before.get("turnEnds", 0))
    path = None
    degraded = False
    degraded_reason = None
    request_id = DSH_PROMPT_REQUEST_PREFIX + token
    prompt_request = {
        "requestId": request_id, "sessionId": session_id, "mode": "steer",
        "content": [{"type": "text", "text": message_text}],
    }
    if row is not None:
        try:
            dsh_rpc("session/prompt", {"request": prompt_request}, base_url=base_url)
            path = "steer"
        except DshApiError as exc:
            api_error = str(exc)
            if mid_turn:
                # Spec fallback: cancel the current turn, then resend as a takeover
                # message (a new turn is the honest cost of not being able to steer).
                try:
                    dsh_rpc("session/cancel", {"request": {"sessionId": session_id}}, base_url=base_url)
                    dsh_rpc("session/prompt", {"request": dict(prompt_request, mode="queue")},
                            base_url=base_url)
                    path = "cancel+resend"
                    degraded = True
                    degraded_reason = "steer 失败后 cancel+resend：%s" % exc
                except DshApiError as exc2:
                    api_error = "%s; cancel+resend: %s" % (exc, exc2)
                    path = None
            else:
                path = None
    if path is None:
        # Last resort: the existing file bridge. It lands on next-turn, not this turn.
        if not degraded:
            _queue_interject_message(session_id, message_text, token)
            path = "relay-queue"
            degraded = True
            degraded_reason = "DSH API 不可用，退回 relay 队列（下一 turn 生效）：%s" % (api_error or "unknown")
    if path is None:
        record = {
            "schema": INTERJECT_SCHEMA, "at": iso_now(), "target": args.target,
            "sessionId": session_id, "text": text, "token": token, "midTurn": mid_turn,
            "degraded": True, "path": "failed",
            "api": {"available": row is not None, "error": api_error},
            "result": {"ok": False, "reason": "delivery-failed"},
        }
        _append_jsonl(interject_log_path(), record)
        print("interject: 投递失败（%s）" % (api_error or "unknown"), file=sys.stderr)
        return 1
    expected = "next-step" if path in ("steer", "cancel+resend") else "next-turn"
    evidence = _wait_interject_evidence(session_id, token, before, wait_seconds,
                                        expected_target=expected)
    record = {
        "schema": INTERJECT_SCHEMA, "at": iso_now(), "target": args.target,
        "sessionId": session_id, "text": text, "token": token, "midTurn": mid_turn,
        "degraded": degraded, "degradedReason": degraded_reason, "path": path,
        "api": {"available": row is not None, "running": row.get("running") if row else None,
                "error": api_error},
        "before": {"lastSeq": before.get("lastSeq"), "turnStarts": before.get("turnStarts")},
        "result": {
            "ok": True, "accepted": True, "expectedSpliceTarget": expected,
            "spliceSeen": evidence.get("spliceSeen"),
            "splicedTarget": evidence.get("splicedTarget"),
            "splicedSeq": evidence.get("splicedSeq"),
            "newTurn": evidence.get("newTurn"),
            "turnStartsAfter": evidence.get("turnStartsAfter"),
            "responded": evidence.get("responded"),
            "responseText": evidence.get("responseText"),
            "waitedSeconds": evidence.get("waitedSeconds"),
            "timedOut": evidence.get("timedOut"),
        },
    }
    _append_jsonl(interject_log_path(), record)
    if getattr(args, "json", False):
        print(json.dumps(record, ensure_ascii=False, indent=2, default=str))
    else:
        if degraded:
            print("DEGRADED: %s" % degraded_reason)
        print("interject -> %s（%s）· path=%s%s" % (
            args.target, session_id, path, " · mid-turn" if mid_turn else " · idle"))
        if evidence.get("spliceSeen"):
            print("  inbox splice: target=%s seq=%s" % (
                evidence.get("splicedTarget"), evidence.get("splicedSeq")))
        else:
            print("  未观测到 agent/inbox/spliced（等待 %.1fs）" % evidence.get("waitedSeconds", 0))
        if evidence.get("newTurn"):
            print("  ⚠ 出现新的 turn/start（%d 次）" % evidence.get("turnStartsAfter"))
        else:
            print("  turn：未新开（同一 turn 内）")
        if evidence.get("responded"):
            print("  响应：%s" % str(evidence.get("responseText"))[:160].replace("\n", " "))
        else:
            print("  响应：%s" % ("等待超时（%.1fs）" % wait_seconds if evidence.get("timedOut")
                                 else "未在等待窗口内出现"))
    return 0 if not degraded else 3


def _worker_status_map():
    """alias -> (HH:MM:SS, last_event)，来自 `fleetd status`。"""
    try:
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "status"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and re.match(r"^\d{2}:\d{2}:\d{2}$", parts[1]) and parts[2].startswith("last="):
            out[parts[0]] = (parts[1], parts[2][5:])
    return out


def _minutes_since(hhmmss):
    try:
        now = datetime.datetime.now()
        then = now.replace(hour=int(hhmmss[0:2]), minute=int(hhmmss[3:5]), second=int(hhmmss[6:8]), microsecond=0)
        if then > now:
            then = then - datetime.timedelta(days=1)
        return (now - then).total_seconds() / 60.0
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# `fleetd review`：可选的本地 review 门禁（包装用户配置的 review.py）
#
# 机制：review.py 按 `config.json` 的 `match` 前缀找仓库条目并跑该条目的 prelint；
# 未命中就 fail-closed 退 3（不调模型）。`catch-all` 条目可以兜住未登记仓库，
# 靠「最长前缀优先」不会抢走已登记仓库，保证「未登记」最差也有基础检查。
#
# 退出码语义原样透传：0=approve / 2=request_changes / 1,3=未验证（不得声称已评审）。
# 只有 exit 0 才把 head 写进 `<git-common-dir>/local-review/last-reviewed-head`，
# 下一次不带参数运行时据此自动改 `--since <上一轮 head>` 做增量。
# ---------------------------------------------------------------------------

LOCAL_REVIEW_DIR_DEFAULT = ""
REVIEW_CATCH_ALL = "catch-all"
REVIEW_EXIT_LABELS = {
    0: "approve",
    2: "request_changes",
    1: "needs_verification",
    3: "unverified",
}
REVIEW_LAST_HEAD_FILE = "last-reviewed-head"
REVIEW_ARTIFACT_SCAN_LIMIT = 200
REVIEW_TIMEOUT_MIN_DEFAULT = 60.0
_REVIEW_MODULE_CACHE = {}


def local_review_dir():
    """Directory holding the optional review.py gate; empty means not configured."""
    value = os.environ.get("FLEET_REVIEW_DIR") or config_get("review", "dir", LOCAL_REVIEW_DIR_DEFAULT)
    return os.path.expanduser(str(value).strip()) if isinstance(value, str) and value.strip() else ""


def local_review_script():
    directory = local_review_dir()
    return os.path.join(directory, "review.py") if directory else ""


def local_review_config_path():
    value = os.environ.get("FLEET_REVIEW_CONFIG")
    if isinstance(value, str) and value.strip():
        return os.path.expanduser(value.strip())
    directory = local_review_dir()
    return os.path.join(directory, "config.json") if directory else ""


def _review_module():
    """Import review.py for its config matcher only (never runs a review).

    Matching must stay 1:1 with `review.py`（路径前缀 + 最长前缀优先）, otherwise
    `fleetd review` could warn/not warn about catch-all wrongly. Import failures
    fall back to the local equivalent below, so an offline/test checkout still
    classifies catch-all correctly.
    """
    directory = local_review_dir()
    if not directory:
        return None
    if directory in _REVIEW_MODULE_CACHE:
        return _REVIEW_MODULE_CACHE[directory] or None
    module = None
    try:
        import importlib.util
        if directory not in sys.path:
            sys.path.insert(0, directory)
        spec = importlib.util.spec_from_file_location("local_review_engine", local_review_script())
        candidate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(candidate)
        module = candidate
    except Exception:  # noqa: BLE001 - fallback matcher keeps the command usable
        module = None
    _REVIEW_MODULE_CACHE[directory] = module or False
    return module


def _review_path_key(value):
    try:
        resolved = pathlib.Path(value).expanduser().resolve()
    except OSError:
        resolved = pathlib.Path(value)
    return str(resolved).replace("\\", "/").rstrip("/").casefold()


def _match_review_config_fallback(config, repo):
    key = _review_path_key(repo)
    best, best_len = None, -1
    for entry in (config or {}).get("repos") or []:
        if not isinstance(entry, dict):
            continue
        for pattern in entry.get("match") or []:
            if not isinstance(pattern, str) or not pattern.strip():
                continue
            prefix = _review_path_key(pattern)
            if key == prefix or key.startswith(prefix + "/"):
                if len(prefix) > best_len:
                    best, best_len = entry, len(prefix)
    return best


def match_review_config(config, repo):
    """Same answer as `review.py:match_repo_config`: prefix match, longest wins."""
    module = _review_module()
    if module is not None:
        try:
            return module.match_repo_config(config, pathlib.Path(repo))
        except Exception:  # noqa: BLE001 - fall back instead of failing the command
            pass
    return _match_review_config_fallback(config, repo)


def load_review_config(path=None):
    target = path or local_review_config_path()
    if not target:
        return {"version": 1, "repos": []}
    try:
        with open(target, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"version": 1, "repos": []}
    return data if isinstance(data, dict) else {"version": 1, "repos": []}


def _review_git(repo, *args, timeout=60):
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 3, "", str(error)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def review_repo_root(repo):
    """(toplevel, error): accept a worktree/subdirectory and resolve the real root."""
    directory = os.path.abspath(os.path.expanduser(str(repo)))
    if not os.path.isdir(directory):
        return None, "目录不存在：%s" % directory
    code, out, err = _review_git(directory, "rev-parse", "--show-toplevel")
    if code != 0 or not out:
        return None, err or "找不到 .git"
    return out, None


def review_git_common_dir(repo):
    code, out, _err = _review_git(repo, "rev-parse", "--git-common-dir")
    if code != 0 or not out:
        return os.path.join(repo, ".git")
    path = out if os.path.isabs(out) else os.path.join(repo, out)
    return os.path.realpath(path)


def review_git_head(repo):
    code, out, _err = _review_git(repo, "rev-parse", "HEAD")
    return (out if code == 0 and out else None)


def _review_is_ancestor(repo, ancestor, head):
    code, _out, _err = _review_git(repo, "merge-base", "--is-ancestor", ancestor, head)
    return code == 0


def review_last_head_path(repo):
    return os.path.join(review_git_common_dir(repo), "local-review", REVIEW_LAST_HEAD_FILE)


def read_review_cursor(repo):
    try:
        with open(review_last_head_path(repo), encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def write_review_cursor(repo, head):
    """Persist the approved head (atomic); returns (path, error)."""
    path = review_last_head_path(repo)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-fleetd"
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(str(head).strip() + "\n")
        os.replace(tmp, path)
        return path, None
    except OSError as error:
        return None, str(error)


def review_api_key():
    """(key, source): process env only; name configurable (default FLEET_REVIEW_API_KEY)."""
    env_name = str(config_get("review", "api_key_env", "FLEET_REVIEW_API_KEY") or "FLEET_REVIEW_API_KEY")
    value = (os.environ.get(env_name) or "").strip()
    if value:
        return value, "env " + env_name
    return "", None


def local_review_artifacts(repo, limit=REVIEW_ARTIFACT_SCAN_LIMIT):
    """Newest-first `[(dir, review.json payload)]` under `<git-common-dir>/local-review/`."""
    root = os.path.join(review_git_common_dir(repo), "local-review")
    try:
        entries = list(os.scandir(root))
    except OSError:
        return []
    directories = []
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            directories.append((entry.stat().st_mtime, entry.path))
        except OSError:
            continue
    directories.sort(reverse=True)
    artifacts = []
    for _mtime, directory in directories[:limit]:
        payload = _load_json(os.path.join(directory, "review.json"))
        if isinstance(payload, dict):
            artifacts.append((directory, payload))
    return artifacts


def local_review_coverage(repo, head):
    """(covered, artifact): an approve artifact whose `target.head_sha` is this head."""
    wanted = str(head or "").strip().lower()
    if not wanted:
        return False, None
    for directory, payload in local_review_artifacts(repo):
        target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
        sha = str(target.get("head_sha") or "").strip().lower()
        verdict = str(payload.get("recommendation") or "").strip()
        if sha == wanted and verdict == "approve":
            return True, {
                "dir": directory,
                "reviewJson": os.path.join(directory, "review.json"),
                "base": target.get("base_sha"),
                "verdict": verdict,
            }
    return False, None


def _load_json(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _review_unique_out_dir(root):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = os.path.join(root, stamp)
    suffix = 1
    while os.path.exists(candidate):
        suffix += 1
        candidate = os.path.join(root, "%s-%d" % (stamp, suffix))
    return candidate


def _run_review_process(cmd, cwd, env, timeout_sec):
    """Single seam for tests: one review.py invocation."""
    return subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout_sec,
    )


def _review_printerr(message):
    print(message, file=sys.stderr, flush=True)


def run_local_review(repo, since=None, base=None, timeout_min=None):
    """Invoke review.py with an explicit report dir; never raises.

    Returns {exitCode, runDir, payload, stdoutJson, stdout, stderr, logPath, head}.
    `exitCode` is review.py's own code (0/1/2/3), preserved on purpose.
    """
    timeout_min = float(timeout_min or REVIEW_TIMEOUT_MIN_DEFAULT)
    script = local_review_script()
    if not os.path.isfile(script):
        return {"exitCode": 3, "error": "找不到 %s" % script, "runDir": None, "payload": None}
    run_dir = _review_unique_out_dir(os.path.join(review_git_common_dir(repo), "local-review"))
    command = [sys.executable, script, "--repo", repo, "--prelint", "--json",
               "--out", run_dir, "--timeout", str(int(timeout_min))]
    if since:
        command += ["--since", since]
    elif base:
        command += ["--base", base]
    env = os.environ.copy()
    key, _source = review_api_key()
    if key:
        env_name = str(config_get("review", "api_key_env", "FLEET_REVIEW_API_KEY")
                       or "FLEET_REVIEW_API_KEY")
        env[env_name] = key
    try:
        os.makedirs(run_dir, exist_ok=True)
    except OSError as error:
        return {"exitCode": 3, "error": "无法创建报告目录 %s: %s" % (run_dir, error),
                "runDir": run_dir, "payload": None}
    try:
        proc = _run_review_process(command, repo, env, (timeout_min + 5) * 60)
        exit_code = int(proc.returncode)
        stdout, stderr = proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return {"exitCode": 3, "runDir": run_dir,
                "error": "review.py 超时（%.0f 分钟）" % timeout_min,
                "payload": None, "command": command}
    except OSError as error:
        return {"exitCode": 3, "runDir": run_dir,
                "error": "启动 review.py 失败：%s" % error, "payload": None,
                "command": command}
    log_path = os.path.join(run_dir, "fleetd-review.log")
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace", newline="\n") as handle:
            handle.write("$ %s\n\n" % " ".join(command))
            handle.write("--- stdout ---\n%s\n\n--- stderr ---\n%s\n" % (stdout, stderr))
    except OSError:
        log_path = None
    payload = _load_json(os.path.join(run_dir, "review.json"))
    return {
        "exitCode": exit_code,
        "runDir": run_dir,
        "payload": payload,
        "stdoutJson": _load_json_text(stdout),
        "stdout": stdout,
        "stderr": stderr,
        "logPath": log_path,
        "head": review_git_head(repo),
        "command": command,
    }


def _load_json_text(text):
    """review.py --json prints one JSON object on stdout; tolerate log noise around it."""
    text = (text or "").strip()
    if not text:
        return None
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def review_result_summary(result):
    """Flatten a review run into the fields `fleetd review` prints / writes."""
    payload = result.get("payload") if isinstance(result.get("payload"), dict) else {}
    stdout_json = result.get("stdoutJson") if isinstance(result.get("stdoutJson"), dict) else {}
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    findings = [item for item in payload.get("findings") or [] if isinstance(item, dict)]
    exit_code = int(result.get("exitCode") or 0)
    verdict = str(payload.get("recommendation") or "").strip()
    if not verdict:
        verdict = str(stdout_json.get("verdict") or "").strip()
    if not verdict:
        verdict = REVIEW_EXIT_LABELS.get(exit_code, "unknown")
    return {
        "exitCode": exit_code,
        "verdict": verdict,
        "blocking": sum(1 for item in findings if item.get("kind") == "defect"),
        "suggestions": sum(1 for item in findings if item.get("kind") == "suggestion"),
        "openQuestions": len(payload.get("open_questions") or []),
        "reviewed": str(stdout_json.get("reviewed") or ""),
        "head": str(target.get("head_sha") or result.get("head") or ""),
        "base": str(target.get("base_sha") or ""),
        "baseMode": str(payload.get("base_mode") or ""),
    }


def attach_task_evidence(task_id, paths):
    """Append evidence to an EXISTING card without changing its status.

    `fleetd review --task` must not invent a card for a typo and must not move a
    card's status; it only records the report dir. Returns (ok, message).
    """
    task_key = normalize_task_id(task_id)
    timeout = report_lock_timeout()
    with file_lock(state_lock_path(), timeout=timeout):
        raw = _read_state_bytes()
        state = _decode_state(raw)
        tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
        existing = None
        for item in tasks:
            if isinstance(item, dict) and str(item.get("id", "")).upper() == task_key:
                existing = item
                break
        if existing is None:
            return False, "%s 不在 state.json 中：不新建卡（review evidence 只附加到已有卡）" % task_key
        now_iso = iso_now()
        warnings = []
        task = dict(existing)
        try:
            task["evidence"] = merge_report_evidence(
                task.get("evidence") if isinstance(task.get("evidence"), list) else None,
                list(paths), now_iso, False, warnings)
        except ReportError as error:
            return False, str(error)
        task["updatedAt"] = now_iso
        new_tasks = [task if item is existing else item for item in tasks]
        state["tasks"] = new_tasks
        state["updatedAt"] = now_iso
        try:
            written = _write_state_atomic(state, guard_raw=raw)
        except OSError as error:
            return False, "写 state.json 失败：%s" % error
        if not written:
            return False, "state.json 在写入过程中被改写，evidence 未附上"
        remember_report_authority(task_key, now_iso, new_tasks, warnings, task)
        return True, "evidence 已附到 %s（%d 条%s）" % (
            task_key, len(task["evidence"]),
            "；" + "；".join(warnings) if warnings else "")


def command_review(args):
    """`fleetd review --repo <path> [--since SHA | --base auto] [--task T07] [--json]`.

    Exit code is review.py's own: 0 approve / 2 request_changes / 1,3 unverified.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    if not local_review_dir():
        _review_printerr(
            "review: no review.py configured; set FLEET_REVIEW_DIR or review.dir in "
            "~/.config/fleetcord/config.json (exit 3 = unverified)")
        return 3
    requested = os.path.abspath(os.path.expanduser(str(getattr(args, "repo", None) or ".")))
    repo, error = review_repo_root(requested)
    if repo is None:
        _review_printerr("review: %s 不是 git 仓库（%s）：未验证" % (requested, error))
        return 3
    key, key_source = review_api_key()
    if not key:
        _review_printerr(
            "review: review API key is empty (see review.api_key_env in config.json): "
            "no model was called, treated as unverified (exit 3)")
        return 3
    if args.since and args.base:
        _review_printerr("review: --since 与 --base 互斥，二选一")
        return 3

    head = review_git_head(repo)
    config = load_review_config()
    entry = match_review_config(config, repo)
    entry_name = str((entry or {}).get("name") or "") or None
    catch_all = entry_name == REVIEW_CATCH_ALL

    since, base, mode = None, None, ""
    if args.since:
        since, mode = str(args.since).strip(), "since"
    elif args.base:
        base = str(args.base).strip()
        mode = "base-auto" if base.lower() == "auto" else "base-explicit"
    else:
        cursor = read_review_cursor(repo)
        covered, artifact = local_review_coverage(repo, head) if head else (False, None)
        if head and cursor == head and covered:
            report_dir = (artifact or {}).get("dir")
            if args.task and report_dir:
                _ok, message = attach_task_evidence(args.task, [report_dir])
                print("review: %s" % message, file=sys.stderr, flush=True)
            payload = {
                "ok": True, "exitCode": 0, "verdict": "approve", "repo": repo,
                "head": head, "configEntry": entry_name, "catchAll": catch_all,
                "blocking": 0, "suggestions": 0, "reviewed": "",
                "reportDir": report_dir, "reviewJson": (artifact or {}).get("reviewJson"),
                "skipped": True,
                "message": "HEAD 已有 approve 产物（last-reviewed-head），本轮无新提交",
            }
            if getattr(args, "json", False):
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            else:
                print("review: HEAD %s 已有 approve 产物（last-reviewed-head），本轮无新提交；"
                      "需要复检请显式加 --base auto" % head[:8])
            return 0
        if cursor and head and cursor != head and _review_is_ancestor(repo, cursor, head):
            since, mode = cursor, "since-cursor"
        else:
            base, mode = "auto", "base-auto"

    print("review: repo=%s entry=%s mode=%s key=%s"
          % (repo, entry_name or "未登记", mode, key_source), flush=True)
    if catch_all:
        print("review: 警告：该仓库仅有兜底检查（git diff --check），建议在 %s 登记专属 prelint"
              % local_review_config_path(), flush=True)
    if mode == "since-cursor":
        print("review: 自动增量（上一轮 exit 0 的 head %s）；首轮请用 --base auto 全量" % since[:8],
              flush=True)

    result = run_local_review(repo, since=since, base=base,
                              timeout_min=getattr(args, "timeout_min", None))
    summary = review_result_summary(result)
    exit_code = summary["exitCode"]
    run_dir = result.get("runDir")
    verdict = summary["verdict"]
    cursor_written = None
    if exit_code == 0 and summary.get("head"):
        path, write_error = write_review_cursor(repo, summary["head"])
        cursor_written = path if path else ("写入失败：%s" % write_error)
    evidence_message = None
    if args.task and run_dir and os.path.isdir(run_dir):
        ok, message = attach_task_evidence(args.task, [run_dir])
        evidence_message = message
        print("review: %s" % message, file=sys.stderr, flush=True)

    report_dir = run_dir
    review_json = os.path.join(run_dir, "review.json") if run_dir else None
    report_md = os.path.join(run_dir, "review.md") if run_dir else None
    payload = {
        "ok": exit_code == 0,
        "exitCode": exit_code,
        "verdict": verdict,
        "repo": repo,
        "head": summary.get("head"),
        "base": summary.get("base"),
        "baseMode": summary.get("baseMode") or mode,
        "configEntry": entry_name,
        "catchAll": catch_all,
        "blocking": summary.get("blocking"),
        "suggestions": summary.get("suggestions"),
        "openQuestions": summary.get("openQuestions"),
        "reviewed": summary.get("reviewed"),
        "reportDir": report_dir,
        "reviewJson": review_json if review_json and os.path.isfile(review_json) else None,
        "report": report_md if report_md and os.path.isfile(report_md) else None,
        "reviewLog": result.get("logPath"),
        "lastReviewedHead": cursor_written,
        "task": normalize_task_id(args.task) if args.task else None,
        "evidence": evidence_message,
        "error": result.get("error"),
    }
    if exit_code != 0 and not payload["reviewJson"]:
        tail = "\n".join((result.get("stderr") or "").strip().splitlines()[-15:])
        if tail:
            payload["error"] = (payload.get("error") or "") + ("\n" if payload.get("error") else "") + tail
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print("review: exit=%d verdict=%s blocking=%s suggestions=%s reviewed=%s"
              % (exit_code, verdict, payload["blocking"], payload["suggestions"],
                 payload["reviewed"] or "?"))
        print("报告目录：%s" % (report_dir or "-"))
        if payload["reviewJson"]:
            print("review.json：%s" % payload["reviewJson"])
        elif payload.get("error"):
            print("未产出 review.json：%s" % payload["error"])
        if cursor_written:
            print("last-reviewed-head：%s" % cursor_written)
    return exit_code


# ---------------------------------------------------------------------------
# `fleetd watch`：看板常驻循环
#
# T179 removed the old `watch` entry point while the thin wrappers
# (`fleet_watch.py`, `mr_watch.py`) already forwarded to it. This command
# restores the contract by reusing the same pieces `inbox`/`threads` use:
#   * `fleet_adapters.gitlab.facts`  — read-only MR/branch facts
#   * `fleet_events.diff_facts`      — change-only events + persisted cursors
#   * the workspace registry         — which MRs/workers to watch
#   * `threads`/`inbox` helpers      — worker binding + terminal-card guards
# One process per FLEET_HOME (watch.lock), UTF-8 log in state\fleet_watch\watch.log.
# ---------------------------------------------------------------------------

WATCH_EVENTS_FILE = "events_state.json"
WATCH_PID_FILE = "watch.pid"
WATCH_LOG_FILE = "watch.log"
# T200: this used to be `WATCH_LOCK_FILE = "watch.lock"` here, which clobbered
# the parse-reports constant at the top of the file (also named WATCH_LOCK_FILE)
# because both are module-level assignments. Keep a distinct name so the two
# resident processes never share a lock file again.
FLEET_WATCH_LOCK_FILE = "watch.lock"
WATCH_INTERVAL_DEFAULT = 120.0


def watch_dir():
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch")


def watch_events_path():
    override = os.environ.get("FLEET_EVENTS_STATE")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(watch_dir(), WATCH_EVENTS_FILE)


def fleet_watch_lock_path():
    """`watch` 的持有者元数据文件：{"pid","startedAt","cmdline",...}。

    T200: 这里曾经叫 `watch_lock_path()`，与 parse-reports 那个同名函数互相覆盖，
    结果两个常驻进程共用 `state/fleet_watch/watch.lock` 这一个锁文件。parse-reports
    的 OS 字节锁一直压在 byte 0 上，`watch` 就永远拿到「another instance」。
    现在 parse-reports 用 `watch_lock_path()`（<FLEET_HOME>/watcher.lock），本函数
    只服务 `watch`，两者不再互踩。
    """
    return os.path.join(watch_dir(), FLEET_WATCH_LOCK_FILE)


def fleet_watch_guard_path():
    """`watch` 的真正单实例锁：OS 字节锁，进程退出/被杀即释放。

    陈旧锁的根因是「把普通文件当锁」：文件会留下来，OS 锁不会。这里把
    `watch.instance.lock` 作为唯一裁决者，`watch.lock` 只负责给人看（pid /
    startedAt / cmdline）。因此即使 `watch.lock` 里躺着死 pid，也不会挡启动。
    """
    return os.path.join(watch_dir(), "watch.instance.lock")


def fleet_watch_stop_path():
    """`watch` 自己的停机请求文件（parse-reports 仍用 <FLEET_HOME>/watcher.stop）。"""
    return os.path.join(watch_dir(), "watch.stop")


def watch_log_path():
    return os.path.join(watch_dir(), WATCH_LOG_FILE)


def watch_pid_path():
    return os.path.join(watch_dir(), WATCH_PID_FILE)


def _watch_log(line):
    """Append one UTF-8 line (BOM on a fresh file) to the watch log; never raise."""
    path = watch_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fresh = not os.path.exists(path) or os.path.getsize(path) == 0
        with open(path, "a", encoding="utf-8-sig" if fresh else "utf-8",
                  newline="\n") as handle:
            handle.write(str(line).rstrip("\n") + "\n")
            handle.flush()
    except OSError:
        pass


def _watch_cmdline():
    """This process's real command line (written into watch.lock for humans)."""
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetCommandLineW.restype = ctypes.c_wchar_p
            value = kernel32.GetCommandLineW()
            if value:
                return value
        except (OSError, AttributeError, ValueError):
            pass
    return " ".join([sys.executable] + list(sys.argv))


def _watch_pid_alive(pid):
    """True only when `pid` is a live process whose image is a Python interpreter.

    A recycled pid belonging to some other program must count as stale, otherwise
    a leftover lock could block the dashboard forever. Windows uses
    OpenProcess(QUERY_LIMITED_INFORMATION) + QueryFullProcessImageNameW through
    ctypes (os.kill(pid, 0) would TERMINATE the target on Windows).
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _watch_pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        image = os.path.realpath("/proc/%d/exe" % pid)
    except OSError:
        return True  # no /proc: the signal check above is all we have
    return os.path.basename(image).lower().startswith("python")


def _watch_pid_alive_windows(pid):
    """Live + python image check for Windows (no global process-table scan)."""
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:  # pragma: no cover - Windows always has ctypes
        return False
    process_query_limited_information = 0x1000
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            if code.value != still_active:
                return False  # process is gone (handle still open)
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer,
                                                       ctypes.byref(size)):
                return False
            image = os.path.basename(buffer.value).lower()
            return image.startswith("python") or image in ("py.exe", "pyw.exe")
        finally:
            kernel32.CloseHandle(handle)
    except OSError:  # pragma: no cover - ctypes call failure
        return False


def _watch_lock_payload(interval):
    """The three human fields (pid/startedAt/cmdline) plus context."""
    return {
        "pid": os.getpid(),
        "startedAt": _local_iso(),
        "cmdline": _watch_cmdline(),
        "interval": interval,
        "mode": "resident",
        "tool": "fleetd watch",
        "version": 1,
    }


def _read_watch_lock(path=None):
    """Read `watch.lock`; never raise. {} means "no lock file".

    Tolerates the transitional file whose byte 0 is still pinned by the previous
    `parse-reports` instance (it used this path as its OS lock): a full read
    fails, so retry from offset 1 and drop the foreign first byte.
    """
    path = path or fleet_watch_lock_path()
    raw = b""
    try:
        with open(path, "rb") as handle:
            try:
                raw = handle.read()
            except OSError:
                handle.seek(1)
                raw = b"\x00" + handle.read()
    except FileNotFoundError:
        return {}
    except OSError as error:
        return {"pid": None, "startedAt": None, "cmdline": None, "raw": "",
                "error": str(error)}
    text = raw.decode("utf-8", "replace").strip("\x00 \t\r\n")
    if text == "":
        return {}
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        brace = text.find("{")
        if brace >= 0:
            try:
                data = json.loads(text[brace:])
            except ValueError:
                data = None
    if isinstance(data, dict):
        try:
            pid = int(data.get("pid")) if data.get("pid") is not None else None
        except (TypeError, ValueError):
            pid = None
        return {"pid": pid, "startedAt": data.get("startedAt"),
                "cmdline": data.get("cmdline"), "raw": text}
    # Pre-T200 format written by file_lock: "<pid> <iso timestamp>".
    match = re.match(r"^(\d+)\s+(\S+)", text)
    if match:
        return {"pid": int(match.group(1)), "startedAt": match.group(2),
                "cmdline": None, "raw": text, "legacy": True}
    return {"pid": None, "startedAt": None, "cmdline": None, "raw": text}


def _write_watch_lock(path, payload):
    """Write the holder metadata; best-effort and never raise.

    When a legacy holder still pins byte 0 (see ``_read_watch_lock``) a plain
    write fails, so truncate and write from offset 1; the reader skips that byte.
    """
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
    data = text.encode("utf-8")
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        pass
    try:
        with open(path, "r+b") as handle:
            handle.truncate(0)
            handle.seek(1)  # byte 0 still belongs to the legacy holder
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        return False


def _remove_watch_lock(path, pid):
    """Drop our own metadata on exit; leave a foreign holder's file alone."""
    holder = _read_watch_lock(path)
    if holder and holder.get("pid") not in (None, pid):
        return
    try:
        os.unlink(path)
        return
    except FileNotFoundError:
        return
    except OSError:
        pass
    try:  # transitional pinned file: emptying it is enough to look unlocked
        with open(path, "r+b") as handle:
            handle.truncate(0)
    except OSError:
        pass


def _watch_cmdline_is_dashboard(cmdline):
    """Is this command line a `fleetd watch` instance (not parse-reports --watch)?"""
    tokens = str(cmdline or "").replace("\\", "/").split()
    if not any(token.endswith("fleetd.py") for token in tokens):
        return False
    if "parse-reports" in tokens:
        return False
    return "watch" in tokens


def _watch_lock_stale_reason(holder):
    """None when there is nothing stale; else a short reason for the log line."""
    if not holder:
        return None
    pid = holder.get("pid")
    if pid is None:
        return "pid=? unreadable lock metadata"
    if not _watch_pid_alive(pid):
        return "pid=%d not alive" % pid
    if _watch_cmdline_is_dashboard(holder.get("cmdline")):
        return None  # a genuine live watch: caller must refuse, not steal
    return "pid=%d alive but not a fleetd watch" % pid


def _watch_events_module():
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import fleet_events
    return fleet_events


def load_watch_events():
    path = watch_events_path()
    try:
        state = _watch_events_module().load_state(path)
    except Exception:  # noqa: BLE001 - a broken cursor file means "start a baseline"
        state = {"version": 1, "objects": {}}
    if not isinstance(state, dict):
        state = {"version": 1, "objects": {}}
    state.setdefault("objects", {})
    state.setdefault("workers", {})
    state.setdefault("deploys", {})
    return state, path


def save_watch_events(state, path):
    try:
        _watch_events_module().save_state(state, path)
    except Exception as exc:  # noqa: BLE001
        return str(exc)
    return None


def _watch_specs(cfg, extra_objects):
    """(spec, workspace) pairs: explicit --object first, else every registry MR."""
    specs = []
    for spec in extra_objects or []:
        if isinstance(spec, str) and spec.strip() != "":
            specs.append((spec.strip(), None))
    if specs:
        return specs
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        for mr in ws.get("mrs") or []:
            if isinstance(mr, dict) and mr.get("project") and mr.get("iid"):
                specs.append(("mr=%s!%s" % (mr["project"], mr["iid"]), ws))
    return specs


def _watch_fact_events(events_state, specs):
    """Diff GitLab facts into change events; adapter errors are data, not crashes.

    Returns (events, errors, facts_items) — `facts_items` is [(spec, workspace, facts)]
    so the review-missing pass can reuse the same GitLab read instead of asking twice.
    """
    events, errors, facts_items = [], [], []
    try:
        gitlab = _adapter()
        diff_facts = _watch_events_module().diff_facts
    except Exception as exc:  # noqa: BLE001
        return [], ["adapter unavailable: %s" % exc], []
    for spec, ws in specs:
        try:
            facts = gitlab.facts(spec, repo=(ws or {}).get("path"), with_trace=False)
        except Exception as exc:  # noqa: BLE001 - offline/auth failure is reported per object
            errors.append("%s: %s" % (spec, exc))
            continue
        if not isinstance(facts, dict):
            errors.append("%s: adapter returned %s" % (spec, type(facts).__name__))
            continue
        facts_items.append((spec, ws, facts))
        try:
            events.extend(diff_facts(events_state, facts))
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: diff failed: %s" % (spec, exc))
    return events, errors, facts_items


def _watch_last_activity(session_id):
    """Last event of a bound session: (ms, event_type); file mtime as a fallback."""
    try:
        path = find_session_file(session_id) if session_id else None
    except Exception:  # noqa: BLE001
        path = None
    if not path:
        return None
    events = tail_session_events(path) or []
    last_ms, last_type = None, "-"
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = event.get("time") or event.get("timestamp")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            if last_ms is None or int(stamp) >= last_ms:
                last_ms = int(stamp)
                last_type = str(event.get("type") or "-")
    if last_ms is None:
        try:
            last_ms = int(os.path.getmtime(path) * 1000)
        except OSError:
            return None
    return last_ms, last_type


def _watch_card_status(ws, cards, aliases):
    related = _workspace_cards(ws, cards, aliases)
    if not related:
        return "未绑定卡"
    return str(related[0].get("status") or "unknown")


def _watch_worker_events(events_state, cfg, cards, aliases, now, stale_minutes):
    """Silent-worker events with the T180 guards (unbound alias / terminal cards)."""
    events, unbound = [], []
    workers = events_state.setdefault("workers", {})
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        worker = str(ws.get("worker") or "").strip()
        name = str(ws.get("name") or ws.get("path") or "workspace")
        bound, issue = _worker_binding(worker, aliases)
        if not bound:
            unbound.append({"workspace": name, "worker": worker or None, "issue": issue})
            continue
        if _cards_all_terminal(_workspace_cards(ws, cards, aliases)):
            continue
        activity = _watch_last_activity(aliases.get(worker.lower()))
        if activity is None:
            continue
        last_ms, last_type = activity
        age = (now.timestamp() * 1000 - last_ms) / 60000.0
        if age < stale_minutes:
            workers[worker] = {"lastMs": last_ms, "seenAt": _local_iso(now)}
            continue
        previous = workers.get(worker) or {}
        if previous.get("lastMs") == last_ms:
            continue  # already reported for this idle epoch
        workers[worker] = {"lastMs": last_ms, "reportedAt": _local_iso(now),
                           "ageMinutes": round(age, 1)}
        try:
            event = _watch_events_module().worker_event(
                "worker:%s" % worker, worker, True, age, last_type,
                datetime.datetime.fromtimestamp(last_ms / 1000.0).strftime("%H:%M:%S"),
                _watch_card_status(ws, cards, aliases))
        except Exception:  # noqa: BLE001 - fall back to a plain event shape
            event = {"object": "worker:%s" % worker, "kind": "worker", "from": None,
                     "to": "stalled", "head": "-", "at": _local_iso(now),
                     "evidence": "%s %.0f 分钟无事件" % (worker, age)}
        if event:
            events.append(event)
    return events, unbound


def _watch_deploy_events(events_state, cfg, first_run):
    """A successful deploy job is one event, deduped by pipeline id."""
    events = []
    deploys = events_state.setdefault("deploys", {})
    baseline = first_run or not deploys  # first sighting builds the baseline
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        try:
            deploy = _deploy_facts(ws)
        except Exception:  # noqa: BLE001 - deploy probing is best-effort
            continue
        if not deploy or deploy.get("error"):
            continue
        key = "%s#%s" % (deploy.get("object"), deploy.get("pipeline"))
        if key in deploys:
            continue
        deploys[key] = {"at": _local_iso(), "url": deploy.get("url")}
        if baseline:
            continue  # baseline, not news
        events.append({
            "object": deploy.get("object") or "deploy:?",
            "kind": "deploy", "from": None, "to": "success", "head": "",
            "at": _local_iso(),
            "evidence": "部署流水线 %s 成功（%s）" % (
                deploy.get("pipeline"),
                "、".join("%s=%s" % (job.get("name"), job.get("status"))
                         for job in deploy.get("jobs") or [])),
        })
    return events


def _watch_review_missing_events(events_state, facts_items):
    """One `review-missing` event per MR head that has no local approve artifact.

    Coverage rule: `<git-common-dir>/local-review/*/review.json` with
    `target.head_sha == <MR head>` and `recommendation == approve`. A rejection
    (request_changes) does NOT count — an unapproved head stays unreviewed.
    Deduped by object+head so a resident watch does not re-nag every cycle.
    """
    events = []
    if not local_review_dir():
        return events
    seen = events_state.setdefault("reviewMissing", {})
    for spec, ws, facts in facts_items:
        if not isinstance(facts, dict) or facts.get("error"):
            continue
        # 本地 review 默认开启；仅当工作区显式设置 review_gate=false 时才跳过。
        if (ws or {}).get("review_gate", True) is False:
            continue
        repo = (ws or {}).get("path")
        head = str(facts.get("remote_head") or facts.get("local_head") or "").strip()
        key = str(facts.get("object") or spec)
        if not repo or not head:
            continue
        covered, artifact = local_review_coverage(repo, head)
        previous = seen.get(key) if isinstance(seen.get(key), dict) else {}
        if covered:
            seen[key] = {"head": head, "covered": True, "artifact": artifact.get("dir"),
                         "at": _local_iso()}
            continue
        if previous.get("head") == head and previous.get("covered") is False:
            continue
        seen[key] = {"head": head, "covered": False, "at": _local_iso()}
        events.append({
            "object": key, "kind": "review-missing", "from": None, "to": "unreviewed",
            "head": head[:8], "at": _local_iso(),
            "evidence": "该提交未经本地 review（%s 下没有 head %s 的 approve 产物）"
                        % (os.path.join(review_git_common_dir(repo), "local-review"), head[:8]),
        })
    return events


def _watch_notify(events, target, errors=None):
    errors = errors if errors is not None else []
    try:
        module = _watch_events_module()
        lines = [module.event_line(event) for event in events[:10]]
    except Exception:  # noqa: BLE001
        lines = [str(event) for event in events[:10]]
    if len(events) > 10:
        lines.append("… 还有 %d 条事件" % (len(events) - 10))
    text = "\n".join(lines)
    try:
        session_id = resolve_target(target, load_targets())
    except SystemExit as error:
        errors.append("notify target %r: %s" % (target, error))
        return None
    message_id = "fleet-watch-%d" % int(time.time() * 1000)
    try:
        enqueue_relay_notice(session_id, text, message_id,
                             {"source": "fleetd-watch", "kind": "watch-events"})
    except OSError as error:
        errors.append("notify %s not queued: %s" % (target, error))
        return None
    return {"sessionId": session_id, "messageId": message_id, "chars": len(text)}


def watch_cycle(args, cycle=1):
    """One read-only pass: facts -> events, guarded worker silence, deploy news."""
    now = _now_local()
    cfg = _workspaces_config()
    errors = []
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError) as exc:
        state = {}
        errors.append("state: %s" % exc)
    cards = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    aliases = _alias_table()
    stale_minutes = float(getattr(args, "stale_minutes", None) or cfg.get("stale_minutes") or 20)
    events_state, events_path = load_watch_events()
    first_run = not events_state.get("objects") and not events_state.get("workers")
    fact_events, fact_errors, facts_items = _watch_fact_events(
        events_state, _watch_specs(cfg, getattr(args, "object", None)))
    review_events = _watch_review_missing_events(events_state, facts_items)
    worker_events, unbound = _watch_worker_events(
        events_state, cfg, cards, aliases, now, stale_minutes)
    deploy_events = _watch_deploy_events(events_state, cfg, first_run)
    events = fact_events + review_events + worker_events + deploy_events
    errors.extend(fact_errors)
    save_error = save_watch_events(events_state, events_path)
    if save_error:
        errors.append("events state: %s" % save_error)
    notified = None
    if events and getattr(args, "notify", None) and not getattr(args, "dry_run", False):
        notified = _watch_notify(events, args.notify, errors)
    return {
        "ok": True,
        "cycle": cycle,
        "at": _local_iso(now),
        "workspaces": len(cfg.get("workspaces") or []),
        "facts": len(fact_events),
        "reviews": len(review_events),
        "workers": len(worker_events),
        "deploys": len(deploy_events),
        "events": events,
        "unboundWorkers": unbound,
        "errors": errors,
        "notified": notified,
        "eventsState": events_path,
    }


def _print_watch(payload, args):
    stamp = str(payload["at"])[11:19]
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2, default=str))
        return
    notified = payload.get("notified") or {}
    print("[%s] watch #%d workspaces=%d events=%d reviews=%d%s"
          % (stamp, payload["cycle"], payload["workspaces"], len(payload["events"]),
             payload.get("reviews", 0),
             (" notified=%s" % notified.get("messageId")) if notified else ""), flush=True)
    try:
        module = _watch_events_module()
        for event in payload["events"]:
            print("  " + module.event_line(event), flush=True)
    except Exception:  # noqa: BLE001
        for event in payload["events"]:
            print("  %s" % event, flush=True)
    for item in payload.get("unboundWorkers") or []:
        print("  · worker 未绑定：%s（%s）" % (item.get("workspace"), item.get("issue")))
    for error in payload.get("errors") or []:
        print("  warn: %s" % error, file=sys.stderr, flush=True)


def _watch_busy_holder():
    """Holder metadata from `watch.lock` (brief retry: the winner writes it late)."""
    holder = {}
    for _ in range(10):
        holder = _read_watch_lock()
        if holder.get("pid"):
            return holder
        time.sleep(0.15)
    return holder


def _watch_busy_message(holder):
    pid = holder.get("pid")
    started = holder.get("startedAt") or "?"
    cmdline = holder.get("cmdline") or holder.get("raw") or "?"
    return ("watch: 已有实例 pid=%s 正在运行（startedAt=%s, cmdline=%s），"
            "本次拒绝启动；如需重启先停掉它。"
            % (pid if pid else "?", started, cmdline))


def command_watch(args):
    """`fleetd watch [--once] [--interval N] [--json] [--notify lead]`."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    once = bool(getattr(args, "once", False))
    interval = max(5.0, float(getattr(args, "interval", WATCH_INTERVAL_DEFAULT)))
    if once:
        payload = watch_cycle(args, 1)
        _print_watch(payload, args)
        return 0
    # Single instance is enforced by an OS byte lock that dies with the process.
    # The file lock cannot go stale, so a leftover `watch.lock` (metadata only)
    # never blocks a start; the metadata is checked below and broken when dead.
    guard = file_lock(fleet_watch_guard_path(), timeout=1.0)
    try:
        guard.__enter__()
    except FleetdError:
        holder = _watch_busy_holder()
        message = _watch_busy_message(holder)
        print(message, file=sys.stderr, flush=True)
        _watch_log(message)
        return 3
    try:
        return _resident_watch(args, interval)
    finally:
        try:
            guard.__exit__(None, None, None)
        except OSError:
            pass


def _resident_watch(args, interval):
    os.makedirs(watch_dir(), exist_ok=True)
    # One-shot stop file: consume a leftover request before starting, otherwise a
    # new instance would exit on its first loop check and look successfully up
    # while running zero cycles (review P3).
    if os.path.exists(fleet_watch_stop_path()):
        try:
            os.unlink(fleet_watch_stop_path())
            _watch_log("removed stale watch.stop before start")
        except OSError:
            pass
    lock_path = fleet_watch_lock_path()
    # `watch.instance.lock` (OS guard) is the ONLY admission decision: reaching
    # here means no live watch holds it. `watch.lock`'s pid/cmdline is diagnosis
    # only and must never block a start (a recycled pid used to cause exit 3, and
    # legacy metadata has no cmdline so it cannot identify a pre-T200 instance).
    holder = _read_watch_lock(lock_path)
    pid = holder.get("pid")
    if pid:
        stale_reason = _watch_lock_stale_reason(holder)
        if stale_reason:
            line = "break stale lock (%s)" % stale_reason
            print("watch: " + line, flush=True)
            _watch_log(line)
            if holder.get("legacy"):
                hint = ("legacy watch.lock has no cmdline；若 pid 是 pre-T200 的旧 watch，"
                        "请先停掉它（新实例只认 %s）"
                        % os.path.basename(fleet_watch_guard_path()))
                print("watch: hint: " + hint, flush=True)
                _watch_log("hint: " + hint)
        else:
            warn = ("live-looking metadata pid=%s does not hold %s；按 guard 裁决接管。"
                    "若这是 pre-T200 的旧 watch，请先手动停掉它"
                    % (pid, os.path.basename(fleet_watch_guard_path())))
            print("watch: warning: " + warn, flush=True)
            _watch_log("warn: " + warn)
    if not _write_watch_lock(lock_path, _watch_lock_payload(interval)):
        _watch_log("warn: could not write watch.lock metadata at %s" % lock_path)
    pid_path = watch_pid_path()
    try:
        with open(pid_path, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass
    started = _local_iso()
    print("watch: pid=%d interval=%.1fs lock=%s log=%s stop=%s"
          % (os.getpid(), interval, lock_path, watch_log_path(),
             fleet_watch_stop_path()), flush=True)
    _watch_log("watch start pid=%d interval=%.1fs notify=%s at %s"
               % (os.getpid(), interval, getattr(args, "notify", None), started))
    cycle = 0
    try:
        while True:
            if os.path.exists(fleet_watch_stop_path()):
                print("watch: stop request seen", flush=True)
                try:
                    os.unlink(fleet_watch_stop_path())
                except OSError:
                    pass
                _watch_log("watch stop request consumed at %s" % _local_iso())
                break
            cycle += 1
            try:
                payload = watch_cycle(args, cycle)
            except (FleetdError, OSError) as error:
                # A resident dashboard must survive one bad cycle (state file
                # being rewritten, GitLab DNS blip, ...) — retry next interval.
                print("[%s] watch cycle error: %s (retrying)"
                      % (_local_iso()[11:19], error), file=sys.stderr, flush=True)
                _watch_log("[%s] cycle #%d error: %s (retrying)"
                           % (_local_iso()[11:19], cycle, error))
                time.sleep(max(5.0, interval))
                continue
            _print_watch(payload, args)
            _watch_log("[%s] cycle #%d events=%d workspaces=%d errors=%d"
                       % (str(payload["at"])[11:19], cycle, len(payload["events"]),
                          payload["workspaces"], len(payload["errors"])))
            time.sleep(max(5.0, interval))
    except KeyboardInterrupt:
        print("watch: stopped", flush=True)
    finally:
        _remove_watch_lock(lock_path, os.getpid())
        try:
            os.unlink(pid_path)
        except OSError:
            pass
        _watch_log("watch stop pid=%d cycles=%d at %s" % (os.getpid(), cycle, _local_iso()))
    return 0


def main():
    parser = argparse.ArgumentParser(description="Fleet sidecar CLI")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="one line per tracked conversation").set_defaults(func=command_status)
    send = sub.add_parser(
        "send",
        help="deliver a message: native DSH steer into the running turn, relay queue as fallback",
    )
    send.add_argument("target")
    send.add_argument("text", nargs=argparse.REMAINDER)
    send.add_argument(
        "--queue",
        action="store_true",
        help="skip steer and always use the legacy relay queue (delivered on the next turn)",
    )
    send.set_defaults(func=command_send)
    log = sub.add_parser("log", help="tail the relay log")
    log.add_argument("-n", "--lines", type=int, default=20)
    log.set_defaults(func=command_log)
    sub.add_parser("targets", help="print the alias table").set_defaults(func=command_targets)
    reg = sub.add_parser("register", help="register an existing session id under an alias")
    reg.add_argument("alias")
    reg.add_argument("session_id")
    reg.add_argument("--force", action="store_true", help="move the alias / rename an already registered session")
    reg.set_defaults(func=command_register)
    spawn = sub.add_parser(
        "spawn",
        help="create a new DSH session, register it under an alias, and deliver the first prompt",
    )
    spawn.add_argument("alias")
    spawn.add_argument("--cwd", required=True, help="working directory of the new session")
    spawn.add_argument("--title", required=True, help="session title shown in the GUI")
    spawn.add_argument("--prompt", help="first task prompt (use --prompt-file for long task books)")
    spawn.add_argument("--prompt-file", dest="prompt_file", help="read the first task prompt from this UTF-8 file")
    spawn.add_argument(
        "--reuse-session-id",
        dest="reuse_session_id",
        help="retry with the same reserved session id (create/prompt are idempotent for it)",
    )
    spawn.add_argument("--request-id", dest="request_id", help=argparse.SUPPRESS)
    spawn.add_argument(
        "--task",
        help="task id used by the injected report clause (default: derive from alias/title)",
    )
    spawn.add_argument(
        "--no-report-clause",
        dest="no_report_clause",
        action="store_true",
        help="do not prepend the mandatory `python tools/fleetd.py report ...` clause",
    )
    spawn.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for the host result (default 180)")
    spawn.add_argument(
        "--address-timeout",
        dest="address_timeout",
        type=float,
        default=60.0,
        help="seconds to wait until the session log becomes addressable (default 60)",
    )
    spawn.add_argument("--poll", type=float, default=0.3, help=argparse.SUPPRESS)
    spawn.add_argument("--force", action="store_true", help="move an existing alias / rename an already registered session")
    spawn.add_argument("--dry-run", dest="dry_run", action="store_true", help="print the request without writing the queue")
    spawn.add_argument("--json", action="store_true", help="machine-readable output")
    spawn.set_defaults(func=command_spawn)
    report = sub.add_parser(
        "report",
        help="upsert one task card from explicit fields (replaces the markdown report block)",
    )
    report.add_argument("--task", help="task id, e.g. T07 (normalized to upper case)")
    report.add_argument("--status", help="running/verifying/passed/failed/paused/rework/needs_decision (Chinese accepted)")
    report.add_argument("--acceptance", metavar="N/M", help="N passed of M total -> {passed:N, failed:M-N}")
    report.add_argument("--note", help="free-form note (<=2000 chars) stored on the card")
    report.add_argument("--evidence", action="append", metavar="PATH",
                        help="evidence path (repeatable, de-duplicated, max 20)")
    report.add_argument("--title", help="card title (a new card defaults to its id)")
    report.add_argument("--worker",
                        help="worker alias (targets.json) or session id; pass \"\" to unbind")
    report.add_argument("--round", dest="round_number", metavar="N", help="positive round number")
    report.add_argument("--reporter", help="reporting session id (default: state.commanderSessionId)")
    report.add_argument("--force", action="store_true",
                        help="allow reviving a terminal card (passed/failed/paused) into running/verifying")
    report.add_argument("--strict-evidence", dest="strict_evidence", action="store_true",
                        help="reject a missing --evidence path instead of warning")
    report.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="print the would-be task and diff without writing state.json")
    report.add_argument("--workspace", help="工作区路径或简称（卡片按工作区分组用）")
    report.add_argument("--waiting-on", dest="waiting_on", metavar="user|dev|prod|none",
                        help="在等谁：user 用户 / dev dev(beta) 环境 / prod 生产 / none 无（默认）")
    report.add_argument("--json", action="store_true", help="machine-readable output")
    report.add_argument("--object", action="append", metavar="KIND=VALUE",
                        help="bind an external object to the card: mr=<project>!<iid> | branch=<name> "
                             "| head=<sha> | worker=<alias> (repeatable)")
    report.add_argument("--owner", metavar="ALIAS",
                        help="alias that owns the next step (targets.json); the card contract requires it")
    report.add_argument("--next-action", dest="next_action", metavar="TEXT",
                        help="one line: what happens next / who moves (the card contract requires it)")
    report.add_argument("--strict", action="store_true",
                        help="refuse the write when the resulting card lacks owner or next_action")
    report.set_defaults(func=command_report)
    archive = sub.add_parser(
        "archive",
        help="archive one task card (or --restore it) without deleting it",
    )
    archive.add_argument("--task", required=True, help="task id, e.g. T07")
    archive.add_argument("--restore", action="store_true",
                         help="clear archivedAt and bring the card back to the default list")
    archive.add_argument("--json", action="store_true", help="machine-readable output")
    archive.set_defaults(func=command_archive)
    gc = sub.add_parser(
        "gc",
        help="lifecycle cleanup: archive passed cards older than the window (dry-run by default)",
    )
    gc_mode = gc.add_mutually_exclusive_group()
    gc_mode.add_argument("--dry-run", dest="dry_run", action="store_true",
                         help="list what would change without writing (default)")
    gc_mode.add_argument("--apply", action="store_true",
                         help="write the planned archivedAt marks under state.lock")
    gc.add_argument("--archive-hours", dest="archive_hours", type=float, metavar="H",
                    help="archive passed cards older than H hours (default 24 / FLEET_ARCHIVE_HOURS)")
    gc.add_argument("--task", action="append", metavar="T07",
                    help="only this task id (repeatable)")
    gc.add_argument("--now", metavar="ISO", help=argparse.SUPPRESS)
    gc.add_argument("--json", action="store_true", help="machine-readable output")
    gc.set_defaults(func=command_gc)
    sweep = sub.add_parser(
        "sweep",
        help="find cards whose bound worker ended a turn but is not accepted yet",
    )
    sweep.add_argument("--json", action="store_true", help="machine-readable output")
    sweep.add_argument("--apply", action="store_true",
                       help="mark the listed running cards verifying + note (never passed/failed)")
    sweep.add_argument("--task", action="append", metavar="T07",
                       help="only this task id (repeatable)")
    sweep.add_argument("--session", metavar="SESSION",
                       help="only cards bound to this worker session id")
    sweep.add_argument("--minutes", type=float, metavar="M",
                       help="silent-worker threshold in minutes (default 3 / FLEET_SWEEP_MINUTES)")
    sweep.add_argument("--strikes", type=int, metavar="N",
                       help="consecutive sightings before the auto nudge (default 2)")
    sweep.add_argument("--no-nudge", dest="nudge", action="store_false",
                       help="count strikes but do not nudge the worker/commander")
    sweep.set_defaults(func=command_sweep, nudge=True)
    patrol = sub.add_parser(
        "patrol",
        help="detect blocked/stalled workers and remind about unreported cards",
    )
    patrol.add_argument("--minutes", type=float,
                        help="unreported threshold in minutes (default FLEET_UNREPORTED_MINUTES or 10)")
    patrol.add_argument("--json", action="store_true", help="machine-readable output")
    patrol.add_argument("--task", action="append", metavar="T07",
                        help="only this task id (repeatable)")
    patrol.add_argument("--no-notify", dest="no_notify", action="store_true",
                        help="report only; do not queue block/reminder messages")
    patrol.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="detect only: no relay message, no ledger write (safe on production)")
    patrol.set_defaults(func=command_patrol)
    digest = sub.add_parser(
        "digest",
        help="list changes since the last digest (or --since) for the commander",
    )
    digest.add_argument("--since", metavar="ISO",
                        help="ISO-8601 timestamp (default: last digest run, else 24h ago)")
    digest.add_argument("--json", action="store_true", help="machine-readable output")
    digest.add_argument("--minutes", type=float,
                        help="stall threshold for the blocked section (default 10)")
    digest.add_argument("--task", action="append", metavar="T07",
                        help="only this task id (repeatable)")
    digest.set_defaults(func=command_digest)
    overview = sub.add_parser(
        "overview",
        help="工作区总览：每工作区一行（正在做什么/是否需要你/下一步）+ 跨工作区待办（≤800 字）",
    )
    overview.add_argument("--json", action="store_true", help="machine-readable output")
    overview.add_argument("--write", action="store_true",
                          help="overwrite state\\overview.md with the overview")
    overview.set_defaults(func=command_overview)
    # 兼容旧脚本：situation 已收敛为 overview（一行提示打到 stderr，不写盘）。
    situation = sub.add_parser("situation", help="deprecated alias of overview")
    situation.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    situation.add_argument("--write", action="store_true", help=argparse.SUPPRESS)
    situation.set_defaults(func=_command_situation_alias)
    next_command = sub.add_parser(
        "next",
        help="现在该做的 3 件事：就问用户 / 就派（不排队、不做依赖图）",
    )
    next_command.add_argument("--limit", type=int, default=NEXT_LIMIT,
                              metavar="N", help="how many rows (default %d)" % NEXT_LIMIT)
    next_command.add_argument("--json", action="store_true", help="machine-readable output")
    next_command.set_defaults(func=command_next)
    brief = sub.add_parser(
        "brief",
        help="接班简报（≤1200 字，可直接作为新总监工会话首条消息）",
    )
    brief.add_argument("--json", action="store_true", help="machine-readable output")
    brief.set_defaults(func=command_brief)
    parse = sub.add_parser(
        "parse-reports",
        help="scan session logs and upsert report blocks into state.json",
    )
    parse.add_argument("--watch", action="store_true", help="keep scanning every --interval seconds")
    parse.add_argument("--interval", type=float, default=3.0, help="watch interval in seconds (default 3)")
    parse.add_argument("--since", metavar="YYYY-MM-DD", help="scan logs modified since this local date (default today)")
    parse.add_argument("--all", action="store_true", help="scan every session log (ignores --since)")
    parse.add_argument("--full", action="store_true", help="re-read every session from byte 0 (ignore offsets)")
    parse.add_argument("--verbose", action="store_true", help="print per-file decompression warnings")
    parse.add_argument("--overwrite-reported", dest="overwrite_reported", action="store_true",
                       help="rollback switch: let legacy chat reports overwrite fleetd-report cards again")
    parse.add_argument("--no-patrol", dest="no_patrol", action="store_true",
                       help="watch mode: disable the block/unreported patrol pass")
    parse.add_argument("--patrol-interval", dest="patrol_interval", type=float, default=30.0,
                       help="watch mode: seconds between patrol passes (default 30)")
    parse.add_argument("--unreported-minutes", dest="unreported_minutes", type=float,
                       help="watch mode: unreported reminder threshold (default 10)")
    parse.add_argument("--no-gc", dest="no_gc", action="store_true",
                       help="watch mode: disable the periodic lifecycle pass (`fleetd gc --apply`)")
    parse.add_argument("--gc-interval", dest="gc_interval", type=float, default=300.0,
                       help="watch mode: seconds between lifecycle (gc) passes (default 300)")
    parse.set_defaults(func=command_parse_reports)

    inbox = sub.add_parser(
        "inbox",
        help="list items that need a human: review rework/verify, failed pipeline, silent worker, deploy awaiting acceptance",
    )
    inbox.add_argument("--json", action="store_true", help="machine-readable output")
    inbox.add_argument("--notify", nargs="?", const="lead", default=None,
                       help="send NEW items to this alias/session via fleetd send")
    inbox.add_argument("--dry-run", dest="dry_run", action="store_true", help="do not persist the seen list")
    inbox.set_defaults(func=command_inbox)
    threads = sub.add_parser(
        "threads",
        help="one line per workspace thread: the bound session's latest report + external facts (hint only)",
    )
    threads.add_argument("--json", action="store_true", help="machine-readable output")
    threads.set_defaults(func=command_threads)
    beat = sub.add_parser(
        "beat",
        help="worker heartbeat: passive scan (--once) or an active one-line progress note (--task/--note)",
    )
    beat.add_argument("--once", action="store_true",
                      help="scan every bound worker's session log into state/fleet_watch/beats.jsonl")
    beat.add_argument("--task", metavar="T07",
                      help="record an active beat for this card (writes lastBeatAt + the note)")
    beat.add_argument("--note", metavar="TEXT", help="one-line progress note (with --task)")
    beat.add_argument("--stale-seconds", dest="stale_seconds", type=float, metavar="N",
                      help="beat-stale threshold in seconds (default 300 / FLEET_BEAT_STALE_SECONDS)")
    beat.add_argument("--dead-seconds", dest="dead_seconds", type=float, metavar="N",
                      help="beat-dead threshold in seconds (default 900 / FLEET_BEAT_DEAD_SECONDS)")
    beat.add_argument("--no-notify", dest="no_notify", action="store_true",
                      help="scan/mark only: do not queue beat-stale/beat-dead messages for lead")
    beat.add_argument("--dry-run", dest="dry_run", action="store_true",
                      help="do not write beats.jsonl / beat-events.jsonl / alert state")
    beat.add_argument("--json", action="store_true", help="machine-readable output")
    beat.set_defaults(func=command_beat)
    interject = sub.add_parser(
        "interject",
        help="deliver one instruction into a running turn (DSH session/prompt mode=steer; degrades explicitly)",
    )
    interject.add_argument("target", help="alias or session id (T02 / worker-a / session-...)")
    interject.add_argument("text", nargs="+", help="one-line instruction to inject")
    interject.add_argument("--wait-seconds", dest="wait_seconds", type=float, default=8.0,
                           metavar="N", help="wait this long for the splice/response evidence (default 8)")
    interject.add_argument("--url", help=argparse.SUPPRESS)  # test/alternate DSH port
    interject.add_argument("--json", action="store_true", help="machine-readable output")
    interject.set_defaults(func=command_interject)
    ls = sub.add_parser(
        "ls",
        help="read-only card view grouped by workspace (default) or --flat; --all includes passed/paused",
    )
    ls_mode = ls.add_mutually_exclusive_group()
    ls_mode.add_argument("--by-workspace", dest="by_workspace", action="store_true",
                         default=True, help="group by workspace (default)")
    ls_mode.add_argument("--flat", dest="flat", action="store_true",
                         help="one line per card, no group headers")
    ls.add_argument("--all", action="store_true",
                    help="also show passed/paused/archived cards")
    ls.add_argument("--json", action="store_true", help="machine-readable output")
    ls.set_defaults(func=command_ls)
    review_cmd = sub.add_parser(
        "review",
        help="本地 review 门禁包装：调用配置的 review.py --prelint，退出码 0/2/1/3 原样透传",
    )
    review_cmd.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    review_cmd.add_argument("--since", metavar="SHA", help="只审该 commit 之后的增量（与 --base 互斥）")
    review_cmd.add_argument("--base", metavar="SHA|auto",
                            help="基线：auto=整 MR merge-base（首轮全量）；与 --since 互斥")
    review_cmd.add_argument("--task", metavar="T07",
                            help="把报告目录作为 evidence 附到这张已有卡（不改卡状态）")
    review_cmd.add_argument("--timeout-min", dest="timeout_min", type=float,
                            default=REVIEW_TIMEOUT_MIN_DEFAULT, metavar="N",
                            help="单次 review 超时分钟（默认 %d）" % int(REVIEW_TIMEOUT_MIN_DEFAULT))
    review_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    review_cmd.set_defaults(func=command_review)
    watch = sub.add_parser(
        "watch",
        help="board watcher: GitLab facts -> change events, worker silence (guarded), deploy news",
    )
    watch.add_argument("--once", action="store_true", help="run one cycle and exit")
    watch.add_argument("--interval", type=float, default=WATCH_INTERVAL_DEFAULT, metavar="N",
                       help="seconds between cycles in resident mode (default %d)"
                            % int(WATCH_INTERVAL_DEFAULT))
    watch.add_argument("--object", action="append", metavar="KIND=VALUE",
                       help="explicit object to watch, e.g. mr=<project>!<iid> (repeatable; "
                            "default: every MR in state\\fleet_watch\\targets.json)")
    watch.add_argument("--notify", nargs="?", const="lead", default=None, metavar="ALIAS",
                       help="wake this alias with the events (bare --notify means lead)")
    watch.add_argument("--dry-run", dest="dry_run", action="store_true",
                       help="do not queue notifications (event cursors are still updated)")
    watch.add_argument("--stale-minutes", dest="stale_minutes", type=float, metavar="M",
                       help="worker silence threshold (default: targets.json stale_minutes)")
    watch.add_argument("--json", action="store_true", help="machine-readable output")
    watch.set_defaults(func=command_watch)
    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 2
    reconcile_spawn_pending()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
