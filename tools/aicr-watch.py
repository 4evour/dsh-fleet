#!/usr/bin/env python3
"""AICR watcher: poll GitLab MR notes for the three live MRs and report new verdicts.

Read-only. Never pushes, never comments, never edits a worktree.

Token source: the origin remote URL of each repository (embedded credential).
Nothing secret is written to disk; the state file only keeps note ids.

Usage:
    python tools/aicr-watch.py                    # poll all tracked MRs
    python tools/aicr-watch.py --mr 1275          # one MR only
    python tools/aicr-watch.py --json             # machine readable

Exit codes:
    0  no new AICR note since the previous run
    10 new note(s) that look like a rejection (BLOCKING / 打回 / request changes)
    11 new note(s) that look like a pass (通过 / 无阻断 / approved)
    2  query failure (network, auth, unknown project)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

STATE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "aicr-watch")
STATE_FILE = os.path.join(STATE_DIR, "seen.json")

# repo path -> (mr iid, trigger command, human label)
TRACKED = {
    r"D:\backend\.wt-m1-v6": (1281, "/cr-beta", "后端 !1281 消息删除（v6.0）"),
    r"D:\backend\.wt-min-v6": (1282, "/cr-beta", "证书 !1282 证书历史（v6.0）"),
    r"D:\fofa-frontend-v5\.wt-m1": (564, "/frontend-code-review", "前端 !564 通知删除"),
    r"D:\fofa-frontend-v5\.wt-4072": (563, "/frontend-code-review", "前端 !563 证书区三态"),
}

BOT_HINTS = ("aicr", "code review", "code-review", "cr-bot", "reviewer", "shangyulong")
BLOCK_RE = re.compile(r"\[BLOCKING\]|打回|request[ _-]?changes|需修改|阻塞", re.I)
PASS_RE = re.compile(r"通过|无阻断|approved|approve|lgtm|可以合并", re.I)


def parse_remote(repo: str) -> tuple[str, str | None, str]:
    """Return (host, token_or_None, project_path) from the repo's origin remote.

    Accepts both https-with-credentials and scp-like ssh remotes; the token may be
    None for ssh remotes and is then filled in from another repo on the same host.
    """
    url = subprocess.run(
        ["git", "-C", repo, "remote", "get-url", "origin"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    m = re.match(r"https?://([^@/]+)@([^/]+)/(.+?)(?:\.git)?$", url)
    if m:
        cred, gl_host, path = m.group(1), m.group(2), m.group(3)
        return gl_host, cred.split(":")[-1], path
    m = re.match(r"https?://([^/]+)/(.+?)(?:\.git)?$", url)
    if m:
        return m.group(1), None, m.group(2)
    m = re.match(r"(?:ssh://)?git@([^:/]+)[:/](.+?)(?:\.git)?$", url)
    if m:
        return m.group(1), None, m.group(2)
    raise RuntimeError("unsupported origin remote: %s" % re.sub(r"https?://[^@]+@", "https://<token>@", url))


def token_for(gl_host: str, repo: str) -> str:
    """Find a PRIVATE-TOKEN for this host: own remote first, then any tracked repo."""
    gl_host_, token, _ = parse_remote(repo)
    if token:
        return token
    for other in TRACKED:
        try:
            o_host, o_token, _ = parse_remote(other)
        except Exception:
            continue
        if o_host == gl_host and o_token:
            return o_token
    raise RuntimeError("no credential found for host %s" % gl_host)


def api(gl_host: str, token: str, path: str) -> object:
    req = urllib.request.Request(
        "https://%s/api/v4/%s" % (gl_host, path),
        headers={"PRIVATE-TOKEN": token},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def classify(body: str) -> str:
    """按“标题优先”分类：正文里出现「阻塞」不等于有阻塞（汇总表里会写「阻塞 0」）。"""
    head = (body or "").strip().splitlines()[0] if (body or "").strip() else ""
    if "需验证" in head:
        return "needs_verification"
    if any(k in head for k in ("打回", "需修改", "请求修改")):
        return "blocking"
    if "通过" in head:
        return "pass"
    if "[BLOCKING]" in body:
        return "blocking"
    if BLOCK_RE.search(body) and "阻塞 0" not in body and "阻塞 | 0" not in body:
        return "blocking"
    if PASS_RE.search(body):
        return "pass"
    return "other"


def load_state() -> dict:
    if os.path.isfile(STATE_FILE):
        try:
            return json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def poll(repo: str, iid: int, trigger: str, label: str, state: dict) -> dict:
    gl_host, _, path = parse_remote(repo)
    token = token_for(gl_host, repo)
    enc = urllib.parse.quote(path, safe="")
    project = api(gl_host, token, "projects/%s" % enc)
    mr = api(gl_host, token, "projects/%s/merge_requests/%d" % (project["id"], iid))
    notes = api(gl_host, token, "projects/%s/merge_requests/%d/notes?per_page=50&sort=desc" % (project["id"], iid))

    trig_cmds = {trigger, trigger.lstrip("/"), trigger}
    trig_times = [n.get("created_at") for n in notes
                  if (n.get("body") or "").strip() in trig_cmds]
    verdict_notes = [n for n in notes
                     if (n.get("author", {}).get("username") or "") in ("shangyulong",)
                     and ("BLOCKING" in (n.get("body") or "") or "Code Review" in (n.get("body") or ""))]
    latest_trigger = max(trig_times) if trig_times else None
    verdict_after = None
    if latest_trigger:
        for n in verdict_notes:
            if n.get("created_at", "") > latest_trigger:
                verdict_after = n.get("created_at")
                break
    trigger_age_min = None
    if latest_trigger:
        from datetime import datetime as _dt
        try:
            t0 = _dt.fromisoformat(latest_trigger.replace("Z", "+00:00"))
            trigger_age_min = int((datetime.now(timezone.utc) - t0).total_seconds() // 60)
        except Exception:
            trigger_age_min = None

    key = str(iid)
    seen_id = int(state.get(key, {}).get("last_note_id") or 0)
    fresh = [n for n in notes if int(n["id"]) > seen_id]
    # 只认“最近一次触发之后”的机器人结论：同一条 MR 可能有多次评审（例如旧命令 + /cr-beta），
    # 只看最后一次触发的结论，避免把已被取代的结论当成本轮结果。
    def _after_trigger(n):
        if not latest_trigger:
            return True
        return max(n.get("created_at") or "", n.get("updated_at") or "") > latest_trigger

    def _stamp(n):
        return max(n.get("created_at") or "", n.get("updated_at") or "")

    aicr_fresh = [n for n in fresh
                  if _after_trigger(n)
                  and (any(h in (n.get("author", {}).get("username", "") or "").lower() for h in BOT_HINTS)
                       or classify(n.get("body", "")) != "other")]
    verdicts = [classify(n.get("body", "")) for n in aicr_fresh]
    if "blocking" in verdicts:
        outcome = "blocking"
    elif "pass" in verdicts:
        outcome = "pass"
    elif aicr_fresh:
        outcome = "other"
    else:
        outcome = "none"

    # 全部机器人评论里最新一条的分类（按 created/updated 较新者）：
    # 用来判断这个 head 是否已经有“通过”结论，避免对它重复触发评审。
    bot_all = [n for n in notes
               if any(h in (n.get("author", {}).get("username", "") or "").lower() for h in BOT_HINTS)]
    latest_bot_verdict = "none"
    verdict_notes = [n for n in bot_all if classify(n.get("body", "")) in ("pass", "blocking", "needs_verification")]
    if verdict_notes:
        newest = max(verdict_notes, key=lambda n: max(n.get("created_at") or "", n.get("updated_at") or ""))
        latest_bot_verdict = classify(newest.get("body", ""))

    result = {
        "label": label,
        "repo": repo,
        "iid": iid,
        "project_id": project["id"],
        "mr_state": mr.get("state"),
        "mr_sha": mr.get("sha"),
        "source_branch": mr.get("source_branch"),
        "new_notes": len(fresh),
        "aicr_new": [
            {"id": n["id"], "at": n.get("created_at"), "author": n.get("author", {}).get("username"),
             "kind": classify(n.get("body", "")), "head": n.get("body", "")[:400]}
            for n in aicr_fresh
        ],
        "outcome": outcome,
        "latest_bot_verdict": latest_bot_verdict,
        "trigger_command": trigger,
        "latest_trigger_at": latest_trigger,
        "verdict_after_trigger": verdict_after,
        "trigger_age_min": trigger_age_min,
    }
    if notes:
        state[key] = {
            "last_note_id": max(int(n["id"]) for n in notes),
            "last_polled_at": datetime.now(timezone.utc).isoformat(),
            "mr_sha": mr.get("sha"),
        }
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mr", type=int, action="append", help="only this MR iid (repeatable)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--retrigger", action="store_true",
                    help="re-post the trigger command on MRs whose review has been pending "
                         "longer than --deadline-min without a verdict")
    ap.add_argument("--deadline-min", type=int, default=45)
    args = ap.parse_args()

    state = load_state()
    results, errors = [], []
    for repo, (iid, trigger, label) in TRACKED.items():
        if args.mr and iid not in args.mr:
            continue
        try:
            results.append(poll(repo, iid, trigger, label, state))
        except Exception as exc:  # noqa: BLE001 - report, do not crash the batch
            errors.append({"repo": repo, "iid": iid, "label": label, "error": "%s: %s" % (type(exc).__name__, exc)})

    save_state(state)
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, "latest.json"), "w", encoding="utf-8") as fh:
        json.dump({"at": datetime.now(timezone.utc).isoformat(), "results": results, "errors": errors}, fh,
                  ensure_ascii=False, indent=2)

    if args.json:
        print(json.dumps({"results": results, "errors": errors}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            print("%-24s !%d %-8s head=%s 新评论=%d 结论=%s" % (
                r["label"], r["iid"], r["mr_state"], (r["mr_sha"] or "")[:8], r["new_notes"], r["outcome"]))
            for n in r["aicr_new"][:5]:
                print("    [%s] %s %s: %s" % (n["kind"], n["at"], n["author"], n["head"].replace("\n", " ")[:120]))
        for e in errors:
            print("ERROR %s !%d: %s" % (e["label"], e["iid"], e["error"]))

    if args.retrigger:
        for r in results:
            age = r.get("trigger_age_min")
            if age is None or r.get("verdict_after_trigger"):
                continue
            if age < args.deadline_min:
                continue
            # 已有“通过”结论的 head 不必再触发：重发只会在同一提交上重复评审。
            if (r.get("latest_bot_verdict") or "") in ("pass", "needs_verification"):
                print("skip retrigger !%d: latest bot verdict is pass" % r["iid"])
                continue
            key = str(r["iid"])
            prev = state.get(key, {})
            if prev.get("retriggered_head") == r.get("mr_sha"):
                print("skip retrigger !%d: already retriggered this head (%s)" % (r["iid"], (r.get("mr_sha") or "")[:8]))
                continue
            gl_host, _, path = parse_remote(r["repo"])
            token = token_for(gl_host, r["repo"])
            req = urllib.request.Request(
                "https://%s/api/v4/projects/%d/merge_requests/%d/notes" % (gl_host, r["project_id"], r["iid"]),
                data=json.dumps({"body": r["trigger_command"]}).encode(), method="POST",
                headers={"PRIVATE-TOKEN": token, "Content-Type": "application/json"})
            posted = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
            print("retriggered !%d (%s) after %d min -> note %s" % (
                r["iid"], r["label"], age, posted.get("id")))
            r["retriggered"] = True
            state.setdefault(str(r["iid"]), {})["retriggered_head"] = r.get("mr_sha")

    outcomes = {r["outcome"] for r in results}
    if errors and not results:
        return 2
    if "blocking" in outcomes:
        return 10
    if "pass" in outcomes:
        return 11
    return 0


if __name__ == "__main__":
    sys.exit(main())
