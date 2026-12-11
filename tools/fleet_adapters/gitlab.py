#!/usr/bin/env python
"""GitLab adapter（只读）—— 把一个 MR / 分支 / commit 的现状变成结构化事实。

自包含：token 解析、REST 调用、评审评论解析都在本文件里，不依赖 mr_watch。
不写 GitLab、不触发 job、不发评论。

token 解析优先级（固定）：
  1. 环境变量 `GITLAB_TOKEN`
  2. `%USERPROFILE%\\.dsh\\config-vault\\gitlab-token.txt`
  3. 环境变量 `FLEET_GITLAB_REPOS` 列出的仓库 `remote.origin.url` 里的 `oauth2:<token>@`
     （多个仓库用 `os.pathsep` 分隔；默认空，不扫描任何本机业务仓）
token 只在内存里用，绝不打印。

facts schema：
  {"object": "mr:<project>!<iid>" | "branch:<name>" | "head:<sha>",
   "kind": "mr" | "branch" | "head",
   "project"..., "iid"...,
   "verdict": {"value": 通过|打回|需验证|unknown, "blocking": n, "suggestions": n, "note_id": id, "at": iso},
   "pipeline": {"status":..., "id":..., "failed": [{"name","status","id","trace":[...]}]},
   "remote_head":..., "local_head":..., "head_rel": same|ahead|behind|diverged|offbranch|unknown, "at": iso}
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://git.gobies.org"
# 不在代码里写死作者机器的业务仓路径：需要从 remote 里取 token 时显式配置。
DEFAULT_REPOS = [item.strip() for item in
                 os.environ.get("FLEET_GITLAB_REPOS", "").split(os.pathsep) if item.strip()]
TOKEN_FILE = Path(os.path.expanduser("~")) / ".dsh" / "config-vault" / "gitlab-token.txt"
TIMEOUT_SEC = 30
TRACE_MATCH = re.compile(r"ERROR|FAIL|exit status|覆盖率|coverage")
TRACE_KEEP = 20
TRACE_MAX_BYTES = 4 * 1024 * 1024
HEADER_RE = re.compile(r"^#{1,6}\s*Code Review\s*(打回|通过|需验证|不通过|待验证)?", re.M | re.I)
BLOCK_ROW_RE = re.compile(r"\|\s*[^|\n]*阻塞\s*\|\s*(\d+)\s*\|")
SUGGEST_ROW_RE = re.compile(r"\|\s*[^|\n]*建议\s*\|\s*(\d+)\s*\|")
COMMIT_LINK_RE = re.compile(r"/commit/([0-9a-f]{7,40})")
GIT_SHA_RE = re.compile(r"Git 提交[：:]\s*`?([0-9a-f]{7,40})`?")
BLOCKING_TAG_RE = re.compile(r"\[BLOCKING\]", re.I)
AI_SIGNATURES = ("Powered by: AI workflow", "issue-webhooks:")

_SECRETS: list[str] = []


class AdapterError(RuntimeError):
    """抓取失败（网络 / 鉴权 / GitLab 结构异常），必须显式报错。"""


def scrub(text: str) -> str:
    out = str(text)
    for secret in _SECRETS:
        if secret:
            out = out.replace(secret, "***")
    return out


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# token（三级来源）
# --------------------------------------------------------------------------- #
def _git_remote_url(repo: str) -> str:
    proc = subprocess.run(["git", "-C", repo, "config", "--get", "remote.origin.url"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _split_remote(url: str):
    if not url.lower().startswith("http"):
        return "", "", None, None
    rest = url.split("://", 1)[1]
    host_part, _, _path = rest.partition("/")
    user = secret = None
    if "@" in host_part:
        userinfo, _, host_part = host_part.rpartition("@")
        if ":" in userinfo:
            user, _, secret = userinfo.partition(":")
        else:
            secret = userinfo
    return host_part, f"https://{host_part}", user, secret


def resolve_token(base_url: str | None = None, repos: list[str] | None = None) -> tuple[str, str, str]:
    repos = repos or DEFAULT_REPOS
    env = (os.environ.get("GITLAB_TOKEN") or "").strip()
    if env:
        _SECRETS.append(env)
        return env, base_url or DEFAULT_BASE_URL, "env GITLAB_TOKEN"
    if TOKEN_FILE.exists():
        try:
            value = TOKEN_FILE.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise AdapterError(f"读取 token 文件失败：{TOKEN_FILE}（{exc}）")
        if value:
            _SECRETS.append(value)
            return value, base_url or DEFAULT_BASE_URL, f"file {TOKEN_FILE}"
    for repo in repos:
        _host, remote_base, user, secret = _split_remote(_git_remote_url(repo))
        if not secret:
            continue
        _SECRETS.append(secret)
        return secret, base_url or remote_base or DEFAULT_BASE_URL, f"remote origin of {repo}"
    raise AdapterError("没有可用 token（GITLAB_TOKEN / config-vault 文件 / FLEET_GITLAB_REPOS 中带 oauth2 的 remote）")


# --------------------------------------------------------------------------- #
# REST
# --------------------------------------------------------------------------- #
def api_get(token: str, base: str, path: str):
    url = f"{base.rstrip('/')}/api/v4{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
            return json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        hint = "（鉴权失败：token 无效/过期/权限不足）" if exc.code in (401, 403) else ""
        raise AdapterError(f"GET {url} 返回 HTTP {exc.code}{hint}") from exc
    except urllib.error.URLError as exc:
        raise AdapterError(f"GET {url} 网络不可达：{exc.reason}") from exc
    except ValueError as exc:
        raise AdapterError(f"GET {url} 返回非 JSON：{exc}") from exc


def fetch_mr(token: str, base: str, project: str, iid: str) -> dict:
    enc = urllib.parse.quote(project, safe="")
    data, _ = api_get(token, base, f"/projects/{enc}/merge_requests/{iid}")
    if not isinstance(data, dict):
        raise AdapterError(f"MR 接口返回异常：{project}!{iid}")
    return data


def fetch_notes(token: str, base: str, project: str, iid: str, max_pages: int = 20) -> list[dict]:
    enc = urllib.parse.quote(project, safe="")
    notes, page = [], 1
    while page <= max_pages:
        batch, headers = api_get(token, base,
                                 f"/projects/{enc}/merge_requests/{iid}/notes?per_page=100&sort=asc&order_by=created_at&page={page}")
        if not isinstance(batch, list):
            raise AdapterError(f"notes 接口返回异常：{project}!{iid}")
        notes.extend(batch)
        nxt = headers.get("X-Next-Page") or headers.get("x-next-page") or ""
        if not str(nxt).strip():
            break
        page += 1
    return notes


def parse_review_note(note: dict) -> dict | None:
    body = note.get("body") or ""
    header = HEADER_RE.search(body)
    is_summary = header is not None or "## code review" in body.lower()
    has_blocking = BLOCKING_TAG_RE.search(body) is not None
    has_signature = any(sig in body for sig in AI_SIGNATURES)
    if not (is_summary or (has_blocking and has_signature)):
        return None
    block = BLOCK_ROW_RE.search(body)
    suggest = SUGGEST_ROW_RE.search(body)
    verdict = None
    if header and header.group(1):
        verdict = {"不通过": "打回", "待验证": "需验证"}.get(header.group(1), header.group(1))
    if verdict is None and has_blocking:
        verdict = "打回"
    blocking = int(block.group(1)) if block else (1 if has_blocking else 0)
    sha = GIT_SHA_RE.search(body) or COMMIT_LINK_RE.search(body)
    return {
        "note_id": note.get("id"),
        "verdict": verdict or ("打回" if blocking else "通过"),
        "blocking": blocking,
        "suggestions": int(suggest.group(1)) if suggest else 0,
        "head_sha": sha.group(1) if sha else None,
        "created_at": note.get("created_at"),
        "author": (note.get("author") or {}).get("username"),
    }


def _norm_sha(value) -> str:
    return str(value or "").strip().lower()


def _same_sha(left, right) -> bool:
    """Compare a review note's (possibly short) SHA with the MR head."""
    a, b = _norm_sha(left), _norm_sha(right)
    if len(a) < 7 or len(b) < 7:
        return False
    return a == b or b.startswith(a) or a.startswith(b)


