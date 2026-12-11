#!/usr/bin/env python3
"""Session patrol: which worker sessions are silent, erroring, or done but unreported.

Reads DSH session logs (zstd jsonl) for every alias in the fleet target table and
prints one line per session. Read-only.

Classification (by last durable activity and turn errors):
  WORKING   last event < --silent-min minutes ago, no error turn at the end
  SILENT    silent >= --silent-min AND (the turn never ended, or the last reply
            is not a delivery summary) -> nobody knows what it is doing
  ERRORED   the most recent turn ended with an error (provider/route failure)
  BLOCKED   the most recent turn ended `blocked` (waiting on an answer/输入)
  DONE      silent >= --silent-min, turn ended cleanly, last reply IS a delivery
            summary (交付摘要/结论/验收/已交付…): finished, not stuck
  UNKNOWN   session file missing for a registered alias

DSH 实际写的 turn/end reason.kind 是 `completed` / `aborted` / `error` / `blocked`
（2026-12-11 在 53 份会话日志上实测：completed 313、aborted 8、error 41、
blocked 1）。旧版只认 `end`，于是「干净结束」永远判不出来、DONE 是死分支，
所有静默会话都被算成 SILENT。

Escalation (`--escalate`, and the tail of the normal report): one paste-ready line
per unhealthy session that belongs to an in-flight card:

  【需处理】<中文标题>（<alias>） · 静默 <N> 分 · 建议动作：<action>

Only cards in flight are escalated by default; `--escalate-all` widens it to every
alias in the table (useful when the table is small, noisy when it is not).

`--lead-boundary` appends the lead/commander self-execution check
(`tools/fleet_lead_boundary.py`): lead 只统帅不执行 is a behavior rule, so the
patrol has to *look for the violation*, not remind the model to behave.

Exit code: 0 all sessions alive or clean, 10 any SILENT/ERRORED/UNKNOWN, 2 cannot read state.
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import sys
import unicodedata
from datetime import datetime

try:
    import zstandard
except ImportError:  # pragma: no cover
    print("zstandard is required (pip install zstandard)", file=sys.stderr)
    sys.exit(2)

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
SESSIONS = os.path.join(HOME, ".dsh", "sessions")
TARGETS_CANDIDATES = [os.path.join(TOOLS_DIR, "targets.json"),
                      os.path.join(HOME, ".dsh", "dsh-fleet", "targets.json"),
                      os.path.join(TOOLS_DIR, "..", "state", "targets.json")]
STATE_CANDIDATES = [os.path.join(HOME, ".dsh", "dsh-fleet", "state.json"),
                    os.path.join(TOOLS_DIR, "..", "state", "state.json")]
FLEET_TOOLS = os.path.join(TOOLS_DIR, "fleetd.py")

# 卡片仍在一线时，它的 worker 才有「该出声」的义务；归档/终态卡片不催。
ACTIVE_STATUSES = {"running", "verifying", "needs_decision", "rework", "blocked", "paused"}
# 干净收尾的 turn/end 种类。`end` 是老格式，留着兼容旧日志。
CLEAN_TURN_ENDS = {"completed", "end"}
# 「最后一条是交付摘要」的判据。判错方向很重要：**把已交付判成待处理只是多看一眼，
# 把卡死判成已交付会让人一直不知道**，所以先看否定词、再看完成词。
DELIVERY_MARKERS = (
    "交付摘要", "交付完成", "已交付", "已上报", "已建卡", "已写卡", "已回报",
    "结论", "验收", "verdict", "acceptance", "summary", "已修复", "已改完",
)
DELIVERY_NEGATIONS = (
    "未落地", "未完成", "未通过", "未交付", "未开始", "还没", "无法", "卡住", "阻塞未解",
)

ACTION_BY_STATE = {
    "ERRORED": "重发上一条指令并确认 provider/路由（先看 last_error）",
    "BLOCKED": "会话停在 blocked（等回答/等输入）：回答后继续，或换人重新 spawn",
    "SILENT": "fleetd send 要一句进度；10 分钟无回应就换人/重启该会话",
    "UNKNOWN": "会话日志缺失：核对 alias 绑定的 session id，或重建会话",
}

# ---------------------------------------------------------------------------
# P1-5: provider 400 空转
#
# 会话看着还在，但每一轮 `turn/end` 都是同一条 provider 400（最典型的是
# `reasoning_content ... must be passed back`）。重发指令不会让它变好，继续等只是
# 烧时间；连续 2 轮同一类 400 就升级成「建议停止并重派」，并给一条可直接执行的
# `fleetd send` 命令（只打印，不自动执行）。
#
# 只对 400 参数类这样判：429/5xx 是暂时性的，重发有可能恢复，不应建议换人。
# ---------------------------------------------------------------------------
PROVIDER_ERROR_CLASSES = (
    ("429/rate_limit", ("429", "rate limit", "too many requests")),
    ("400/reasoning_content", ("reasoning_content",)),
    ("400/context_length", ("context length", "maximum context", "context window")),
    ("400/invalid_request", ("invalid request", "invalid_request", "bad request")),
    ("5xx/server", ("500", "502", "503", "504", "internal server error", "bad gateway")),
)


def classify_provider_error(message: str) -> str:
    """把 provider 错误归成稳定的一类；同一类才允许算「连续」。"""
    text = (message or "").strip().lower()
    if not text:
        return "unknown"
    for label, needles in PROVIDER_ERROR_CLASSES:
        if any(needle in text for needle in needles):
            return label
    if re.search(r"\b400\b", text):
        return "400/other"
    return "other"


def repeated_provider_error(turn_errors, threshold: int = 2):
    """最近连续 N 轮都是同一类 400 -> dict；否则 None。

    `turn_errors` 按时间顺序，`None` 表示该轮正常结束——中间成功过一轮就不算连续。
    """
    if not turn_errors or threshold < 1:
        return None
    last = turn_errors[-1]
    if not last:
        return None
    label = classify_provider_error(last)
    if not label.startswith("400/"):
        return None
    count = 0
    for message in reversed(turn_errors):
        if not message or classify_provider_error(message) != label:
            break
        count += 1
    if count < threshold:
        return None
    return {
        "class": label,
        "consecutive": count,
        "threshold": threshold,
        "message": last,
        "suggestion": "停止并重派",
    }


def provider_stop_command(row: dict) -> str:
    """可直接执行（但 patrol 不会执行）的停止/重派建议命令。"""
    provider = row.get("provider") or {}
    label = provider.get("class") or "400"
    return ('python tools\\fleetd.py send %s --queue '
            '"【停止并重派】provider 连续 %d 轮 %s；请停止当前轮，等 lead 重派新会话"'
            % (row["alias"], int(provider.get("consecutive") or 2), label))



def load_targets() -> dict:
    for cand in TARGETS_CANDIDATES:
        if os.path.isfile(cand):
            try:
                data = json.load(open(cand, encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except Exception:
                continue
    # fall back to fleetd's table
    try:
        import subprocess
        out = subprocess.run([sys.executable, FLEET_TOOLS, "targets"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
        table = {}
        for line in out.splitlines():
            parts = line.split()
            # 允许 status/targets 以后加列：前两列仍是 alias 与 session id。
            if len(parts) >= 2 and parts[1].startswith("session-"):
                table[parts[0]] = parts[1]
        return table
    except Exception:
        return {}


def load_card_titles() -> dict:
    """session id -> 卡片标题：把别名翻译成人看得懂的活。"""
    for cand in STATE_CANDIDATES:
        if not os.path.isfile(cand):
            continue
        try:
            state = json.load(open(cand, encoding="utf-8"))
        except Exception:
            continue
        titles = {}
        for task in (state.get("tasks") or []):
            if not isinstance(task, dict):
                continue
            session = str(task.get("workerSessionId") or "")
            title = str(task.get("title") or "").strip()
            if session and title:
                titles[session.replace("session-", "", 1)] = title
        return titles
    return {}


def load_active_sessions() -> set:
    """一线卡片绑定的 session id（不含归档）：只有这些会话值得升级。"""
    for cand in STATE_CANDIDATES:
        if not os.path.isfile(cand):
            continue
        try:
            state = json.load(open(cand, encoding="utf-8"))
        except Exception:
            continue
        active = set()
        for task in (state.get("tasks") or []):
            if not isinstance(task, dict) or task.get("archivedAt"):
                continue
            if str(task.get("status") or "") not in ACTIVE_STATUSES:
                continue
            session = str(task.get("workerSessionId") or "")
            if session:
                active.add(session.replace("session-", "", 1))
        return active
    return set()


def find_session_file(session_id: str) -> str | None:
    hits = glob.glob(os.path.join(SESSIONS, "**", session_id + "*", "session.v4.jsonl.zstd"), recursive=True)
    return hits[0] if hits else None


def is_delivery_summary(text: str) -> bool:
    haystack = (text or "").lower()
    if any(word.lower() in haystack for word in DELIVERY_NEGATIONS):
        return False
    return any(marker.lower() in haystack for marker in DELIVERY_MARKERS)


def inspect(path: str) -> dict:
    st = os.stat(path)
    data = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(open(path, "rb").read())).read().decode("utf-8", "replace")
    events = []
    for line in data.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # 尾部可能正在写入半行，跳过而不是整个巡检挂掉
    replies, errors, last_reply, last_error = 0, 0, "", ""
    title = ""
    cwd = ""
    last_turn_end = None
    last_turn_detail = ""
    last_kind = ""
    last_event_ms = None
    stamps = []
    # P1-5: 每轮一条（None=该轮正常结束，str=该轮 error 原文），用于判「连续同类 400」。
    turn_errors = []
    for e in events:
        kind = e.get("type")
        if kind:
            last_kind = kind
        stamp = e.get("time")
        if isinstance(stamp, (int, float)):
            last_event_ms = max(last_event_ms or 0, stamp)
            stamps.append(stamp)
        if kind == "assistant/message":
            text = "".join(c.get("text", "") for c in e["data"]["message"]["content"] if c.get("type") == "text").strip()
            if text:
                replies += 1
                last_reply = text
        elif kind == "session":
            # DSH 把 cwd 写在事件顶层（老样本也可能塞在 data 里），两种都认。
            cwd = str(e.get("cwd") or ((e.get("data") or {}).get("cwd")) or "").strip()
        elif kind == "session/title":
            candidate = str(((e.get("data") or {}).get("title")) or "").strip()
            if candidate:
                title = candidate
        elif kind == "turn/end":
            reason = (e.get("data") or {}).get("reason") or {}
            last_turn_end = reason.get("kind")
            nested = reason.get("reason")
            last_turn_detail = str((nested or {}).get("kind")) if isinstance(nested, dict) else ""
            if reason.get("kind") == "error":
                errors += 1
                last_error = str((reason.get("error") or {}).get("message"))[:160]
                turn_errors.append(last_error)
            else:
                turn_errors.append(None)
    # 静默按「最后一个事件的时间戳」算，比文件 mtime 更接近真实活动（复制/触碰不会骗人）。
    last_seen = (datetime.fromtimestamp(last_event_ms / 1000.0) if last_event_ms
                 else datetime.fromtimestamp(st.st_mtime))
    # 会话内最长空档：跳过 >1 天的间隔（多半是隔天续跑，不是本次卡死）。
    gap_min, gap_at = 0.0, ""
    stamps.sort()
    for index in range(1, len(stamps)):
        minutes = (stamps[index] - stamps[index - 1]) / 60000.0
        if minutes > gap_min and minutes <= 24 * 60:
            gap_min, gap_at = minutes, datetime.fromtimestamp(stamps[index] / 1000.0).strftime("%m-%d %H:%M")
    return {
        "mtime": last_seen,
        "events": len(events),
        "replies": replies,
        "errors": errors,
        "title": title,
        "cwd": cwd,
        "last_kind": last_kind,
        "last_turn_detail": last_turn_detail,
        "last_reply": last_reply[:180].replace("\n", " "),
        "last_turn_end": last_turn_end,
        "last_error": last_error.replace("\n", " "),
        "turn_errors": turn_errors[-20:],
        "gap_min": round(gap_min, 1),
        "gap_at": gap_at,
    }


def classify(info: dict, silent_min: float) -> tuple:
    """(state, silent_minutes)；DONE 与 SILENT 的分界线是「最后一句话是不是交付摘要」。"""
    silent = info.get("silent")
    kind = info["last_turn_end"]
    if kind == "error":
        return "ERRORED", silent
    if kind == "blocked":
        return "BLOCKED", silent
    if silent is not None and silent < silent_min:
        return "WORKING", silent
    if kind in CLEAN_TURN_ENDS and is_delivery_summary(info["last_reply"]):
        return "DONE", silent
    return "SILENT", silent


def display_title(alias: str, info: dict | None, card_titles: dict, session_id: str) -> str:
    """中文标题优先：卡片标题 > 会话日志里的 GUI 标题 > 别名兜底。"""
    key = str(session_id).replace("session-", "", 1)
    card = card_titles.get(key, "")
    if card:
        return card
    if info and info.get("title"):
        return info["title"]
    return "别名 %s（未命名）" % alias


# ---------------------------------------------------------------------------
# P2-3: 表格按「显示宽度」对齐
#
# `%-14s` 数的是码位，中文 alias/标题一个字占两列，表格会错位。这里用
# unicodedata.east_asian_width：W/F（东亚宽/全角）=2 列，组合字符=0 列，其余=1。
# ---------------------------------------------------------------------------
def display_width(text) -> int:
    width = 0
    for char in str(text):
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _fit_cell(text, width: int) -> str:
    """超过列宽时按显示宽度截断（加 …），否则长中文 alias 会把整张表顶歪。"""
    text = str(text)
    if width <= 0 or display_width(text) <= width:
        return text
    out, used = "", 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if used + char_width > width - 1:
            break
        out += char
        used += char_width
    return out + "…"


def _pad_cell(text, width: int, right: bool = False) -> str:
    text = str(text)
    space = " " * max(0, width - display_width(text))
    return space + text if right else text + space


def format_table_row(cells, widths, aligns) -> str:
    """widths 里的 0 表示最后一列不补空格（后面还要接自由文本）。"""
    parts = []
    for cell, width, align in zip(cells, widths, aligns):
        # 数字列右对齐、只 pad 不截断（截断会改变数值语义）；文本列超宽才截断。
        value = _pad_cell(cell, width, right=(align == "r")) if align == "r" \
            else _pad_cell(_fit_cell(cell, width), width)
        parts.append(value)
    return " ".join(parts).rstrip()


GAP_WIDTHS = (14, 8, 8, 12, 0)
GAP_ALIGNS = ("l", "l", "r", "l", "l")
SESSION_WIDTHS = (14, 8, 7, 6, 5)
SESSION_ALIGNS = ("l", "l", "r", "r", "r")


def format_gap_header() -> str:
    return format_table_row(["alias", "state", "max-gap", "at", "title"],
                            GAP_WIDTHS, GAP_ALIGNS)


def format_gap_row(row: dict) -> str:
    return format_table_row(
        [row["alias"], row["state"], "%7.1fm" % row["gap_min"], row["gap_at"],
         row["title"]],
        GAP_WIDTHS, GAP_ALIGNS)


def format_session_header() -> str:
    return format_table_row(["alias", "state", "silent", "events", "err"],
                            SESSION_WIDTHS, SESSION_ALIGNS) + "  last"


def format_session_row(row: dict) -> str:
    tail = row["last_error"] if row["state"] == "ERRORED" else row["last_reply"]
    head = format_table_row(
        [row["alias"], row["state"], "%6.1fm" % (row["silent_min"] or 0),
         str(row["events"]), str(row["errors"])],
        SESSION_WIDTHS, SESSION_ALIGNS)
    return "%s  %s" % (head, (tail or "-")[:90])


def format_title_line(row: dict) -> str:
    return "%s 标题：%s" % (_pad_cell("", SESSION_WIDTHS[0]), row["title"])


def escalation_line(row: dict) -> str:
    title = row["title"] or ("别名 %s（未命名）" % row["alias"])
    provider = row.get("provider")
    if provider:
        return ("【需处理】%s（%s） · provider 连续 %d 轮同一类 %s（%s） · "
                "建议停止并重派 · 建议命令：%s"
                % (title, row["alias"], int(provider.get("consecutive") or 0),
                   provider.get("class") or "400",
                   (provider.get("message") or "").replace("\n", " ")[:60],
                   provider_stop_command(row)))
    action = ACTION_BY_STATE.get(row["state"], "")
    if row["state"] == "UNKNOWN":
        return "【需处理】%s（%s） · 会话日志缺失 · 建议动作：%s" % (title, row["alias"], action)
    return ("【需处理】%s（%s） · 静默 %d 分 · 建议动作：%s"
            % (title, row["alias"], int(round(row["silent_min"] or 0)), action))


def lead_boundary_lines() -> list:
    """调用 tools/fleet_lead_boundary.py 的结果；模块不可用时返回一行提示，不阻断巡检。"""
    try:
        import fleet_lead_boundary
    except ImportError:
        return ["（lead 越界检测不可用：tools/fleet_lead_boundary.py 未就位）"]
    module_main = getattr(fleet_lead_boundary, "main", None)
    if module_main is None:
        return ["（lead 越界检测不可用：模块缺少 main）"]
    out = io.StringIO()
    saved, sys.stdout = sys.stdout, out
    try:
        module_main([])
    finally:
        sys.stdout = saved
    return [line for line in out.getvalue().splitlines() if line.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--silent-min", type=int, default=15,
                    help="超过这么多分钟没事件就算静默（默认 15）")
    ap.add_argument("--escalate-min", type=int, default=20,
                    help="超过这么多分钟才升级成【需处理】一行（默认 20）")
    ap.add_argument("--escalate", action="store_true",
                    help="只输出【需处理】行（可直接贴进汇报），不打印表格")
    ap.add_argument("--escalate-all", action="store_true",
                    help="不限定一线卡片：别名表里所有会话都参与升级")
    ap.add_argument("--lead-boundary", action="store_true",
                    help="追加 lead/commander 越界执行检测（tools/fleet_lead_boundary.py）")
    ap.add_argument("--gaps", action="store_true",
                    help="另开一张「会话内最长空档」表（证明/排查长时间静默用，退 0）")
    ap.add_argument("--provider-repeat", type=int, default=2, metavar="N",
                    help="同一会话连续 N 轮同类 provider 400 就建议停止并重派（默认 2）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", action="append", help="restrict to these aliases")
    args = ap.parse_args()

    targets = load_targets()
    if not targets:
        print("no target table readable", file=sys.stderr)
        return 2

    card_titles = load_card_titles()
    active = set() if args.escalate_all else load_active_sessions()
    now = datetime.now()
    rows, bad = [], 0
    for alias, session_id in targets.items():
        if args.only and alias not in args.only:
            continue
        path = find_session_file(session_id if isinstance(session_id, str) else str(session_id))
        info = inspect(path) if path else None
        if info is not None:
            # 静默分钟数放在 info 里，classify 用它区分「在跑」与「停了」。
            info["silent"] = (now - info["mtime"]).total_seconds() / 60.0
        state, silent = classify(info, args.silent_min) if info else ("UNKNOWN", None)
        provider = (repeated_provider_error(info.get("turn_errors") or [],
                                            args.provider_repeat)
                    if info else None)
        title = display_title(alias, info, card_titles, session_id)
        if state in ("SILENT", "ERRORED", "BLOCKED", "UNKNOWN"):
            bad += 1
        key = str(session_id).replace("session-", "", 1)
        in_flight = args.escalate_all or args.only or (key in active)
        needs = state in ("SILENT", "ERRORED", "BLOCKED", "UNKNOWN") and in_flight
        # BLOCKED/UNKNOWN 立刻要人；只有「静默」才等 escalate_min（避免刚收工就催）。
        # P1-5：连续同类 400 是「每轮都在失败」，等 20 分钟没有意义，立即升级。
        if (state in ("SILENT", "ERRORED") and silent is not None
                and silent < args.escalate_min and not provider):
            needs = False
        row = {
            "alias": alias, "session": session_id, "state": state, "title": title,
            "silent_min": None if silent is None else round(silent, 1),
            "events": info["events"] if info else 0,
            "replies": info["replies"] if info else 0,
            "errors": info["errors"] if info else 0,
            "last_kind": info["last_kind"] if info else "",
            "turnEnd": info["last_turn_end"] if info else "",
            "turnEndDetail": info["last_turn_detail"] if info else "",
            "last_reply": info["last_reply"] if info else "",
            "last_error": info["last_error"] if info else "",
            "cwd": info["cwd"] if info else "",
            "provider": provider,
            "gap_min": info["gap_min"] if info else None,
            "gap_at": info["gap_at"] if info else "",
            "inFlight": bool(in_flight), "escalate": bool(needs),
        }
        if needs:
            row["escalation"] = escalation_line(row)
        rows.append(row)

    order = {"ERRORED": 0, "BLOCKED": 1, "SILENT": 2, "UNKNOWN": 3}
    rows.sort(key=lambda r: (order.get(r["state"], 9), -(r["silent_min"] or 0)))
    escalations = [row["escalation"] for row in rows if row.get("escalate")]
    boundary = lead_boundary_lines() if args.lead_boundary else []

    if args.json:
        payload = {"silentMin": args.silent_min, "escalateMin": args.escalate_min,
                   "providerRepeat": args.provider_repeat,
                   "sessions": rows, "escalations": escalations}
        if args.lead_boundary:
            payload["leadBoundary"] = boundary
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.gaps:
        # 诊断视图：这份会话里最长的一段「没有任何事件」是多久、发生在哪。
        # 「20-30 分钟没进展」就是这一列；退出码不承担健康门禁（固定 0/2）。
        gap_rows = [row for row in rows if row.get("gap_min") is not None]
        gap_rows.sort(key=lambda row: -(row["gap_min"] or 0))
        print(format_gap_header())
        for row in gap_rows:
            if row["gap_min"] < 1:
                continue
            print(format_gap_row(row))
        return 0
    elif args.escalate:
        for line in escalations:
            print(line)
    else:
        print(format_session_header())
        for r in rows:
            print(format_session_row(r))
            print(format_title_line(r))
        if escalations:
            print("")
            print("需处理（可直接贴进汇报）：")
            for line in escalations:
                print(line)
        if boundary:
            print("")
            print("lead 边界检查：")
            for line in boundary:
                print(line)
    return 10 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
