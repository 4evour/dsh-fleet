#!/usr/bin/env python3
"""Run the local review gate with an incremental default.

The first review of a branch is a full-MR baseline (`--base auto`). Every later
review only looks at what changed since the previously reviewed head
(`--since <sha>`), which is what "review the fix, not the whole MR again" means.

Usage:
    python tools/gate.py --repo D:\\backend\\.wt-m1
    python tools/gate.py --repo D:\\backend\\.wt-m1 --full     # force a full baseline
    python tools/gate.py --repo ... --show                    # print the recorded head

Exit code is review.py's exit code (0 approve, 2 request_changes/prelint fail,
3 not reviewed), so callers keep the existing behaviour. When the recorded head
already equals the current head, the recorded verdict is replayed: a recorded
request_changes stays exit 2 instead of being reported as a successful gate.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = os.path.join(ROOT, "state", "gate-diagnose", "reviewed.json")
REVIEW = r"D:\local-review\review.py"


def load() -> dict:
    if os.path.isfile(STATE):
        try:
            return json.load(open(STATE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save(data: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(data, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def branch_of(repo: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip() or "HEAD"


def head_of(repo: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def is_ancestor(repo: str, old: str, new: str) -> bool:
    return subprocess.run(
        ["git", "-C", repo, "merge-base", "--is-ancestor", old, new], capture_output=True
    ).returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--full", action="store_true", help="force a full MR baseline")
    ap.add_argument("--show", action="store_true", help="print the recorded reviewed head")
    ap.add_argument("--no-prelint", action="store_true")
    ap.add_argument("--timeout-min", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true", help="pass --dry-run through to review.py")
    args = ap.parse_args()

    repo = os.path.abspath(args.repo)
    data = load()
    # 键 = 仓库路径|分支：同一分支换 worktree 也能复用“上次审到哪个 head”，保证第二次起是增量
    key = "%s|%s" % (repo, branch_of(repo))
    entry = data.get(key, {})
    if not entry and data.get(repo):
        # 兼容旧记录（只有路径键）：分支相同才沿用
        legacy = data[repo]
        if legacy.get("branch") in (None, branch_of(repo)):
            entry = legacy
    last = entry.get("head")
    head = head_of(repo)

    if args.show:
        print(json.dumps({"repo": repo, "reviewed_head": last, "current_head": head,
                          "reviewed_at": entry.get("at")}, ensure_ascii=False, indent=2))
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        common = subprocess.run(["git", "-C", repo, "rev-parse", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        if not os.path.isabs(common):
            common = os.path.abspath(os.path.join(repo, common))
    except Exception:
        common = os.path.join(repo, ".git")
    # review.py must write where the fleet sidecar looks for approve artifacts:
    # <git-common-dir>/local-review/<stamp>/review.json
    out = os.path.join(common, "local-review", stamp)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    log = os.path.join(ROOT, "state", "gate-diagnose", "gate-%s.log" % stamp)

    cmd = [sys.executable, REVIEW, "--repo", repo, "--json", "--out", out,
           "--timeout", str(args.timeout_min)]
    recorded_exit = entry.get("exit")
    if last and last == head and not args.full and recorded_exit in (0, 2):
        # The recorded head already has a verdict: replay it instead of
        # returning success. A request_changes head must stay request_changes
        # until the code changes or the caller forces --full.
        if recorded_exit == 2:
            print("recorded review for the current head (%s) is request_changes (exit 2)" % head[:8])
            print("use --full to re-review the whole MR anyway")
            return 2
        print("nothing to review: the recorded head already equals the current head (%s)" % head[:8])
        print("use --full to re-review the whole MR anyway")
        return 0
    # A legacy record without an exit (recorded before verdicts were stored)
    # must not be read as an approve: re-review the head as a full baseline.
    incremental = (bool(last) and not args.full and last != head
                   and is_ancestor(repo, last, head))
    if incremental:
        cmd += ["--since", last]
    else:
        cmd += ["--base", "auto"]
    if not args.no_prelint:
        cmd.append("--prelint")
    if args.dry_run:
        cmd.append("--dry-run")

    print("mode=%s %s" % ("incremental" if incremental else "full",
                          ("since %s" % last[:8]) if incremental else "base auto"))
    print("out=%s" % out)
    with open(log, "w", encoding="utf-8") as fh:
        rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)

    # Record the head only when the review actually ran to a verdict (0 approve,
    # 2 request_changes). Exit 3 means it never reviewed, so the next run must
    # still cover this head.
    if rc in (0, 2) and os.path.isdir(out) and not args.dry_run:
        data[key] = {"head": head, "at": datetime.now().isoformat(timespec="seconds"),
                     "branch": branch_of(repo),
                     "exit": rc, "mode": "incremental" if incremental else "full"}
        save(data)
    print("review_exit=%d log=%s" % (rc, log))
    return rc


if __name__ == "__main__":
    sys.exit(main())
