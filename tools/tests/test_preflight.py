#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""`fleetd preflight` + push 前的硬前置检查（T243）。

覆盖四类必须可验证的事：
  1. 仓库判定：非 Go 仓库 skipped（exit 0）；Go 仓库依次跑 build / vet / lint；
  2. 退出码：全绿 0、构建失败或 lint 有输出 2、工具缺失或基线取不到 3；
  3. 基线：显式 --base 优先；否则 origin/dev -> origin/main -> origin/master；
  4. push 接线：preflight 失败时既不进 review 门禁也不执行 git push；
     `--no-preflight` 打醒目警告并写入推送日志，`--no-review-gate` 不能替代它。

假 go / golangci-lint 都是临时目录里的脚本，通过 PATH 注入；PATH 里刻意不含
真实的 Go 工具链，所以「工具缺失」测的是真解析，而不是碰运气。
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TOOL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

import fleetd  # noqa: E402

# 换行单独拼：源码里不出现「字母 + 冒号 + 反斜杠」的转义组合，否则 sanitize
# 门禁的「内部路径」规则会把 YAML 片段里的换行转义误判成盘符路径。
NL = "\n"

GO_CMD = """@echo off
setlocal EnableExtensions
if "%FAKE_GO_BUILD_EXIT%"=="" set FAKE_GO_BUILD_EXIT=0
if "%FAKE_GO_VET_EXIT%"=="" set FAKE_GO_VET_EXIT=0
if not "%FAKE_GO_SLEEP%"=="" ping -n 3 127.0.0.1 >nul
if not "%FAKE_CALL_LOG%"=="" >>"%FAKE_CALL_LOG%" echo go %*
if /I "%~1"=="build" (
  echo fake go build
  echo build tail marker
  exit /b %FAKE_GO_BUILD_EXIT%
)
if /I "%~1"=="vet" (
  echo fake go vet
  exit /b %FAKE_GO_VET_EXIT%
)
exit /b 0
"""

LINT_CMD = """@echo off
setlocal EnableExtensions
if "%FAKE_LINT_EXIT%"=="" set FAKE_LINT_EXIT=0
if not "%FAKE_CALL_LOG%"=="" >>"%FAKE_CALL_LOG%" echo golangci-lint %*
if "%FAKE_LINT_EXIT%"=="0" (
  echo 0 issues.
  exit /b 0
)
echo internal/app/x.go:10:2: unused-parameter: parameter 'ctx' seems to be unused (revive)
echo level=error msg="Found 1 issues"
exit /b %FAKE_LINT_EXIT%
"""

GO_SH = """#!/bin/sh
if [ -n "$FAKE_CALL_LOG" ]; then printf 'go %s\\n' "$*" >> "$FAKE_CALL_LOG"; fi
if [ -n "$FAKE_GO_SLEEP" ]; then sleep 3; fi
case "$1" in
  build) echo "fake go build"; echo "build tail marker"; exit "${FAKE_GO_BUILD_EXIT:-0}";;
  vet) echo "fake go vet"; exit "${FAKE_GO_VET_EXIT:-0}";;
esac
exit 0
"""

