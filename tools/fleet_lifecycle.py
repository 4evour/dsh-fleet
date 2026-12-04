"""Fleet task views + the silent-worker net (T180, converged scope).

The operator rejected the five-state lifecycle machine. What is left is small:

  * `fleetd ls --by-workspace` — group cards by workspace (backend / frontend /
    Fleet itself / other), one line each: what is being done, whether it needs
    the operator, and the last activity time;
  * `fleetd archive` — archive or restore one card by id (`archive_done_today`
    remains an internal helper; there is no `--done-today` CLI flag);
  * `fleetd gc` — archive passed cards older than 24h (the only cleanup rule);
  * the silent-worker net: a worker whose turn ended is counted once per
    sweep/patrol pass; after 3 minutes and 2 consecutive sightings it is nudged
    and the lead is told.

No `stale` state, no required-field enforcement, no external-object probes:
cards stay writable and the sidebar only answers "what is running / what needs
me / what is done".

`ls` reads like a view: it never writes state. `gc` and `archive` are the only
writers, both under `state.lock` + atomic tmp+rename, and both only set/clear
`archivedAt` (never delete a card).

Exit codes for `fleetd gc`:
  0  nothing to archive (or --apply finished everything it planned)
  2  drift: the dry-run lists cards to archive, or --apply skipped some
  3  state.json / lock / IO failure
"""
import datetime
import json
import os
import re

ARCHIVE_HOURS_DEFAULT = 24.0
SWEEP_MINUTES_DEFAULT = 3.0
SWEEP_STRIKES_DEFAULT = 2
MAX_SILENCE_NUDGES = 5

GC_LOG_FILE = "gc-log.jsonl"
SILENCE_FILE = "silence.json"
SILENCE_NOTIFY_FILE = "silence-notify.jsonl"
SILENCE_LEDGER_TTL_SECONDS = 7 * 24 * 3600

# Workspace buckets, in the order the operator listed them.
WORKSPACE_BUCKETS = (
    ("backend", "后端服务", ("backend",)),
    ("frontend", "前端应用", ("frontend",)),
    ("fleet", "Fleet 自身", ("fleetcord",)),
    ("other", "其它", ()),
)
DONE_TODAY_LABEL = "今日完成"
ARCHIVED_LABEL = "归档"

# What the operator must personally move. Everything else does not need them.
NEEDS_YOU = {
    "verifying": "需要你 · 验收",
    "needs_decision": "需要你 · 拍板",
    "paused": "需要你 · 解冻",
    "blocked": "需要你 · 解阻",
    "failed": "需要你 · 看失败",
}
NOT_NEEDED = "不用"
CWD_RE = re.compile(r'Current working directory[：:]\s*"([^"]+)"')


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

def _env_number(name, default, minimum=0.0):
    raw = os.environ.get(name)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value:  # NaN
        return default
    return max(minimum, value)


def archive_hours(explicit=None):
    return _env_number("FLEET_ARCHIVE_HOURS", ARCHIVE_HOURS_DEFAULT) if explicit is None \
        else max(0.0, float(explicit))


def sweep_minutes(explicit=None):
    return _env_number("FLEET_SWEEP_MINUTES", SWEEP_MINUTES_DEFAULT) if explicit is None \
        else max(0.0, float(explicit))


def sweep_strikes(explicit=None):
    if explicit is not None:
        return max(1, int(explicit))
    return max(1, int(_env_number("FLEET_SWEEP_STRIKES", SWEEP_STRIKES_DEFAULT, minimum=1.0)))


