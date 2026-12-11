#!/usr/bin/env python3
"""mr-lint: check a GitLab merge request description for the things reviewers
keep having to ask for — an Issue link, a "what changed" section, and a
verification section with a real command or result.

Usage:
    python tools\\mr-lint.py --project 2160 --iid 571
    python tools\\mr-lint.py --project fofa/core/frontend/fofa-frontend-v5 --iid 571
    python tools\\mr-lint.py --url https://git.gobies.org/fofa/core/frontend/fofa-frontend-v5/-/merge_requests/571
    python tools\\mr-lint.py --project 784 --iid 1275 --json

Checks (each prints pass/fail plus the sentence that decided it):
    must  issue-link      Relates to / Closes / Fixes + #<n>, or Projects_MGMT/... #<n>
    must  changes-section ## 改动 / ## 变更 / ## 改了什么
    must  verify-section  ## 验证 / ## 测试, and its body names a command or a result
    warn  known-limits    ## 已知限制 (missing = warn only)
    warn  title           not a bare "fix" / "update" / "修改" style title

Exit codes (same shape as tools/gate.py):
    0  every must-check passed (warnings may still be present)
    2  at least one must-check failed -> the MR needs a description fix
    3  could not check (bad arguments, no credential, API/network error):
       "not verified", never reported as pass or fail

The token is read the same way aicr-watch.py reads it: from the credential
embedded in `git -C <repo> remote get-url origin`. It is never printed, and no
write API is called — this tool only reads merge requests.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_REPOS = (
    r"D:/backend/.wt-m1",
    r"D:/fofa-frontend-v5/.wt-4072",
    r"D:/fofa-frontend-v5",
)
DEFAULT_HOST = "git.gobies.org"
API_TIMEOUT = 25

MUST = "must"
WARN = "suggest"

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$")
ISSUE_KEYWORD_RE = re.compile(
    r"(?i)\b(relates?\s+to|related\s+to|closes?|fix(?:es)?|resolves?|implements?|refs?|references?)"
    r"\b[^\n]*?#\d+"
)
ISSUE_PATH_RE = re.compile(r"(?i)Projects_MGMT/[A-Za-z0-9_.\-/]*?\s*#\d+")
CHANGES_HEAD_RE = re.compile(r"(改动|变更|改了什么)")
VERIFY_HEAD_RE = re.compile(r"(验证|测试|自测)")
LIMITS_HEAD_RE = re.compile(r"(已知限制|已知问题|已知风险|限制与风险)")
# Only headings that *negate* the section, not any heading that happens to start
# with 无/不: "## 无头浏览器验证结果" is a real verification section.
NEGATIVE_HEAD_RE = re.compile(
    r"^(未|不|无|没有|无需|待|非)(验证|测试|改动|变更|自测|涉及|需要|做|包含)"
)

COMMAND_HINTS = (
    "pytest", "vitest", "jest", "mocha", "playwright", "cypress", "eslint",
    "stylelint", "prettier", "tsc", "vue-tsc", "ruff", "flake8", "pylint",
    "mypy", "gofmt", "go test", "go vet", "go build", "make test", "mvn",
    "gradle", "cargo test", "dotnet test", "pnpm", "npm", "yarn", "npx",
    "curl", "docker compose", "python -m",
)
RESULT_RE = re.compile(
    r"(?i)("
    r"\b\d+\s*(?:个)?\s*(?:用例|测试|tests?|cases?)\s*(?:全部?)?(?:通过|passed|pass|green)\b"
    r"|\b\d+\s*passed\b"
    r"|exit\s*(?:code\s*)?[:=]?\s*0\b"
    r"|\b\d+\s*(?:个)?文件\s*/\s*\d+\s*(?:个)?用例"
    r"|全部通过|全绿"
    r"|0\s*(?:个)?(?:告警|错误|errors?)"
    r")"
)

BARE_TITLE_WORDS = {
    "fix", "fixes", "fixed", "update", "updates", "updated", "change",
    "changes", "wip", "test", "bugfix", "修改", "修复", "更新", "改动",
    "调整", "优化", "提交", "提交代码", "修改代码", "更新代码", "改一下",
}
BARE_TITLE_RE = re.compile(
    r"(fix|update|修改|修复|更新|调整|优化|改动|change)"
    r"(\s*(bug|code|代码|问题|一下))?"
)


# ---------------------------------------------------------------- arguments

class _Parser(argparse.ArgumentParser):
    """argparse exits 2 on usage errors, but 2 means "must-check failed" here."""

    def error(self, message: str):
        self.print_usage(sys.stderr)
        print("mr-lint: %s" % message, file=sys.stderr)
        raise SystemExit(3)


def parse_args(argv=None):
    ap = _Parser(description="Lint a GitLab MR description (Issue link + required sections).")
    ap.add_argument("--project", help="project id or full path, e.g. 2160 or group/project")
    ap.add_argument("--iid", help="merge request iid, e.g. 571")
    ap.add_argument("--url", help="merge request URL (instead of --project/--iid)")
    ap.add_argument("--host", help="GitLab host (default: read from a repo remote)")
    ap.add_argument("--repo", help="repo whose origin carries the token (default: %s)" % DEFAULT_REPOS[0])
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    return ap.parse_args(argv)


# ------------------------------------------------------------- credentials

def clean_url(url: str) -> str:
    """Drop any userinfo from a URL so a pasted token can never be echoed."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1***@", url or "")


