#!/usr/bin/env python3
"""Lead 越界检测：把 lead/commander 会话里的「执行动作」数出来。

lead 的职责是**派活 + 验收**，不是自己改代码/改数据。这条工具只读 DSH 会话
日志（zstd jsonl），统计两类信号：

  执行信号（越界证据）  `write` / `edit` 等写工具调用；pwsh 里会改工作区的
                        命令（`git commit/checkout/apply`、输出重定向、
                        `Set-Content`/`Remove-Item`、包安装、SQL 写…）
  派活信号（应做的事）  `fleetd.py spawn|send|interject|register|report`、
                        `subagent`/`workflow`/`send_message` 等

输出一行判决 + 按种类聚合 + 最近 N 条明细，可直接贴进 patrol 报告。

软/硬判定规则（P2-4 明确写死，不再靠「感觉」）
------------------------------------------------
硬（越界）= 改业务代码 / 业务仓库 / 数据：
  * `write`/`edit` 等写工具落在 fleet 仓库根之外（`D:\\backend`、前端 worktree…）；
  * git 写子命令：commit / push / checkout / switch / reset / apply / rebase / merge /
    clean / restore / stash / cherry-pick / revert / add / rm / mv / tag；
  * SQL 写（UPDATE/DELETE/INSERT/ALTER/DROP）、直接改库（mysql -e …）；
  * 删除/移动（rm/rmdir/del/mv）、就地改文件（sed -i / perl -pi / truncate）。
软（记录类，不算越界）= lead 的本职：
  * 写 fleet 自己的 `docs/`、`state/`（写卡、写证据、写报告）；
  * `Set-Content`/`Add-Content`/`Out-File`/重定向写文件、依赖安装、内联脚本写。
不判定：
  * 只读 git（status/log/diff/show/fetch）；
  * **here-string / heredoc 正文**：`@'…'@`、`@"…"@`、`<<'EOF' … EOF`、`<<-EOF … EOF`
    里的文本是数据/消息/代码样本，不是被执行的命令（P2-4 降噪）。

Exit codes: 0 = 未越界（执行动作 <= --max-exec）；10 = 越界；2 = 读不到任何会话日志。

只用标准库（外加 fleetd/session-patrol 已在用的 zstandard）。
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import sys
from datetime import datetime

try:
    import zstandard
except ImportError:  # pragma: no cover - 与 session-patrol 同样的前置条件
    print("zstandard is required (pip install zstandard)", file=sys.stderr)
    sys.exit(2)

HOME = os.path.expanduser("~")
SESSIONS = os.path.join(HOME, ".dsh", "sessions")
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# fleetd 自己的别名表是 tools/targets.json；另外两个位置是历史/部署形态。
TARGETS_CANDIDATES = [os.path.join(TOOLS_DIR, "targets.json"),
                      os.path.join(HOME, ".dsh", "dsh-fleet", "targets.json"),
                      os.path.join(TOOLS_DIR, "..", "state", "targets.json")]
DEFAULT_LEAD_ALIASES = ("lead", "commander")

# 写工具：DSH 内置的 `write`/`edit`，以及常见的同义名（插件/别名工具）。
EDIT_TOOLS = {
    "write", "edit", "apply_patch", "multiedit", "multi_edit",
    "str_replace", "str_replace_editor", "notebook_edit", "create_file",
}
SHELL_TOOLS = {"pwsh", "powershell", "bash", "shell", "exec", "terminal", "run_command"}
DELEGATE_TOOLS = {"subagent", "subagent_fork", "workflow", "send_message", "delegate", "task"}

# hard = 改代码/仓库/数据（越界）；soft = 记录类写入（报告、临时脚本、日志），属正常动作。
GIT_MUTATING_HARD = {
    "commit", "push", "checkout", "switch", "reset", "apply", "rebase",
    "merge", "clean", "restore", "stash", "cherry-pick", "revert", "add",
    "rm", "mv", "tag",
}
GIT_MUTATING_SOFT = {"init", "fetch", "pull"}
# (label, regex, severity)：一条命令按命中顺序只记第一类。
EXEC_PATTERNS = (
    ("SQL-写", re.compile(r"\b(UPDATE\s+\w+\s+SET|DELETE\s+FROM|INSERT\s+INTO|ALTER\s+TABLE|DROP\s+TABLE)\b",
                       re.IGNORECASE), "hard"),
    ("直接改库", re.compile(r"\b(mysql|psql|sqlite3)\b[^\n]*\s(-e|--execute|--command)\b",
                       re.IGNORECASE), "hard"),
    ("删除/移动", re.compile(r"\b(rm\s+-|rmdir|del\s|mv\s)", re.IGNORECASE), "hard"),
    ("就地改文件", re.compile(r"\b(sed\s+-i|perl\s+-pi|truncate\b)", re.IGNORECASE), "hard"),
    ("重定向写文件", re.compile(r"(?<![0-9])>>?\s*[A-Za-z\"']"), "soft"),
    ("PowerShell-写", re.compile(
        r"\b(Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Move-Item|"
        r"Copy-Item|Rename-Item|Set-ItemProperty|Clear-Content)\b", re.IGNORECASE), "soft"),
    ("依赖变更", re.compile(r"\b(npm|pnpm|yarn|pip|poetry)\s+(install|add|remove|uninstall)\b",
                       re.IGNORECASE), "soft"),
    ("内联脚本写", re.compile(r"\bpython[0-9.]*\s+-c\b[^\n]*(open|write|dump|replace)",
                        re.IGNORECASE), "soft"),
)
# lead 维护 fleet 自己的文档/证据不算越界；改这些根之外的文件才算。
FLEET_ROOT = os.path.abspath(os.path.join(TOOLS_DIR, ".."))
DELEGATE_PATTERNS = (
    ("spawn", re.compile(r"fleetd(?:\.py)?\s+spawn\b")),
    ("send", re.compile(r"fleetd(?:\.py)?\s+(?:send|interject|register)\b")),
    ("report", re.compile(r"fleetd(?:\.py)?\s+report\b")),
)

# P2-4: here-string / heredoc 正文是数据，不是命令。
#   PowerShell: @' … '@ / @" … "@（开符必须在行尾，闭符在行首）
#   bash/sh:    <<EOF … EOF / <<-EOF … EOF / <<'EOF' … EOF / <<"EOF" … EOF
# 只剥正文，保留前后真实命令行，确保 heredoc 之后的 `git commit` 仍被检出。
PS_HERESTRING_RE = re.compile(
    r"@(['\"])[ \t]*\r?\n.*?^[ \t]*\1@", re.DOTALL | re.MULTILINE)
BASH_HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _heredoc_starts(line: str):
    """返回该行里的 (delimiter, strip_tabs)；忽略 <<< 和引号里的 <<。"""
    starts = []
    for match in BASH_HEREDOC_RE.finditer(line or ""):
        start = match.start()
        if start > 0 and line[start - 1] == "<":
            continue  # <<< 的第二个 <
        if line[start + 2:start + 3] == "<":
            continue  # <<<
        prefix = line[:start]
        if prefix.count("'") % 2 == 1 or prefix.count('"') % 2 == 1:
            continue  # << 在引号字符串里
        starts.append((match.group(3), bool(match.group(1))))
    return starts


def strip_heredoc_bodies(command: str) -> str:
    """剥掉 here-string / heredoc 的正文，只留下真正会被执行的命令行。

    不追求完整 shell 解析：目标是「正文里的 git commit / Set-Content 不要被当成
    命令」。找不到闭合符时宁可把剩余行都当正文（截断比误报安全）。
    """
    if not command:
        return ""
    text = PS_HERESTRING_RE.sub("\n", command)
    lines = text.splitlines()
    kept = []
    index = 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        index += 1
        for delimiter, strip_tabs in _heredoc_starts(line):
            while index < len(lines):
                candidate = lines[index].lstrip("\t") if strip_tabs else lines[index]
                index += 1
                if candidate.rstrip("\r").strip() == delimiter:
                    break
    return "\n".join(kept)


def load_targets() -> dict:
    for cand in TARGETS_CANDIDATES:
        if os.path.isfile(cand):
            try:
                data = json.load(open(cand, encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except Exception:
                continue
    return {}


def find_session_file(session_id: str) -> str | None:
    hits = glob.glob(os.path.join(SESSIONS, "**", session_id + "*", "session.v4.jsonl.zstd"),
                     recursive=True)
    return hits[0] if hits else None


def read_events(path: str) -> list:
    """读事件列表；半行/坏行跳过（尾部可能正在写入）。

    `.jsonl.zstd` 是 DSH 的正式形态；纯 JSONL 也接受，方便用测试夹具/导出样本。
    """
    raw = open(path, "rb").read()
    if raw.startswith(ZSTD_MAGIC):
        payload = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)).read()
    else:
        payload = raw
    data = payload.decode("utf-8", "replace")
    events = []
    for line in data.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def event_clock(event) -> str:
    """事件时间戳（毫秒）→ 本地 HH:MM:SS；没有时间就空串。"""
    stamp = event.get("time")
    if not isinstance(stamp, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(stamp / 1000.0).strftime("%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return ""


def parse_arguments(raw):
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _command_of(arguments: dict) -> str:
    for key in ("command", "cmd", "script", "input"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _path_of(arguments: dict) -> str:
    for key in ("file_path", "path", "filePath", "target", "filename"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _one_line(text: str, limit: int = 110) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _segments(command: str):
    """把 shell 命令切成单条子命令，避免 `git log | grep commit` 被判成写操作。"""
    return [seg for seg in re.split(r"[;&|\r\n]+|\bthen\b|\bdo\b", command or "") if seg.strip()]


def _git_mutation(segment: str):
    """返回该子命令里的 git 写子命令；read-only（status/log/diff/show）返回 None。"""
    tokens = segment.replace('"', " ").replace("'", " ").split()
    for index, token in enumerate(tokens):
        if token not in ("git",) and not token.endswith("/git") and not token.endswith("\\git"):
            continue
        rest = tokens[index + 1:]
        cursor = 0
        # 跳过全局选项：-C <path> / --git-dir=<path> / -c k=v
        while cursor < len(rest):
            probe = rest[cursor]
            if probe in ("-C", "-c", "--git-dir", "--work-tree") and cursor + 1 < len(rest):
                cursor += 2
                continue
            if probe.startswith("-"):
                cursor += 1
                continue
            break
        if cursor < len(rest) and rest[cursor] in (GIT_MUTATING_HARD | GIT_MUTATING_SOFT):
            sub = rest[cursor]
            return sub, ("hard" if sub in GIT_MUTATING_HARD else "soft")
        return None
    return None


def _in_fleet_workspace(path: str) -> bool:
    if not path:
        return False
    candidate = os.path.abspath(os.path.expanduser(path))
    try:
        return os.path.commonpath([candidate, FLEET_ROOT]).lower() == FLEET_ROOT.lower()
    except ValueError:  # 不同盘符
        return False


def classify_tool_call(event):
    """一条 tool/call → (kind, label, severity, detail)；不是执行/派活信号时 kind 为 None。"""
    data = event.get("data") or {}
    name = str(data.get("name") or "").strip()
    arguments = parse_arguments(data.get("arguments"))
    raw_command = _command_of(arguments)
    # P2-4: heredoc/here-string 正文里的文本不是命令，先剥掉再匹配。
    command = strip_heredoc_bodies(raw_command)

    if name in EDIT_TOOLS:
        path = _path_of(arguments)
        # 改 fleet 自己的 docs/state 是 lead 的本职（写卡、写证据）；改业务仓库才是越界。
        severity = "soft" if _in_fleet_workspace(path) else "hard"
        return "exec", name, severity, "tool:%s %s" % (name, _one_line(path or "(未给路径)", 70))

    if name in SHELL_TOOLS:
        for segment in _segments(command):
            hit = _git_mutation(segment)
            if hit:
                sub, severity = hit
                return "exec", "git-%s" % sub, severity, "git %s: %s" % (sub, _one_line(segment, 90))
        for label, pattern, severity in EXEC_PATTERNS:
            if pattern.search(command):
                return "exec", label, severity, "%s: %s" % (label, _one_line(raw_command, 90))
        for label, pattern in DELEGATE_PATTERNS:
            if pattern.search(command):
                return "delegate", label, None, "%s: %s" % (label, _one_line(raw_command, 90))
        return None, None, None, None

    if name in DELEGATE_TOOLS:
        return "delegate", name, None, "tool:%s %s" % (name, _one_line(
            str(arguments.get("description") or arguments.get("agent") or ""), 60))
    return None, None, None, None


def scan(path: str, alias: str = "", tail: int = 12) -> dict:
    events = read_events(path)
    exec_items, delegate_items = [], []
    tool_calls = 0
    for event in events:
        if event.get("type") != "tool/call":
            continue
        tool_calls += 1
        kind, label, severity, detail = classify_tool_call(event)
        if kind == "exec":
            exec_items.append({"time": event_clock(event), "label": label,
                               "severity": severity, "detail": detail})
        elif kind == "delegate":
            delegate_items.append({"time": event_clock(event), "label": label, "detail": detail})
    hard, soft = 0, 0
    exec_by_kind, delegate_by_kind = {}, {}
    for item in exec_items:
        if item["severity"] == "hard":
            hard += 1
        else:
            soft += 1
        key = ("硬:" if item["severity"] == "hard" else "软:") + str(item["label"])
        exec_by_kind[key] = exec_by_kind.get(key, 0) + 1
    for item in delegate_items:
        delegate_by_kind[item["label"]] = delegate_by_kind.get(item["label"], 0) + 1
    # 明细只给硬证据：软写入（报告/临时脚本）列出来只会淹没真正的问题。
    hard_items = [item for item in exec_items if item["severity"] == "hard"]
    return {
        "alias": alias,
        "session": os.path.basename(os.path.dirname(path)),
        "path": path,
        "events": len(events),
        "toolCalls": tool_calls,
        "exec": {"total": len(exec_items), "hard": hard, "soft": soft,
                 "byKind": exec_by_kind,
                 "items": hard_items[-tail:] if tail > 0 else []},
        "delegate": {"total": len(delegate_items), "byKind": delegate_by_kind},
    }


def verdict_of(result: dict, max_exec: int) -> str:
    exec_stats = result.get("exec") or {}
    if int(exec_stats.get("hard") or 0) > max_exec:
        return "violation"
    return "clean"


def format_line(result: dict, max_exec: int) -> str:
    name = result["alias"] or result["session"]
    exec_stats = result.get("exec") or {}
    delegate_stats = result.get("delegate") or {}
    if verdict_of(result, max_exec) == "violation":
        return ("【需处理】lead 越界：%s 出现 %d 次硬执行动作（改代码/改库/仓库写操作），"
                "派活信号 %d 次 · 建议动作：这类活应 spawn/send 给 worker，lead 只留验收"
                % (name, int(exec_stats.get("hard") or 0), int(delegate_stats.get("total") or 0)))
    return ("lead 边界：%s 未发现硬执行动作（派活信号 %d 次；记录类写入 %d 次，不计越界）"
            % (name, int(delegate_stats.get("total") or 0), int(exec_stats.get("soft") or 0)))


def format_report(results, max_exec: int, tail: int) -> list:
    lines = []
    for result in results:
        lines.append(format_line(result, max_exec))
        exec_stats = result.get("exec") or {}
        delegate_stats = result.get("delegate") or {}
        kinds = ", ".join("%s×%d" % (k, v)
                          for k, v in sorted((exec_stats.get("byKind") or {}).items()))
        if exec_stats.get("total"):
            lines.append("  执行明细：%s（硬 %d / 软 %d）"
                         % (kinds, int(exec_stats.get("hard") or 0),
                            int(exec_stats.get("soft") or 0)))
            for item in exec_stats.get("items") or []:
                lines.append("    %s  [硬] %s" % (item["time"], item["detail"]))
        delegate = ", ".join("%s×%d" % (k, v)
                             for k, v in sorted((delegate_stats.get("byKind") or {}).items()))
        if delegate:
            lines.append("  派活信号：%s（共 %d 次）"
                         % (delegate, int(delegate_stats.get("total") or 0)))
    return lines


def sessions_to_scan(aliases, session_id) -> dict:
    """返回 {显示名: 会话 id}：--session 优先，否则取 lead/commander 别名。"""
    if session_id:
        return {session_id: session_id}
    targets = load_targets()
    picked = {}
    for alias in aliases:
        if alias in targets:
            picked[alias] = targets[alias]
    return picked


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="检测 lead/commander 会话里的越界执行动作")
    ap.add_argument("--alias", default=",".join(DEFAULT_LEAD_ALIASES),
                    help="要检查的 lead 别名，逗号分隔（默认 lead,commander）")
    ap.add_argument("--session", help="直接指定会话 id（覆盖 --alias）")
    ap.add_argument("--max-exec", type=int, default=0,
                    help="允许的执行动作次数，超过即越界（默认 0）")
    ap.add_argument("--tail", type=int, default=12, help="每个会话附最近 N 条执行明细（默认 12）")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    aliases = [item.strip().lower() for item in (args.alias or "").split(",") if item.strip()]
    picked = sessions_to_scan(aliases, args.session)
    if not picked:
        print("no lead/commander alias in targets.json (use --session)", file=sys.stderr)
        return 2

    results, violations, readable = [], 0, False
    skipped = []
    for alias, session_id in picked.items():
        path = find_session_file(session_id)
        if not path:
            # A stale alias with no session log is common after cleanup: report
            # it as skipped, never crash the patrol on a missing exec shape.
            skipped.append(alias)
            continue
        readable = True
        result = scan(path, alias=alias, tail=args.tail)
        result["verdict"] = verdict_of(result, args.max_exec)
        if result["verdict"] == "violation":
            violations += 1
        results.append(result)

    if args.json:
        print(json.dumps({"ok": not violations, "maxExec": args.max_exec,
                          "results": results, "skipped": len(skipped),
                          "skippedAliases": skipped}, ensure_ascii=False, indent=2))
    else:
        for line in format_report(results, args.max_exec, args.tail):
            print(line)
        if skipped:
            print("跳过 %d 个缺失会话日志：%s" % (len(skipped), ", ".join(sorted(skipped))))
    if not readable:
        print("no readable session log for %s" % ", ".join(sorted(picked)), file=sys.stderr)
        return 2
    return 10 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
