#!/usr/bin/env python3
"""Play a backend MR's `deploy-test-k8s` job with an overridden frontend branch.

Usage:
  python tools/deploy-preview.py --mr 1281 --frontend-branch feature/4050-m1-basic-delete
  python tools/deploy-preview.py --mr 1282 --frontend-branch fix/4072-cert-empty-state
  python tools/deploy-preview.py --mr 1281 --show          # just report pipeline/job state

The deploy job is `when: manual` on the MR pipeline; playing it with
`job_variables_attributes` overrides `PREVIEW_FRONTEND_BRANCH` for that run only,
so the preview environment runs "backend = MR head + frontend = given branch"
without merging either MR (see docs/dev-deploy-verify.md).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request

PROJECT = 784
DEPLOY_JOB = "deploy-test-k8s"


def credentials() -> tuple[str, str]:
    """(host, token) from the backend worktree's origin URL."""
    url = subprocess.run(
        ["git", "-C", r"D:\backend\.wt-m1", "remote", "get-url", "origin"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    match = re.match(r"https?://([^@/]+)@([^/]+)/", url)
    if not match:
        raise SystemExit("cannot parse origin url")
    return match.group(2), match.group(1).split(":")[-1]


class Api:
    def __init__(self, host: str, token: str) -> None:
        self.base = "https://%s/api/v4" % host
        self.headers = {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}

    def request(self, method: str, path: str, payload: dict | None = None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=self.headers)
        try:
            body = urllib.request.urlopen(req, timeout=60).read().decode()
        except urllib.error.HTTPError as error:
            raise SystemExit("HTTP %d %s: %s" % (error.code, path, error.read(300).decode("utf-8", "replace")))
        return json.loads(body) if body.strip() else {}

    def get(self, path: str):
        return self.request("GET", path)

    def post(self, path: str, payload: dict | None = None):
        return self.request("POST", path, payload or {})


def pipeline_of(api: Api, mr: int) -> dict:
    mr_data = api.get("/projects/%d/merge_requests/%d" % (PROJECT, mr))
    pipeline = mr_data.get("head_pipeline") or {}
    if not pipeline.get("id"):
        raise SystemExit("MR !%d has no head pipeline yet" % mr)
    return pipeline


def deploy_job(api: Api, pipeline_id: int) -> dict | None:
    for job in api.get("/projects/%d/pipelines/%d/jobs" % (PROJECT, pipeline_id)):
        if job["name"] == DEPLOY_JOB:
            return job
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mr", type=int, required=True)
    parser.add_argument("--frontend-branch")
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()

    host, token = credentials()
    api = Api(host, token)
    pipeline = pipeline_of(api, args.mr)
    job = deploy_job(api, pipeline["id"])
    if job is None:
        raise SystemExit("pipeline %d has no %s job" % (pipeline["id"], DEPLOY_JOB))

    print("MR !%d pipeline %d (%s) · job %d (%s)"
          % (args.mr, pipeline["id"], pipeline["status"], job["id"], job["status"]))
    if args.show:
        return 0

    if not args.frontend_branch:
        raise SystemExit("--frontend-branch is required to deploy")

    payload = {"job_variables_attributes": [
        {"key": "PREVIEW_FRONTEND_BRANCH", "value": args.frontend_branch},
    ]}
    # 已经跑过（success）的部署要重跑才能换前端分支；manual/created 直接 play。
    if job["status"] == "success":
        played = api.post("/projects/%d/jobs/%d/retry" % (PROJECT, job["id"]), payload)
    elif job["status"] in ("manual", "created", "failed", "canceled"):
        played = api.post("/projects/%d/jobs/%d/play" % (PROJECT, job["id"]), payload)
    else:
        print("job is %s; not playing" % job["status"])
        return 0
    print("played -> status=%s url=%s" % (played.get("status"), played.get("web_url")))
    print("environment: https://mr-%d.preview.fofa.dev  (backend = MR head, frontend = %s)"
          % (args.mr, args.frontend_branch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