LINT_SH = """#!/bin/sh
if [ -n "$FAKE_CALL_LOG" ]; then printf 'golangci-lint %s\\n' "$*" >> "$FAKE_CALL_LOG"; fi
if [ "${FAKE_LINT_EXIT:-0}" = "0" ]; then echo "0 issues."; exit 0; fi
echo "internal/app/x.go:10:2: unused-parameter: parameter 'ctx' seems to be unused (revive)"
echo 'level=error msg="Found 1 issues"'
exit "${FAKE_LINT_EXIT:-0}"
"""


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def read_json_lines(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class PreflightCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        self.bin_dir = os.path.join(self.root, "bin")
        os.makedirs(self.bin_dir)
        self.call_log = os.path.join(self.root, "calls.log")
        self.write_tool("go", GO_CMD, GO_SH)
        self.write_tool("golangci-lint", LINT_CMD, LINT_SH)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t243@example.com")
        git(self.repo, "config", "user.name", "t243")
        self.write_file("go.mod", "module example.com/t243\n\ngo 1.21\n")
        self.write_file(".golangci.yml", "run:" + NL + "  timeout: 5m" + NL)
        self.write_file("a.txt", "one\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "first")
        self.first = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.write_file("a.txt", "two\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "second")
        self.head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "update-ref", "refs/remotes/origin/dev", self.first)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self._tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    def write_file(self, name, text):
        path = os.path.join(self.repo, name)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    def write_tool(self, name, windows_body, posix_body):
        if os.name == "nt":
            path = os.path.join(self.bin_dir, name + ".cmd")
            body = windows_body.replace("\n", "\r\n")
        else:
            path = os.path.join(self.bin_dir, name)
            body = posix_body
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(body)
        if os.name != "nt":
            os.chmod(path, 0o755)
        return path

    def remove_tool(self, name):
        suffix = ".cmd" if os.name == "nt" else ""
        os.remove(os.path.join(self.bin_dir, name + suffix))

    def restricted_path(self, include_tools=True):
        """PATH 只留假工具 + git + 系统目录：真实 go/golangci-lint 不在其中。"""
        parts = [self.bin_dir] if include_tools else []
        git_exe = shutil.which("git")
        if git_exe:
            parts.append(os.path.dirname(git_exe))
            git_root = os.path.dirname(os.path.dirname(git_exe))
            for extra in ("mingw64/bin", "usr/bin"):
                candidate = os.path.join(git_root, *extra.split("/"))
                if os.path.isdir(candidate):
                    parts.append(candidate)
        if os.name == "nt":
            # 只认环境变量，不写死系统盘的盘符路径。
            system_root = os.environ.get("SystemRoot") or os.environ.get("windir")
            if system_root:
                parts.append(os.path.join(system_root, "System32"))
        else:
            parts.extend(["/usr/bin", "/bin"])
        return os.pathsep.join(dict.fromkeys(parts))

    @contextlib.contextmanager
    def fake_env(self, include_tools=True, **values):
        env = {"PATH": self.restricted_path(include_tools), "FAKE_CALL_LOG": self.call_log}
        env.update(values)
        with mock.patch.dict(os.environ, env):
            yield

    def preflight_args(self, **overrides):
        values = {"repo": self.repo, "base": None, "timeout_min": None, "json": False}
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_preflight(self, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_preflight(self.preflight_args(**overrides))
        return code, out.getvalue(), err.getvalue()

    def fake_calls(self):
        if not os.path.isfile(self.call_log):
            return []
        with open(self.call_log, encoding="utf-8") as handle:
            return [line.strip() for line in handle if line.strip()]

    def write_review_artifact(self, head, verdict="approve"):
        directory = os.path.join(
            fleetd.review_git_common_dir(self.repo), "local-review", "t243-push")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "review.json"), "w", encoding="utf-8") as handle:
            json.dump({"recommendation": verdict,
                       "target": {"head_sha": head, "base_sha": head}}, handle)
        return directory

    def make_bare_remote(self):
        bare = os.path.join(self.root, "remote.git")
        subprocess.run(["git", "init", "--bare", "-q", bare], check=True,
                       capture_output=True, text=True)
        git(self.repo, "remote", "add", "origin", bare)
        return bare

    def bare_refs(self, bare):
        proc = subprocess.run(
            ["git", "--git-dir", bare, "for-each-ref"], capture_output=True,
            text=True, encoding="utf-8", errors="replace")
        return proc.stdout.strip()


class PreflightCommandTest(PreflightCase):
    def test_all_green_returns_zero(self):
        with self.fake_env():
            code, out, err = self.run_preflight()
        self.assertEqual(code, 0, out + err)
        self.assertIn("preflight: PASS", out)
        for command in ("go build ./...", "go vet ./..."):
            self.assertIn(command, out)
        self.assertIn("--new-from-rev=" + self.first, out)
        self.assertIn("--tests=false", out)
        calls = self.fake_calls()
        self.assertTrue(any(call.startswith("go build ./...") for call in calls), calls)
        self.assertTrue(any(call.startswith("go vet ./...") for call in calls), calls)
        self.assertTrue(any("--config .golangci.yml" in call for call in calls), calls)

    def test_non_go_repo_is_skipped_with_zero(self):
        plain = os.path.join(self.root, "plain")
        os.makedirs(plain)
        with self.fake_env():
            code, out, err = self.run_preflight(repo=plain)
        self.assertEqual(code, 0, out + err)
        self.assertIn("skipped: not a Go repository", out)
        self.assertEqual(self.fake_calls(), [], "非 Go 仓库不应执行任何检查命令")

    def test_build_failure_returns_two(self):
        with self.fake_env(FAKE_GO_BUILD_EXIT="1", FAKE_LINT_EXIT="0"):
            code, out, _err = self.run_preflight()
        self.assertEqual(code, 2)
        self.assertIn("go build ./...", out)
        self.assertIn("build tail marker", out)
        self.assertIn("preflight: FAIL exit=2", out)

    def test_lint_findings_return_two(self):
        with self.fake_env(FAKE_LINT_EXIT="1"):
            code, out, _err = self.run_preflight()
        self.assertEqual(code, 2)
        self.assertIn("unused-parameter", out)
        self.assertIn("golangci-lint run", out)

    def test_missing_tool_returns_three(self):
        with self.fake_env(include_tools=False):
            code, out, _err = self.run_preflight()
        self.assertEqual(code, 3)
        self.assertIn("找不到可执行文件 go", out)

    def test_missing_lint_tool_returns_three(self):
        self.remove_tool("golangci-lint")
        with self.fake_env(FAKE_LINT_EXIT="0"):
            code, out, _err = self.run_preflight()
        self.assertEqual(code, 3)
        self.assertIn("golangci-lint", out)

    def test_missing_base_returns_three(self):
        fresh = os.path.join(self.root, "fresh")
        os.makedirs(fresh)
        git(fresh, "init", "-q")
        git(fresh, "config", "user.email", "t243@example.com")
        git(fresh, "config", "user.name", "t243")
        with open(os.path.join(fresh, "go.mod"), "w", encoding="utf-8") as handle:
            handle.write("module example.com/fresh\n")
        git(fresh, "add", "go.mod")
        git(fresh, "commit", "-q", "-m", "only")
        with self.fake_env():
            code, out, _err = self.run_preflight(repo=fresh)
        self.assertEqual(code, 3)
        for ref in ("origin/dev", "origin/main", "origin/master"):
            self.assertIn(ref, out)

    def test_explicit_base_wins(self):
        with self.fake_env():
            report = fleetd.run_preflight(self.repo, base=self.first)
        self.assertEqual(report["base"], self.first)
        self.assertEqual(report["baseRef"], self.first)
        self.assertEqual(report["exitCode"], 0)

    def test_bogus_explicit_base_returns_three(self):
        with self.fake_env():
            code, out, _err = self.run_preflight(base="no-such-ref-t243")
        self.assertEqual(code, 3)
        self.assertIn("显式基线", out)

    def test_base_falls_back_to_origin_dev(self):
        with self.fake_env():
            report = fleetd.run_preflight(self.repo)
        self.assertEqual(report["baseRef"], "origin/dev")
        self.assertEqual(report["base"], self.first)

    def test_config_flag_matches_ci_even_when_file_is_missing(self):
        os.remove(os.path.join(self.repo, ".golangci.yml"))
        with self.fake_env():
            report = fleetd.run_preflight(self.repo)
        lint = [item for item in report["commands"] if item["name"] == "lint"][0]
        self.assertIn("--config", lint["command"])
        self.assertIn(".golangci.yml", lint["command"])
        self.assertTrue(any("未找到 .golangci.yml" in note for note in report["notes"]),
                        report["notes"])

    def test_json_output_is_machine_readable(self):
        with self.fake_env():
            code, out, _err = self.run_preflight(json=True)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertFalse(data["skipped"])
        self.assertEqual(data["exitCode"], 0)
        self.assertEqual(data["base"], self.first)
        self.assertEqual(data["baseRef"], "origin/dev")
        self.assertEqual(len(data["commands"]), 3)
        for item in data["commands"]:
            self.assertEqual(item["exitCode"], 0)
            self.assertIn("durationMs", item)
            self.assertIn("display", item)

    def test_timeout_returns_three(self):
        with self.fake_env(FAKE_GO_SLEEP="1", FAKE_LINT_EXIT="0"):
            code, out, _err = self.run_preflight(timeout_min=0.01)
        self.assertEqual(code, 3)
        self.assertIn("超时", out)
        self.assertIn("后续检查未运行", out)

    def test_timeout_is_configurable(self):
        with mock.patch.dict(os.environ, {"FLEETD_PREFLIGHT_TIMEOUT_MIN": "2"}):
            self.assertEqual(fleetd.preflight_timeout_min(None), 2.0)
            self.assertEqual(fleetd.preflight_timeout_min(3.5), 3.5)
        self.assertEqual(fleetd.preflight_timeout_min(None),
                         fleetd.PREFLIGHT_TIMEOUT_MIN_DEFAULT)


class PushPreflightTest(PreflightCase):
    def push_args(self, **overrides):
        values = {"repo": self.repo, "remote": "origin", "branch": None,
                  "force_with_lease": False, "dry_run": True, "json": False,
                  "no_review_gate": False, "no_preflight": False}
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_push(self, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fleetd.command_push(self.push_args(**overrides))
        return code, out.getvalue(), err.getvalue()

    def test_preflight_failure_blocks_review_and_push(self):
        bare = self.make_bare_remote()
        self.write_review_artifact(self.head)
        with self.fake_env(FAKE_GO_BUILD_EXIT="1", FAKE_LINT_EXIT="0"):
            # review 门禁一旦被调用就让测试炸掉：preflight 必须在它之前拒绝。
            with mock.patch.object(
                    fleetd, "local_review_coverage",
                    side_effect=AssertionError("preflight 失败时不应进入 review 门禁")):
                code, _out, err = self.run_push(dry_run=False)
        self.assertEqual(code, 2, err)
        self.assertIn("preflight 未通过", err)
        self.assertIn("go build ./...", err)
        self.assertIn("build tail marker", err)
        self.assertIn("拒绝推送", err)
        self.assertEqual(self.bare_refs(bare), "", "preflight 失败时绝不能执行 git push")

    def test_missing_tool_blocks_push_with_three(self):
        self.remove_tool("golangci-lint")
        self.write_review_artifact(self.head)
        with self.fake_env(FAKE_LINT_EXIT="0"):
            code, _out, err = self.run_push(dry_run=False)
        self.assertEqual(code, 3, err)
        self.assertIn("preflight 未通过", err)
        self.assertIn("golangci-lint", err)

    def test_no_preflight_warns_and_continues(self):
        self.write_review_artifact(self.head)
        with self.fake_env(FAKE_GO_BUILD_EXIT="1", FAKE_LINT_EXIT="1"):
            code, out, err = self.run_push(no_preflight=True, dry_run=True)
        self.assertEqual(code, 0, out + err)
        self.assertIn("WARNING", err)
        self.assertIn("--no-preflight", err)
        self.assertIn("推送日志", err)
        self.assertIn("preflight 已豁免", out)
        self.assertEqual(self.fake_calls(), [], "豁免时不应执行任何检查命令")
        entries = read_json_lines(fleetd.push_log_path(self.repo))
        exempt = [item for item in entries if item.get("event") == "preflight-exempt"]
        self.assertTrue(exempt, entries)
        self.assertTrue(exempt[0]["preflight"]["exempt"])
        self.assertTrue(exempt[0]["preflight"]["skipped"])

    def test_no_preflight_still_requires_the_review_artifact(self):
        with self.fake_env():
            code, _out, err = self.run_push(no_preflight=True, dry_run=True)
        self.assertEqual(code, 2)
        self.assertIn("没有 exit 0 的本地 review 产物", err)

    def test_no_review_gate_does_not_bypass_preflight(self):
        bare = self.make_bare_remote()
        self.write_review_artifact(self.head)
        with self.fake_env(FAKE_GO_BUILD_EXIT="1", FAKE_LINT_EXIT="0"):
            code, _out, err = self.run_push(no_review_gate=True, dry_run=False)
        self.assertEqual(code, 2, err)
        self.assertIn("preflight 未通过", err)
        self.assertEqual(self.bare_refs(bare), "")

    def test_no_review_gate_semantics_unchanged(self):
        """--no-review-gate 仍只跳过 review 产物；preflight 照跑，过了就继续。"""
        with self.fake_env():
            code, out, err = self.run_push(no_review_gate=True, dry_run=True)
        self.assertEqual(code, 0, out + err)
        self.assertIn("preflight ok", out)
        self.assertTrue(self.fake_calls(), "preflight 应该实际跑过检查命令")

    def test_green_preflight_runs_before_review_and_logs(self):
        self.write_review_artifact(self.head)
        with self.fake_env():
            code, out, err = self.run_push(dry_run=True)
        self.assertEqual(code, 0, out + err)
        self.assertIn("preflight ok", out)
        calls = self.fake_calls()
        self.assertTrue(any(call.startswith("go build ./...") for call in calls), calls)
        self.assertTrue(any(call.startswith("go vet ./...") for call in calls), calls)
        self.assertTrue(any(call.startswith("golangci-lint run") for call in calls), calls)
        entries = read_json_lines(fleetd.push_log_path(self.repo))
        self.assertTrue(any(item.get("event") == "preflight-ok" for item in entries), entries)


if __name__ == "__main__":
    unittest.main()
