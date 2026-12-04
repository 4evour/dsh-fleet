"""T203 follow-up: `fleetd send --queue` parsing and `mr_watch --watch` compat."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
FLEETD = TOOLS / "fleetd.py"
sys.path.insert(0, str(TOOLS))
import fleet_watch  # noqa: E402
import mr_watch  # noqa: E402


class SendQueueParsingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "fleetcord"
        self.home.mkdir()
        self.targets = self.root / "targets.json"
        self.targets.write_text(json.dumps({"lead": "session-test-lead-000000000000"}), encoding="utf-8")
        self.env = dict(os.environ)
        self.env.update({
            "FLEET_HOME": str(self.home),
            "FLEET_TARGETS": str(self.targets),
            "FLEET_DSH_URL": "http://127.0.0.1:1",
            "DSH_HOME": str(self.root),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        })
        self.env.pop("DSH_WEB_URL", None)

    def run_send(self, *args):
        return subprocess.run(
            [sys.executable, str(FLEETD), "send", *args],
            env=self.env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30,
        )

    def queue(self):
        path = self.home / "relay-queue.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_queue_flag_after_text_is_not_part_of_the_message(self):
        completed = self.run_send("lead", "hello", "--queue")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        records = self.queue()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["text"], "hello")
        self.assertNotIn("--queue", records[0]["text"])

    def test_queue_flag_before_text_works_too(self):
        completed = self.run_send("lead", "--queue", "hello")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        records = self.queue()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["text"], "hello")


class MrWatchCompatTest(unittest.TestCase):
    def test_watch_is_resident_not_once(self):
        args = mr_watch.translate(["--mr", "a!1", "--watch", "--json"])
        self.assertEqual(args, ["--object", "mr=a!1", "--json"])
        self.assertNotIn("--once", args)

    def test_once_is_one_shot(self):
        args = mr_watch.translate(["--mr", "a!1", "--once"])
        self.assertEqual(args, ["--object", "mr=a!1", "--once"])

    def test_once_wins_when_both_are_given(self):
        self.assertEqual(mr_watch.translate(["--watch", "--once"]), ["--once"])
        self.assertEqual(mr_watch.translate(["--once", "--watch"]), ["--once"])

    def test_mr_file_expands_objects(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "mrs.json"
            path.write_text(json.dumps([{"project": "a/b", "iid": 7}, "c/d!9"]), encoding="utf-8")
            args = mr_watch.translate(["--mr-file", str(path), "--watch"])
        self.assertEqual(args, ["--object", "mr=a/b!7", "--object", "mr=c/d!9"])


if __name__ == "__main__":
    unittest.main()


class FleetWatchCompatTest(unittest.TestCase):
    def test_watch_is_resident_not_once(self):
        self.assertEqual(fleet_watch.translate(["--watch", "--json"]), ["--json"])
        self.assertEqual(fleet_watch.translate(["--watch", "--stale-minutes", "1"]),
                         ["--stale-minutes", "1"])

    def test_once_is_one_shot(self):
        self.assertEqual(fleet_watch.translate(["--once", "--json"]), ["--json", "--once"])
        self.assertEqual(fleet_watch.translate(["--watch", "--once"]), ["--once"])