def latest_review(project: str, iid: str, token: str, base: str) -> tuple[dict, str]:
    """Latest review note, but ONLY when it reviewed the current MR head.

    A note without a SHA, or one whose SHA is an older head, must not be
    reported as the current verdict: it would freeze a new head on an old
    approval/rejection. Those cases return `unknown` with `stale=True`.
    """
    mr = fetch_mr(token, base, project, iid)
    head = _norm_sha(mr.get("sha") or (mr.get("diff_refs") or {}).get("head_sha") or "")
    reviews = [r for r in (parse_review_note(n) for n in fetch_notes(token, base, project, iid)) if r]
    verdict = {
        "value": "unknown", "blocking": 0, "suggestions": 0, "note_id": None,
        "at": None, "head_sha": "", "current_head": head, "stale": False,
        "reason": "no review note",
    }
    if not reviews:
        return verdict, head
    latest = reviews[-1]
    reviewed_head = _norm_sha(latest.get("head_sha"))
    if not reviewed_head or not _same_sha(reviewed_head, head):
        verdict.update({
            "stale": True,
            "head_sha": reviewed_head,
            "reason": ("review note has no SHA" if not reviewed_head
                       else "latest review is for another commit"),
        })
        return verdict, head
    verdict.update({
        "value": latest["verdict"],
        "blocking": latest["blocking"],
        "suggestions": latest["suggestions"],
        "note_id": latest["note_id"],
        "at": latest["created_at"],
        "head_sha": head,
        "stale": False,
        "reason": "",
    })
    return verdict, head