def _iso_ms(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if not isinstance(value, str) or value.strip() == "":
        return None
    text = value.strip()
    try:
        stamp = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    return int(stamp.timestamp() * 1000)


def _updated_ms(task):
    for field in ("updatedAt", "reportedAt"):
        stamp = _iso_ms(task.get(field))
        if stamp is not None:
            return stamp
    return None


def _age_minutes(task, now_ms):
    stamp = _updated_ms(task)
    return None if stamp is None else (now_ms - stamp) / 60000.0


def _short(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _relative(ms, now_ms):
    if ms is None:
        return "未知"
    minutes = max(0, round((now_ms - ms) / 60000.0))
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return "%dm" % minutes
    if minutes < 60 * 24:
        return "%dh" % round(minutes / 60)
    return "%dd" % round(minutes / (60 * 24))


def _same_local_day(value, now):
    stamp = _iso_ms(value)
    if stamp is None:
        return False
    at = datetime.datetime.fromtimestamp(stamp / 1000.0)
    return (at.year, at.month, at.day) == (now.year, now.month, now.day)


# ---------------------------------------------------------------------------
# Workspace: card field first, then the session's own working directory
# ---------------------------------------------------------------------------

def _session_text_head(fd, path, limit=0):
    """Decompress a session log (optionally only its first `limit` bytes)."""
    try:
        with open(path, "rb") as handle:
            data = handle.read() if limit <= 0 else handle.read(limit)
    except OSError:
        return ""
    frames, _consumed, _error = fd._decompress_frames(data)
    return b"".join(frame[2] for frame in frames).decode("utf-8", "replace")


def session_cwd(fd, session_id, index=None):
    """The session's real working directory, read from its first system message."""
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None
    index = fd.session_file_index() if index is None else index
    path = index.get(fd.session_key(session_id))
    if path is None:
        return None
    text = _session_text_head(fd, path)
    if text == "":
        return None
    for line in text.splitlines():
        if "Current working directory" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        message = (event.get("data") or {}).get("message") or {}
        parts = message.get("content") or []
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict) or part.get("type") != "text":
                continue
            match = CWD_RE.search(str(part.get("text") or ""))
            if match is not None:
                return match.group(1).replace("\\\\", "\\")
    return None


def derive_workspace(fd, session_id, index=None):
    """Best-effort workspace for a card that has none (worker first, caller decides)."""
    return session_cwd(fd, session_id, index=index) or ""


def workspace_bucket(workspace):
    """Map one workspace path onto the operator's four buckets."""
    text = str(workspace or "").lower()
    for key, _label, needles in WORKSPACE_BUCKETS:
        if any(needle in text for needle in needles):
            return key
    return "other"


def bucket_label(key):
    for candidate, label, _needles in WORKSPACE_BUCKETS:
        if candidate == key:
            return label
    return "其它"


# ---------------------------------------------------------------------------
# The `ls` view
# ---------------------------------------------------------------------------

def card_doing(task):
    """One sentence: what this card is doing / what happens next."""
    for field in ("next_action", "note"):
        value = task.get(field)
        if isinstance(value, str):
            for line in value.splitlines():
                line = line.strip().lstrip("#-* ").strip()
                if line:
                    return _short(line, 64)
    return _short(task.get("title") or task.get("id") or "-", 64)


def card_needs_you(task):
    status = str(task.get("status") or "")
    return NEEDS_YOU.get(status, NOT_NEEDED)


def _card_view(task, workspace, now_ms):
    return {
        "taskId": str(task.get("id", "")).upper(),
        "title": task.get("title") or "",
        "status": str(task.get("status") or ""),
        "workspace": workspace or "",
        "bucket": workspace_bucket(workspace),
        "doing": card_doing(task),
        "needsYou": card_needs_you(task),
        "doesNeedYou": card_needs_you(task) != NOT_NEEDED,
        "owner": task.get("owner") or "",
        "lastActivityAt": task.get("lastActivityAt") or task.get("updatedAt") or task.get("reportedAt") or "",
        "age": _relative(_updated_ms(task), now_ms),
        "archivedAt": task.get("archivedAt") or "",
        "updatedAt": task.get("updatedAt") or "",
    }


def is_card_archived(task, hours, now):
    """Explicit archive mark, or a passed card older than the window."""
    if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
        return True
    if str(task.get("status") or "") != "passed":
        return False
    age = _age_minutes(task, int(now.timestamp() * 1000))
    return age is not None and age >= hours * 60.0


def build_workspace_view(fd, state, now=None, archive_hours_value=None, index=None,
                         derive=True, task_filter=None):
    """Group every card into backend / frontend / fleet / other + doneToday + archived."""
    now = now or datetime.datetime.now().astimezone()
    now_ms = int(now.timestamp() * 1000)
    hours = archive_hours(archive_hours_value)
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    groups = {key: [] for key, _label, _needles in WORKSPACE_BUCKETS}
    done_today = []
    archived = []
    cwd_cache = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        if is_card_archived(task, hours, now):
            archived.append(_card_view(task, task.get("workspace") or "", now_ms))
            continue
        if str(task.get("status") or "") == "passed" and _same_local_day(
                task.get("updatedAt") or task.get("reportedAt"), now):
            done_today.append(_card_view(task, task.get("workspace") or "", now_ms))
            continue
        workspace = task.get("workspace") if isinstance(task.get("workspace"), str) else ""
        if workspace.strip() == "" and derive:
            for session_id in (task.get("workerSessionId"), task.get("reporterSessionId")):
                if not isinstance(session_id, str) or session_id.strip() == "":
                    continue
                key = fd.session_key(session_id)
                if key not in cwd_cache:
                    cwd_cache[key] = derive_workspace(fd, session_id, index=index)
                workspace = cwd_cache[key]
                if workspace:
                    break
        groups[workspace_bucket(workspace)].append(_card_view(task, workspace, now_ms))
    for bucket in groups.values():
        bucket.sort(key=lambda item: item["updatedAt"], reverse=True)
    done_today.sort(key=lambda item: item["updatedAt"], reverse=True)
    archived.sort(key=lambda item: item["updatedAt"], reverse=True)
    ordered = []
    for key, label, _needles in WORKSPACE_BUCKETS:
        ordered.append({"key": key, "label": label, "cards": groups[key]})
    ordered.append({"key": "doneToday", "label": DONE_TODAY_LABEL, "cards": done_today})
    ordered.append({"key": "archived", "label": ARCHIVED_LABEL, "cards": archived})
    return {
        "generatedAt": now.isoformat(timespec="seconds"),
        "archiveHours": hours,
        "groups": ordered,
        "counts": {group["key"]: len(group["cards"]) for group in ordered},
    }


def print_workspace_view(payload, expand=False, limit=0):
    """Human view: working groups first, then the two folded buckets."""
    for group in payload["groups"]:
        cards = group["cards"]
        if group["key"] in ("doneToday", "archived"):
            if not cards:
                continue
            if expand:
                print("%s · %d 张（折叠组已展开）" % (group["label"], len(cards)))
                _print_cards(cards, limit)
            else:
                print("%s · %d 张（折叠；--all 展开）" % (group["label"], len(cards)))
            print()
            continue
        if not cards:
            continue
        print("%s (%d)" % (group["label"], len(cards)))
        _print_cards(cards, limit)
        print()
    counts = payload["counts"]
    working = sum(counts.get(key, 0) for key, _l, _n in WORKSPACE_BUCKETS)
    print("共 %d 张：进行中 %d · 今日完成 %d · 归档 %d（archive=%gh）"
          % (working + counts.get("doneToday", 0) + counts.get("archived", 0),
             working, counts.get("doneToday", 0), counts.get("archived", 0),
             payload["archiveHours"]))


def _print_cards(cards, limit=0):
    shown = cards if not limit else cards[:limit]
    for card in shown:
        print("  %-6s %-12s %-64s 最后 %s"
              % (card["taskId"], card["needsYou"], card["doing"], card["age"]))
    if limit and len(cards) > limit:
        print("  … 还有 %d 张（--limit 0 看全部）" % (len(cards) - limit))


def command_ls(fd, args):
    """`fleetd ls --by-workspace`: read-only grouped view. Exit 0 / 3 on state error."""
    for stream in (fd.sys.stdout, fd.sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        state = fd._decode_state(fd._read_state_bytes())
    except fd.FleetdError as error:
        print("ls: %s" % error, file=fd.sys.stderr)
        return 3
    except OSError as error:
        print("ls: state error: %s" % error, file=fd.sys.stderr)
        return 3
    payload = build_workspace_view(fd, state, archive_hours_value=getattr(args, "archive_hours", None))
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    print_workspace_view(payload, expand=bool(getattr(args, "all", False)),
                         limit=int(getattr(args, "limit", 0) or 0))
    return 0


# ---------------------------------------------------------------------------
# Archive: the >24h gc sweep (and the archive_done_today helper)
# ---------------------------------------------------------------------------

def _archive_entries(fd, state, entries, now_iso, lock_timeout=None, reason="gc"):
    """Set `archivedAt` on the given {taskId: expected updatedAt} map, under the lock."""
    if not entries:
        return {"archived": [], "skipped": [], "warnings": []}
    timeout = fd.report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    warnings = []
    with fd.file_lock(fd.state_lock_path(), timeout=timeout):
        for _attempt in range(1, fd.REPORT_WRITE_ATTEMPTS + 1):
            raw_before = fd._read_state_bytes()
            state = fd._decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            archived, skipped = [], []
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id", "")).upper()
                expected = entries.get(task_id)
                if expected is None:
                    continue
                if str(task.get("updatedAt") or "") != expected:
                    skipped.append({"taskId": task_id, "reason": "card changed since the scan"})
                    continue
                if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
                    skipped.append({"taskId": task_id, "reason": "already archived"})
                    continue
                task["archivedAt"] = now_iso
                task["archiveReason"] = reason
                fd._sync_archive_authority(task, tasks, now_iso, False, warnings)
                archived.append(task_id)
            if not archived:
                return {"archived": [], "skipped": skipped, "warnings": warnings}
            state["version"] = 2
            state["tasks"] = tasks
            state["updatedAt"] = now_iso
            if fd._write_state_atomic(state, guard_raw=raw_before):
                _append_gc_log(fd, [{"taskId": task_id, "action": "archive"} for task_id in archived],
                               now_iso)
                return {"archived": archived, "skipped": skipped, "warnings": warnings}
            warnings.append("state.json changed during archive; retried")
    raise fd.FleetdError("state.json kept changing; gave up after %d attempts"
                         % fd.REPORT_WRITE_ATTEMPTS)


def archive_done_today(fd, now=None, dry_run=False, lock_timeout=None):
    """Archive every `passed` card whose updatedAt is today (local date)."""
    now = now or datetime.datetime.now().astimezone()
    try:
        state = fd._decode_state(fd._read_state_bytes())
    except OSError as error:
        raise fd.FleetdError("cannot read state: %s" % error)
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    entries = {}
    ids = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if str(task.get("status") or "") != "passed":
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if not _same_local_day(task.get("updatedAt") or task.get("reportedAt"), now):
            continue
        task_id = str(task.get("id", "")).upper()
        entries[task_id] = str(task.get("updatedAt") or "")
        ids.append(task_id)
    if dry_run:
        return {"archived": [], "wouldArchive": ids, "skipped": [], "warnings": []}
    result = _archive_entries(fd, state, entries, fd.iso_now(), lock_timeout=lock_timeout,
                              reason="done-today")
    result["wouldArchive"] = ids
    return result


# ---------------------------------------------------------------------------
# `fleetd gc`: the only cleanup rule (passed older than the window)
# ---------------------------------------------------------------------------

def gc_log_path(fd):
    return os.path.join(fd.HOME, GC_LOG_FILE)


def _append_gc_log(fd, entries, now_iso=None):
    if not entries:
        return
    now_iso = now_iso or fd.iso_now()
    try:
        os.makedirs(fd.HOME, exist_ok=True)
        with open(gc_log_path(fd), "a", encoding="utf-8", newline="\n") as handle:
            for entry in entries:
                line = {"at": now_iso, "command": "gc", "apply": True}
                line.update({key: entry.get(key) for key in ("taskId", "action", "reason")})
                handle.write(json.dumps(line, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        pass  # the durable archivedAt marks already landed in state.json


def compute_archive_plan(fd, state, now=None, archive_hours_value=None, task_filter=None):
    """Cards that `gc` would archive: passed, older than the window, not archived."""
    now = now or datetime.datetime.now().astimezone()
    now_ms = int(now.timestamp() * 1000)
    hours = archive_hours(archive_hours_value)
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    plan = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        if str(task.get("status") or "") != "passed":
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        age = _age_minutes(task, now_ms)
        if age is None or age < hours * 60.0:
            continue
        plan.append({
            "taskId": task_id,
            "status": "passed",
            "ageMinutes": round(age, 1),
            "updatedAt": task.get("updatedAt") or "",
            "reason": "passed 超过归档窗口 %gh" % hours,
        })
    plan.sort(key=lambda item: item["taskId"])
    return plan, hours


def apply_archive_plan(fd, plan, now_iso=None, lock_timeout=None):
    entries = {entry["taskId"]: entry["updatedAt"] for entry in plan}
    result = _archive_entries(fd, None, entries, now_iso or fd.iso_now(), lock_timeout=lock_timeout)
    return {
        "archived": result["archived"],
        "skipped": result["skipped"],
        "warnings": result["warnings"],
    }


def gc_cycle(fd, apply=True, now=None):
    """One watch-loop pass; archive-only, idempotent."""
    state = fd._decode_state(fd._read_state_bytes())
    plan, hours = compute_archive_plan(fd, state, now=now)
    result = apply_archive_plan(fd, plan) if (apply and plan) else \
        {"archived": [], "skipped": [], "warnings": []}
    return {"plan": plan, "window": hours, "result": result}


def command_gc(fd, args):
    """`fleetd gc [--apply]`: dry-run by default; exit 0 clean, 2 drift, 3 error."""
    for stream in (fd.sys.stdout, fd.sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    apply = bool(getattr(args, "apply", False))
    task_filter = None
    if getattr(args, "task", None):
        try:
            task_filter = {fd.normalize_task_id(value) for value in args.task}
        except fd.ReportError as error:
            print("gc: %s" % error, file=fd.sys.stderr)
            return 1
    try:
        state = fd._decode_state(fd._read_state_bytes())
        plan, hours = compute_archive_plan(
            fd, state, archive_hours_value=getattr(args, "archive_hours", None),
            task_filter=task_filter)
        result = apply_archive_plan(fd, plan) if apply else \
            {"archived": [], "skipped": [], "warnings": []}
    except fd.FleetdError as error:
        print("gc: error: %s" % error, file=fd.sys.stderr)
        return 3
    except OSError as error:
        print("gc: state/lock error: %s" % error, file=fd.sys.stderr)
        return 3
    payload = {
        "ok": True,
        "generatedAt": fd.iso_now(),
        "dryRun": not apply,
        "apply": apply,
        "stateFile": fd.state_path(),
        "archiveHours": hours,
        "plan": plan,
        "archived": result["archived"],
        "skipped": result["skipped"],
        "warnings": result["warnings"],
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
    else:
        if apply:
            print("gc: 已归档 %d/%d 张（passed 超过 %gh）"
                  % (len(result["archived"]), len(plan), hours))
        else:
            print("gc: %d 张 passed 超过 %gh 可归档（dry-run，未写 state）"
                  % (len(plan), hours))
        for entry in plan:
            print("  %-6s %-8s 最后活动 %s  %s"
                  % (entry["taskId"], entry["status"],
                     _relative(_iso_ms(entry["updatedAt"]), int(datetime.datetime.now().timestamp() * 1000)),
                     entry["reason"]))
        for entry in result["skipped"]:
            print("  skipped %s: %s" % (entry.get("taskId"), entry.get("reason") or "?"))
        if not plan:
            print("  nothing to archive")
        elif not apply:
            print("  dry-run: 加 --apply 才写 state（先备份；gc 从不删卡）")
    for warning in result["warnings"]:
        print("  warn: %s" % warning, file=fd.sys.stderr)
    if apply:
        return 2 if (result["skipped"] or result["warnings"]) else 0
    return 2 if plan else 0


# ---------------------------------------------------------------------------
# Silent-worker net (sweep + patrol)
# ---------------------------------------------------------------------------

def silence_ledger_path(fd):
    return os.path.join(fd.HOME, SILENCE_FILE)


def silence_notify_path(fd):
    return os.path.join(fd.HOME, SILENCE_NOTIFY_FILE)


def alias_for_session(fd, session_id, targets=None):
    """Reverse lookup of targets.json; None when the session has no alias."""
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None
    targets = fd.load_targets() if targets is None else targets
    key = fd.session_key(session_id)
    matches = sorted(alias for alias, sid in targets.items()
                     if fd.session_key(sid) == key)
    return matches[0] if matches else None


def read_silence_ledger(fd):
    try:
        with open(silence_ledger_path(fd), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"version": 1, "observations": {}}
    if not isinstance(data, dict):
        return {"version": 1, "observations": {}}
    observations = data.get("observations")
    if not isinstance(observations, dict):
        observations = {}
    return {"version": 1, "observations": observations}


def write_silence_ledger(fd, data):
    os.makedirs(fd.HOME, exist_ok=True)
    tmp = silence_ledger_path(fd) + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, silence_ledger_path(fd))
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def silence_key(fd, entry):
    return "%s|r%s|%s" % (str(entry.get("taskId", "")).upper(),
                          int(entry.get("round") or 0),
                          fd.session_key(entry.get("workerSessionId") or ""))


def detect_silent_workers(fd, tasks, candidates, minutes=None, now=None, task_filter=None):
    """Candidates from `scan_worker_sessions` that are still unreported past `minutes`."""
    minutes = sweep_minutes(minutes)
    now = now or datetime.datetime.now().astimezone()
    now_ms = int(now.timestamp() * 1000)
    by_id = {}
    for task in tasks:
        if isinstance(task, dict):
            by_id[str(task.get("id", "")).upper()] = task
    items = []
    for candidate in candidates:
        task_id = str(candidate.get("taskId", "")).upper()
        task = by_id.get(task_id)
        if task is None or (isinstance(task.get("archivedAt"), str) and task["archivedAt"] != ""):
            continue
        if candidate.get("status") not in fd.SWEEP_MARK_STATUSES:
            continue
        if task_filter and task_id not in task_filter:
            continue
        stamp = _iso_ms(candidate.get("lastActivityAt"))
        if stamp is None:
            stamp = _iso_ms(candidate.get("lastActivityMs"))
        if stamp is None:
            continue
        age = (now_ms - stamp) / 60000.0
        if age < minutes:
            continue
        worker = candidate.get("workerSessionId") or ""
        items.append({
            "taskId": task_id,
            "title": candidate.get("title") or task.get("title") or "",
            "status": candidate.get("status"),
            "round": candidate.get("round") or 0,
            "workerSessionId": worker,
            "alias": alias_for_session(fd, worker),
            "owner": task.get("owner") or "",
            "lastActivityAt": candidate.get("lastActivityAt"),
            "ageMinutes": round(age, 1),
            "sessionPath": candidate.get("sessionPath"),
        })
    items.sort(key=lambda item: (item["ageMinutes"] * -1, item["taskId"]))
    return items


def silence_worker_text(item):
    return ("【Fleet 强制催办】%s 第%s轮：你的回合已结束约 %.0f 分钟但未上报卡片（连续 %d 次 sweep 命中）。"
            "请立刻执行 `python tools/fleetd.py report --task %s --status <状态> --acceptance N/M "
            "--owner <alias> --next-action \"<一句话>\"` 写卡，并一句话报 lead"
            "（`python tools/fleetd.py send lead \"<一句话>\"`）。"
            % (item.get("taskId"), item.get("round") or 0, float(item.get("ageMinutes") or 0),
               int(item.get("strikes") or 0), item.get("taskId")))


def silence_lead_text(item):
    who = item.get("alias") or (item.get("workerSessionId") or "")[:18] or "?"
    return ("【Fleet 告警】%s 未上报（%s 第%s轮，回合结束约 %.0f 分钟，连续 %d 次 sweep 命中；"
            "已自动催 worker 写卡）。"
            % (who, item.get("taskId"), item.get("round") or 0,
               float(item.get("ageMinutes") or 0), int(item.get("strikes") or 0)))


def _nudge_message_id(item):
    stamp = re.sub(r"[^0-9]", "", str(item.get("lastActivityAt") or ""))[:14] or "0"
    return "fleet-silence-%s-r%s-%s" % (str(item.get("taskId", "")).lower(),
                                        int(item.get("round") or 0), stamp)


def record_and_escalate_silence(fd, items, notify=True, strikes=None, now=None,
                                commander=None, warnings=None, record=True):
    """Count one observation per silent item; nudge on the Nth consecutive one.

    `record=False` is the `patrol --dry-run` path: report the same items but do
    not read or write silence.json, so a dry run cannot consume a strike.
    """
    strikes = sweep_strikes(strikes)
    now = now or datetime.datetime.now().astimezone()
    now_iso = now.isoformat(timespec="seconds")
    warnings = warnings if warnings is not None else []
    ledger = read_silence_ledger(fd) if record else {"observations": {}}
    observations = ledger["observations"]
    observed, waiting, nudged, skipped = [], [], [], []
    for item in items:
        key = silence_key(fd, item)
        entry = observations.get(key) if isinstance(observations.get(key), dict) else {}
        same_epoch = entry.get("lastActivityAt") == item.get("lastActivityAt")
        count = (int(entry.get("count") or 0) + 1 if same_epoch else 1) if record else 1
        entry.update({
            "taskId": item["taskId"],
            "round": int(item.get("round") or 0),
            "workerSessionId": item.get("workerSessionId") or "",
            "alias": item.get("alias"),
            "count": count,
            "lastActivityAt": item.get("lastActivityAt"),
            "lastSeenAt": now_iso,
            "firstSeenAt": entry.get("firstSeenAt") if same_epoch else now_iso,
            "ageMinutes": item.get("ageMinutes"),
        })
        observations[key] = entry
        item = dict(item, strikes=count)
        observed.append({"taskId": item["taskId"], "count": count, "needed": strikes,
                         "ageMinutes": item.get("ageMinutes"), "alias": item.get("alias")})
        if count < strikes:
            waiting.append(observed[-1])
            continue
        if not record:
            skipped.append(dict(observed[-1], reason="dry-run: not recorded"))
            continue
        if not notify:
            skipped.append(dict(observed[-1], reason="notify disabled"))
            continue
        if entry.get("nudgedActivityAt") == item.get("lastActivityAt"):
            skipped.append(dict(observed[-1], reason="already nudged for this turn-end"))
            continue
        if len(nudged) >= MAX_SILENCE_NUDGES:
            skipped.append(dict(observed[-1], reason="per-run nudge cap (%d) reached"
                                % MAX_SILENCE_NUDGES))
            continue
        message_id = _nudge_message_id(item)
        worker_session = item.get("workerSessionId") or ""
        if worker_session == "":
            skipped.append(dict(observed[-1], reason="no worker session to nudge"))
            continue
        try:
            fd.enqueue_relay_notice(worker_session, silence_worker_text(item), message_id, {
                "source": "fleet-silence",
                "kind": "silence-nudge",
                "taskId": item["taskId"],
                "round": int(item.get("round") or 0),
                "alias": item.get("alias"),
            })
        except OSError as error:
            warnings.append("worker nudge %s not queued: %s" % (item["taskId"], error))
            skipped.append(dict(observed[-1], reason="worker nudge failed: %s" % error))
            continue
        lead_id = None
        if isinstance(commander, str) and commander.strip() != "":
            lead_id = message_id + "-lead"
            try:
                fd.enqueue_relay_notice(commander, silence_lead_text(item), lead_id, {
                    "source": "fleet-silence",
                    "kind": "silence-lead",
                    "taskId": item["taskId"],
                    "round": int(item.get("round") or 0),
                    "alias": item.get("alias"),
                })
            except OSError as error:
                warnings.append("lead notice %s not queued: %s" % (item["taskId"], error))
                lead_id = None
        else:
            warnings.append("lead notice %s skipped: no commander session pinned" % item["taskId"])
        entry["nudgedAt"] = now_iso
        entry["nudgedActivityAt"] = item.get("lastActivityAt")
        entry["nudgeCount"] = int(entry.get("nudgeCount") or 0) + 1
        try:
            fd.append_notify_entry(silence_notify_path(fd), {
                "at": now_iso,
                "key": key,
                "taskId": item["taskId"],
                "round": int(item.get("round") or 0),
                "workerSessionId": worker_session,
                "alias": item.get("alias"),
                "messageId": message_id,
                "leadMessageId": lead_id,
                "state": "sent",
                "strikes": count,
            })
        except OSError:
            pass
        nudged.append(dict(observed[-1], messageId=message_id, leadMessageId=lead_id))
    if record:
        _prune_silence(observations, now)
        write_silence_ledger(fd, ledger)
    return {"strikes": strikes, "minutes": sweep_minutes(None),
            "observed": observed, "waiting": waiting, "nudged": nudged,
            "skipped": skipped, "warnings": warnings, "dryRun": not record}


def _prune_silence(observations, now):
    cutoff = now.timestamp() - SILENCE_LEDGER_TTL_SECONDS
    for key in list(observations):
        entry = observations.get(key)
        if not isinstance(entry, dict):
            observations.pop(key, None)
            continue
        stamp = _iso_ms(entry.get("lastSeenAt"))
        if stamp is not None and stamp / 1000.0 < cutoff:
            observations.pop(key, None)


def patrol_silence(fd, state, notify=True, now=None, minutes=None, warnings=None,
                   record=True):
    """Patrol-side pass: the same net sweep runs, so the watch loop enforces it."""
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    commander = state.get("commanderSessionId")
    candidates, _skipped, _stats = fd.scan_worker_sessions(tasks, commander=commander)
    items = detect_silent_workers(fd, tasks, candidates, minutes=minutes, now=now)
    result = record_and_escalate_silence(fd, items, notify=notify, now=now,
                                         commander=commander, warnings=warnings,
                                         record=record)
    result["silent"] = items
    return result


def print_silence(result, prefix="  "):
    """Human summary shared by `sweep` and `patrol`."""
    if not isinstance(result, dict):
        return
    silent = result.get("silent") or []
    nudged = result.get("nudged") or []
    if not silent and not nudged:
        return
    print("silent: %d worker(s) ended a turn >%gm ago without reporting (need %d consecutive sightings)"
          % (len(silent), sweep_minutes(None), int(result.get("strikes") or SWEEP_STRIKES_DEFAULT)))
    by_id = {item["taskId"]: item for item in silent}
    for entry in result.get("waiting") or []:
        item = by_id.get(entry["taskId"], {})
        print("%s%s 回合结束 %.0fm 未上报  sighting %d/%d（等待下一次确认）"
              % (prefix, entry["taskId"], float(item.get("ageMinutes") or 0),
                 int(entry.get("count") or 0), int(entry.get("needed") or 0)))
    for entry in result.get("nudged") or []:
        item = by_id.get(entry["taskId"], {})
        print("%s%s 已自动催办：worker=%s lead 已告知（第 %d 次命中，%.0fm 未上报）"
              % (prefix, entry["taskId"], item.get("alias") or item.get("workerSessionId", "")[:18] or "?",
                 int(entry.get("count") or 0), float(item.get("ageMinutes") or 0)))
    for entry in result.get("skipped") or []:
        print("%s%s 未催办：%s" % (prefix, entry["taskId"], entry.get("reason") or ""))
    for warning in result.get("warnings") or []:
        print("%swarn: %s" % (prefix, warning))
