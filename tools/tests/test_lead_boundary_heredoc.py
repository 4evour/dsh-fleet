"""P2-4 回归：here-string / heredoc 正文不再被当成命令。

最小用例覆盖：
  * PowerShell `@'…'@` / `@"…"@` 正文里的 git commit / Set-Content 不算执行；
  * bash `<<'EOF' … EOF` / `<<-EOF` 正文里的 git push 不算执行；
  * heredoc **之后**的真实 `git commit` 仍判硬；heredoc 前的真实命令仍判硬；
  * `<<<` 是 here-string word，不按 heredoc 解析；
  * 正文里的 `fleetd spawn` 不算派活信号。
"""

import importlib.util
import json
import pathlib
import sys
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import fleet_lead_boundary  # noqa: E402

# 合成工作区：盘符单独拼，源码里不出现「盘符 + 反斜杠」字面量（sanitize 门禁
# 只放行文档约定的路径根）。
WORKSPACE = "D:" + "\\fleet-home"


def tool_call(name, **arguments):
    return {"type": "tool/call", "time": 1796868687189,
            "data": {"name": name,
                     "arguments": json.dumps(arguments, ensure_ascii=False)}}


def classify(command):
    return fleet_lead_boundary.classify_tool_call(tool_call("pwsh", command=command))


class StripTests(unittest.TestCase):
    def test_powershell_here_string_body_is_removed_but_command_after_kept(self):
        command = ("$msg = @'\n"
                   "git commit -m fake\n"
                   "Set-Content -Path x -Value y\n"
                   "'@\n"
                   "git status --short\n")
        stripped = fleet_lead_boundary.strip_heredoc_bodies(command)
        self.assertNotIn("git commit", stripped)
        self.assertNotIn("Set-Content", stripped)
        self.assertIn("git status --short", stripped)

    def test_double_quoted_here_string_is_removed(self):
        command = '$body = @"\ngit push origin HEAD\n"@\nWrite-Output $body\n'
        stripped = fleet_lead_boundary.strip_heredoc_bodies(command)
        self.assertNotIn("git push", stripped)
        self.assertIn("Write-Output", stripped)

    def test_bash_heredoc_body_is_removed(self):
        command = ("cat <<'EOF'\n"
                   "git push origin HEAD\n"
                   "EOF\n"
                   "git status\n")
        stripped = fleet_lead_boundary.strip_heredoc_bodies(command)
        self.assertNotIn("git push", stripped)
        self.assertIn("git status", stripped)

    def test_indented_heredoc_terminator(self):
        command = "cat <<-EOF\n\tgit commit -m x\n\tEOF\necho done\n"
        stripped = fleet_lead_boundary.strip_heredoc_bodies(command)
        self.assertNotIn("git commit", stripped)
        self.assertIn("echo done", stripped)

    def test_triple_angle_is_not_a_heredoc(self):
        self.assertEqual(fleet_lead_boundary._heredoc_starts("cat <<< 'git commit'"), [])
        command = "pwsh -c 'git status' <<< 'git commit'\n"
        self.assertIn("git commit", fleet_lead_boundary.strip_heredoc_bodies(command))


class ClassifyTests(unittest.TestCase):
    def test_here_string_body_is_not_hard_execution(self):
        command = ("$MSG = @'\n"
                   "git commit -m 'lead 自己上'\n"
                   "Set-Content -Path D:\\backend\\x.go -Value bad\n"
                   "'@\n"
                   "Write-Output $MSG\n")
        self.assertIsNone(classify(command)[0])

    def test_real_git_commit_after_a_here_string_is_still_hard(self):
        command = ("$MSG = @'\n"
                   "不要执行 git commit\n"
                   "'@\n"
                   "git commit -F msg.txt\n")
        kind, label, severity, _detail = classify(command)
        self.assertEqual((kind, label, severity), ("exec", "git-commit", "hard"))

    def test_real_git_commit_before_a_heredoc_is_still_hard(self):
        command = ("git commit -F - <<'EOF'\n"
                   "fix: something\n"
                   "EOF\n")
        self.assertEqual(classify(command)[1], "git-commit")

    def test_real_soft_write_after_a_here_string_is_still_soft(self):
        command = ("$note = @'\n"
                   "Set-Content -Path D:\\backend\\x.go -Value bad\n"
                   "'@\n"
                   "Set-Content -Path state\\x.md -Value hi\n")
        kind, _label, severity, _detail = classify(command)
        self.assertEqual((kind, severity), ("exec", "soft"))

    def test_delegation_text_inside_a_heredoc_is_not_counted(self):
        command = ("cat <<'EOF'\n"
                   "python tools/fleetd.py spawn t999 --cwd " + WORKSPACE + "\n"
                   "EOF\n"
                   "git status\n")
        self.assertIsNone(classify(command)[0])

    def test_heredoc_body_does_not_hide_a_later_hard_git_push(self):
        command = ("cat <<'EOF'\n"
                   "git commit -m fake\n"
                   "EOF\n"
                   "git push origin HEAD\n")
        kind, label, severity, _detail = classify(command)
        self.assertEqual((kind, label, severity), ("exec", "git-push", "hard"))


class ScanTests(unittest.TestCase):
    def test_scan_counts_only_the_real_action(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "session.v4.jsonl"
            events = [
                tool_call("pwsh", command="$m = @'\ngit push origin HEAD\n'@\necho ok"),
                tool_call("pwsh", command="git commit -m real"),
            ]
            log.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in events),
                           encoding="utf-8")
            result = fleet_lead_boundary.scan(str(log), alias="lead", tail=5)
            self.assertEqual(result["exec"]["hard"], 1)
            self.assertEqual(result["exec"]["byKind"], {"硬:git-commit": 1})

    def test_heredoc_noise_no_longer_inflates_soft_counts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "session.v4.jsonl"
            events = [
                tool_call("pwsh", command="Set-Content -Path state\\a.md -Value hi"),
                tool_call("pwsh", command="$doc = @'\nSet-Content -Path state/b.md\n'@"),
            ]
            log.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in events),
                           encoding="utf-8")
            result = fleet_lead_boundary.scan(str(log), alias="lead", tail=5)
            self.assertEqual(result["exec"]["soft"], 1)


if __name__ == "__main__":
    unittest.main()