# --------------------------------------------------------------------------- #
# 流水线
# --------------------------------------------------------------------------- #
def _fetch_trace(token: str, base: str, project: str, job_id: int) -> str:
    enc = urllib.parse.quote(project, safe="")
    url = f"{base.rstrip('/')}/api/v4/projects/{enc}/jobs/{job_id}/trace"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
            return resp.read(TRACE_MAX_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise AdapterError(f"取 job {job_id} trace 失败：HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise AdapterError(f"取 job {job_id} trace 失败：{exc}") from exc


def trace_highlights(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if TRACE_MATCH.search(line)]
    return lines[-TRACE_KEEP:]


def pipeline(project: str, head: str, token: str, base: str, with_trace: bool = True) -> dict:
    enc = urllib.parse.quote(project, safe="")
    pipes, _ = api_get(token, base, f"/projects/{enc}/pipelines?sha={head}&per_page=1")
    if not isinstance(pipes, list):
        raise AdapterError(f"pipelines 接口返回异常：{project} head={head[:8]}")
    latest = pipes[0] if pipes else None
    out = {"status": (latest or {}).get("status") or "none", "id": (latest or {}).get("id"), "failed": []}
    if latest:
        jobs, _ = api_get(token, base, f"/projects/{enc}/pipelines/{latest['id']}/jobs?per_page=100")
        for job in jobs or []:
            if job.get("status") not in ("failed", "canceled"):
                continue
            trace = []
            if with_trace:
                try:
                    trace = trace_highlights(_fetch_trace(token, base, project, int(job["id"])))
                except AdapterError as exc:
                    trace = [f"（trace 抓取失败：{exc}）"]
                if not trace:
                    trace = ["无关键行"]
            out["failed"].append({"name": job.get("name"), "status": job.get("status"),
                                  "id": job.get("id"), "trace": trace})
    return out


# --------------------------------------------------------------------------- #
# 分支 / head
# --------------------------------------------------------------------------- #
def _git(repo: str, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)
        return proc.returncode, (proc.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"git 执行失败：{exc}"


def head_relation(repo: str | None, remote_head: str, expected_branch: str | None = None) -> dict:
    if not repo or not Path(repo).is_dir():
        return {"local_head": None, "head_rel": "unknown"}
    code, local = _git(repo, "rev-parse", "HEAD")
    if code != 0:
        return {"local_head": None, "head_rel": "unknown"}
    local = local.splitlines()[0].strip()
    _c, branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if expected_branch and branch and branch != expected_branch:
        return {"local_head": local, "head_rel": "offbranch", "local_branch": branch}
    if not remote_head:
        return {"local_head": local, "head_rel": "unknown", "local_branch": branch,
                "error": "remote head is empty"}
    if local == remote_head:
        return {"local_head": local, "head_rel": "same", "local_branch": branch}
    # A head that was never fetched cannot be compared: `merge-base --is-ancestor`
    # would exit 128 (missing object), which must not be read as "diverged".
    exists, _detail = _git(repo, "cat-file", "-e", "%s^{commit}" % remote_head)
    if exists != 0:
        return {"local_head": local, "head_rel": "unknown", "local_branch": branch,
                "error": "remote head %s is not fetched" % str(remote_head)[:8]}
    remote_in_local, _ = _git(repo, "merge-base", "--is-ancestor", remote_head, local)
    local_in_remote, _ = _git(repo, "merge-base", "--is-ancestor", local, remote_head)
    if remote_in_local not in (0, 1) or local_in_remote not in (0, 1):
        return {"local_head": local, "head_rel": "unknown", "local_branch": branch,
                "error": "git merge-base failed (%s/%s)" % (remote_in_local, local_in_remote)}
    relation = "ahead" if remote_in_local == 0 else ("behind" if local_in_remote == 0 else "diverged")
    return {"local_head": local, "head_rel": relation, "local_branch": branch}


# --------------------------------------------------------------------------- #
# object 解析 + 对外入口
# --------------------------------------------------------------------------- #
def parse_object(spec: str) -> dict:
    text = str(spec or "").strip()
    if "=" not in text:
        raise AdapterError(f"object 需要 <kind>=<value> 形式，收到 {spec!r}")
    kind, _, value = text.partition("=")
    kind, value = kind.strip().lower(), value.strip()
    if not value:
        raise AdapterError(f"object 缺值：{spec!r}")
    if kind == "mr":
        project, sep, iid = value.rpartition("!")
        if not sep or not iid.isdigit() or not project:
            raise AdapterError(f"mr object 需要 <project>!<iid>，收到 {value!r}")
        return {"kind": "mr", "project": project, "iid": iid, "object": f"mr:{project}!{iid}"}
    if kind in ("branch", "head", "worker"):
        return {"kind": kind, "value": value, "object": f"{kind}:{value}"}
    raise AdapterError(f"未知 object 类型 {kind!r}（支持 mr/branch/head/worker）")


def facts(spec: str, repo: str | None = None, base_url: str | None = None,
          with_trace: bool = True, project: str | None = None) -> dict:
    """把一个 object 的现状采成 facts（单次调用，只读）。"""
    obj = parse_object(spec)
    if obj["kind"] == "worker":
        return {"object": obj["object"], "kind": "worker", "value": obj["value"], "at": _now()}
    token, base, _src = resolve_token(base_url)
    if obj["kind"] in ("branch", "head"):
        head = obj["value"]
        if obj["kind"] == "branch" and project:
            enc = urllib.parse.quote(project, safe="")
            data, _ = api_get(token, base, f"/projects/{enc}/repository/branches/"
                              f"{urllib.parse.quote(obj['value'], safe='')}")
            head = (data or {}).get("commit", {}).get("id") or ""
        pipe = (pipeline(project, head, token, base, with_trace=False)
                if (project and head) else {"status": "unknown", "id": None, "failed": []})
        return {"object": obj["object"], "kind": obj["kind"], "project": project,
                "remote_head": head, "pipeline": pipe, "at": _now()}

    project, iid = obj["project"], obj["iid"]
    verdict, head = latest_review(project, iid, token, base)
    pipe = pipeline(project, head, token, base, with_trace=with_trace)
    mr = fetch_mr(token, base, project, iid)
    relation = head_relation(repo, head, mr.get("source_branch"))
    return {
        "object": obj["object"], "kind": "mr", "project": project, "iid": iid,
        "title": mr.get("title"), "state": mr.get("state"), "web_url": mr.get("web_url"),
        "source_branch": mr.get("source_branch"), "target_branch": mr.get("target_branch"),
        "verdict": verdict, "pipeline": pipe, "remote_head": head, **relation, "at": _now(),
    }