def git_remote_url(repo: str):
    try:
        proc = subprocess.run(
            ["git", "-C", repo, "remote", "get-url", "origin"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def parse_remote(url: str):
    """Return (host, token_or_None, project_path) from an origin URL."""
    m = re.match(r"https?://([^@/]+)@([^/]+)/(.+?)(?:\.git)?$", url)
    if m:
        credential, host, path = m.group(1), m.group(2), m.group(3)
        return host, credential.split(":")[-1], path
    m = re.match(r"https?://([^/]+)/(.+?)(?:\.git)?$", url)
    if m:
        return m.group(1), None, m.group(2)
    m = re.match(r"(?:ssh://)?git@([^:/]+)[:/](.+?)(?:\.git)?$", url)
    if m:
        return m.group(1), None, m.group(2)
    raise RuntimeError("unsupported origin remote (use --repo with an https remote carrying a token)")


def find_credentials(host_hint, repo):
    """Return (host, token, repo). The token comes from a git remote, never argv."""
    candidates = [repo] if repo else list(DEFAULT_REPOS)
    host = host_hint
    for candidate in candidates:
        if not candidate or not os.path.isdir(candidate):
            continue
        url = git_remote_url(candidate)
        if not url:
            continue
        try:
            r_host, token, _ = parse_remote(url)
        except RuntimeError:
            continue
        if host is None:
            host = r_host
        if token and r_host == host:
            return host, token, candidate
    where = " (checked repo %s)" % repo if repo else " (checked default repos %s)" % ", ".join(DEFAULT_REPOS)
    raise RuntimeError(
        "no credential for host %s%s; pass --repo <a repo whose origin URL carries the token>"
        % (host or "<unknown>", where)
    )


# ------------------------------------------------------------------ checking

def clip(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def iter_headings(lines):
    for index, line in enumerate(lines):
        m = HEADING_RE.match(line)
        if m:
            yield index, len(m.group(1)), m.group(2).strip()


def section_body(lines, index: int, level: int) -> str:
    end = len(lines)
    for j in range(index + 1, len(lines)):
        m = HEADING_RE.match(lines[j])
        if m and len(m.group(1)) <= level:
            end = j
            break
    return "\n".join(lines[index + 1:end]).strip()


def find_section(lines, pattern):
    """Best matching heading: outermost level first (## before ###), then earliest.

    Skips negated headings (未验证 / 不改动) and never lets a `### 验证截图`
    sub-heading shadow a real `## 验证` section.
    """
    best = None
    for index, level, text in iter_headings(lines):
        if not pattern.search(text) or NEGATIVE_HEAD_RE.match(text):
            continue
        candidate = (level, index, text)
        if best is None or candidate[:2] < best[:2]:
            best = candidate
    if best is None:
        return None
    level, index, text = best
    return index, level, text


def find_line(text: str, patterns) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped and any(p.search(stripped) for p in patterns):
            return stripped
    return ""


def title_verdict(title: str):
    cleaned = re.sub(r"[\s:：,，.。!！?？\-—]+$", "", (title or "").strip()).strip()
    lowered = re.sub(r"\s+", " ", cleaned.lower())
    if not lowered:
        return False, ""
    if lowered in BARE_TITLE_WORDS or BARE_TITLE_RE.fullmatch(lowered):
        return True, cleaned
    return False, ""


def lint_description(description: str, title: str):
    """Return the ordered check list; pure function so tests can call it."""
    description = description or ""
    lines = description.splitlines()
    checks = []

    # 1. Issue link (must)
    evidence = ""
    for line in lines:
        if ISSUE_KEYWORD_RE.search(line) or ISSUE_PATH_RE.search(line):
            evidence = line.strip()
            break
    if evidence:
        issue_evidence = clip(evidence)
    elif re.search(r"#\d+|/-/issues/\d+", description):
        issue_evidence = "（有 Issue 编号/链接，但缺 Relates to/Closes/Fixes 关联词）"
    else:
        issue_evidence = "（描述里没有 Issue 关联）"
    checks.append({
        "id": "issue-link",
        "level": MUST,
        "title": "关联 Issue",
        "expect": "描述里有 Relates to / Closes / Fixes + #<数字>，或 Projects_MGMT/... #<数字>",
        "status": "pass" if evidence else "fail",
        "evidence": issue_evidence,
        "hint": "加一行 `Relates to Projects_MGMT/<repo>#<issue>` 或 `Closes #<issue>`；"
                "只写 #4072 不算，必须带关联词。",
    })

    # 2. "what changed" section (must)
    section = find_section(lines, CHANGES_HEAD_RE)
    checks.append({
        "id": "changes-section",
        "level": MUST,
        "title": "改动说明小节",
        "expect": "命中 ## 改动 / ## 变更 / ## 改了什么 任一",
        "status": "pass" if section else "fail",
        "evidence": ("## " + section[2]) if section else "（没有改动/变更类小节）",
        "hint": "加 `## 改了什么`，逐条写清改动的文件/行为；不要只贴 diff。",
    })

    # 3. verification section with a command or result (must)
    section = find_section(lines, VERIFY_HEAD_RE)
    if not section:
        checks.append({
            "id": "verify-section",
            "level": MUST,
            "title": "验证小节",
            "expect": "命中 ## 验证 / ## 测试，且正文写具体命令或结果",
            "status": "fail",
            "evidence": "（没有验证/测试类小节）",
            "hint": "加 `## 验证`，写清跑了什么命令、结果如何（pytest / vitest / eslint / go test…）。",
        })
    else:
        index, level, heading_text = section
        body = section_body(lines, index, level)
        # The heading itself may carry the command ("## 验证（npx vitest run）") or the
        # tool name ("## 无头浏览器验证结果（Playwright Chromium）"), so search it too.
        candidates = ["#" * level + " " + heading_text] + body.splitlines()
        command_line = find_line("\n".join(candidates),
                                 [re.compile(re.escape(h), re.I) for h in COMMAND_HINTS])
        result_line = find_line("\n".join(candidates), [RESULT_RE])
        evidence_line = command_line or result_line
        if evidence_line:
            if evidence_line.startswith("#"):
                evidence = clip(evidence_line)
            else:
                evidence = clip("## %s → %s" % (heading_text, evidence_line))
            status, hint = "pass", ""
        else:
            evidence = clip("## %s（小节里没有命令或结果）" % heading_text)
            status = "fail"
            hint = ("在 `## 验证` 里写具体命令与结果，例如 "
                    "`npx vitest run tests/unit → 54 文件 / 677 用例通过`、`go test ./... → ok`。")
        checks.append({
            "id": "verify-section",
            "level": MUST,
            "title": "验证小节",
            "expect": "命中 ## 验证 / ## 测试，且正文写具体命令或结果",
            "status": status,
            "evidence": evidence,
            "hint": hint,
        })

    # 4. known limitations (warn)
    section = find_section(lines, LIMITS_HEAD_RE)
    checks.append({
        "id": "known-limits",
        "level": WARN,
        "title": "已知限制小节",
        "expect": "建议有 ## 已知限制；缺失只提醒，不判失败",
        "status": "pass" if section else "warn",
        "evidence": ("## " + section[2]) if section else "（没有已知限制小节）",
        "hint": "加 `## 已知限制`，写清本轮没做/做不到的边界；确实没有就写「无」。",
    })

    # 5. title (warn)
    bad, cleaned = title_verdict(title)
    checks.append({
        "id": "title",
        "level": WARN,
        "title": "标题不是单词",
        "expect": "标题不能只是 fix / update / 修改 这类单词",
        "status": "warn" if bad else "pass",
        "evidence": clip(title) if title else "（标题为空）",
        "hint": "标题写清范围与动作，例如 `fix(result): 证书区区分受限与读取失败 (#4072)`。",
    })
    return checks


# -------------------------------------------------------------------- output

def summarize(checks):
    summary = {}
    must = [c for c in checks if c["level"] == MUST]
    suggest = [c for c in checks if c["level"] == WARN]
    summary[MUST] = {
        "total": len(must),
        "pass": sum(1 for c in must if c["status"] == "pass"),
        "fail": sum(1 for c in must if c["status"] == "fail"),
    }
    summary[WARN] = {
        "total": len(suggest),
        "pass": sum(1 for c in suggest if c["status"] == "pass"),
        "warn": sum(1 for c in suggest if c["status"] == "warn"),
    }
    must_failed = bool(summary[MUST]["fail"])
    summary["verdict"] = "fail" if must_failed else "pass"
    summary["exit_code"] = 2 if must_failed else 0
    return summary


def render_human(mr, checks, summary) -> str:
    lines = []
    lines.append("mr-lint  %s!%s  (project %s)" % (mr["project_path"], mr["iid"], mr["project_id"]))
    lines.append("title: %s" % (mr["title"] or "(空)"))
    lines.append("url:   %s" % mr["web_url"])
    lines.append("state: %s" % (mr["state"] or "?"))
    lines.append("")
    marks = {"pass": "PASS", "fail": "FAIL", "warn": "WARN"}
    for level, label in ((MUST, "必须项"), (WARN, "建议项")):
        group = [c for c in checks if c["level"] == level]
        lines.append("%s（%d）" % (label, len(group)))
        for check in group:
            lines.append("  [%s] %-12s %s" % (marks[check["status"]], check["title"], check["expect"]))
            lines.append("         证据：%s" % check["evidence"])
            if check["status"] in ("fail", "warn") and check.get("hint"):
                lines.append("         怎么修：%s" % check["hint"])
        lines.append("")
    must = summary[MUST]
    suggest = summary[WARN]
    lines.append("结论：%s — 必须项 %d/%d 通过，建议项 %d/%d 通过（exit %d）" % (
        summary["verdict"].upper(), must["pass"], must["total"],
        suggest["pass"], suggest["total"], summary["exit_code"]))
    if summary["verdict"] == "fail":
        lines.append("      描述不合格；补齐上面 FAIL 的必须项后重跑本命令。")
    return "\n".join(lines)


def emit(payload, as_json: bool, checks, summary) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_human(payload, checks, summary))


# ---------------------------------------------------------------------- main

def parse_mr_url(url: str):
    cleaned = clean_url(url).split("#", 1)[0].split("?", 1)[0].rstrip("/")
    m = re.match(
        r"^(?:https?://)?([^/]+)/(.+?)/(?:-/)?merge_requests/(\d+)(?:[^\d].*)?$", cleaned
    )
    if not m:
        raise RuntimeError("unrecognized merge request URL: %s" % cleaned)
    host = m.group(1).split("@")[-1]
    return host, m.group(2), m.group(3)


def fetch_mr(host: str, token: str, project: str, iid: str):
    encoded = urllib.parse.quote(str(project), safe="")
    url = "https://%s/api/v4/projects/%s/merge_requests/%s" % (host, encoded, iid)
    request = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise RuntimeError("GitLab rejected the token (HTTP %d); token was not printed" % error.code)
        if error.code == 404:
            raise RuntimeError("project %s / MR %s not found, or the token cannot read it (HTTP 404)" % (project, iid))
        raise RuntimeError("GitLab API error HTTP %d for %s!%s" % (error.code, project, iid))
    except urllib.error.URLError as error:
        raise RuntimeError("cannot reach https://%s (%s)" % (host, error.reason))
    except ValueError:
        raise RuntimeError("GitLab returned non-JSON for %s!%s" % (project, iid))


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = parse_args(argv)
    if args.url and (args.project or args.iid):
        print("mr-lint: 用 --url 或 --project/--iid 二选一", file=sys.stderr)
        return 3
    if not args.url and not (args.project and args.iid):
        print("mr-lint: 需要 --url，或同时给 --project 与 --iid", file=sys.stderr)
        return 3

    try:
        if args.url:
            host_hint, project, iid = parse_mr_url(args.url)
        else:
            host_hint, project, iid = args.host, str(args.project), str(args.iid)
        host, token, _ = find_credentials(host_hint or args.host, args.repo)
        mr = fetch_mr(host, token, project, iid)
    except RuntimeError as error:
        print("mr-lint: %s" % error, file=sys.stderr)
        return 3
    except Exception as error:  # never leak a token through a traceback
        print("mr-lint: unexpected error: %s" % type(error).__name__, file=sys.stderr)
        return 3

    checks = lint_description(mr.get("description") or "", mr.get("title") or "")
    summary = summarize(checks)
    payload = {
        "tool": "mr-lint",
        "schema": 1,
        "project_id": mr.get("project_id"),
        "project_path": (mr.get("references") or {}).get("full", "").split("!")[0]
                        or str(project),
        "iid": mr.get("iid") or int(iid),
        "title": mr.get("title") or "",
        "state": mr.get("state") or "",
        "web_url": clean_url(mr.get("web_url") or ""),
        "checks": checks,
        "summary": summary,
        "verdict": summary["verdict"],
        "exit_code": summary["exit_code"],
    }
    emit(payload, args.json, checks, summary)
    return summary["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
