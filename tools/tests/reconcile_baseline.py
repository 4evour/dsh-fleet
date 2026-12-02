#!/usr/bin/env python
"""Reconcile a replayed state.json against a baseline (the live 7 cards).

Compares only the fields the task table owns: id, title, status, round,
workerSessionId, acceptance. Extra cards in the replay are reported but do not
fail the reconciliation (they are reports the baseline never saw); missing cards
and field mismatches fail with exit 1.

Usage:
  python tools/tests/reconcile_baseline.py --baseline <state.backup.json> --actual <replayed.json>
"""
import argparse
import json
import sys

FIELDS = ("title", "status", "round", "workerSessionId", "acceptance")


def load_tasks(path):
    with open(path, "r", encoding="utf-8") as handle:
        state = json.load(handle)
    tasks = state.get("tasks")
    if not isinstance(tasks, list):
        raise SystemExit("%s: no tasks array" % path)
    return {task["id"]: task for task in tasks if isinstance(task, dict) and isinstance(task.get("id"), str)}


def normalized(task):
    acceptance = task.get("acceptance") or {}
    return {
        "title": task.get("title"),
        "status": task.get("status"),
        "round": task.get("round", 1),
        "workerSessionId": task.get("workerSessionId") or "",
        "acceptance": {
            "passed": acceptance.get("passed", 0),
            "failed": acceptance.get("failed", 0),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="backed-up live state.json")
    parser.add_argument("--actual", required=True, help="state.json produced by a fresh replay")
    parser.add_argument(
        "--explain-empty-worker",
        action="store_true",
        help="count baseline workerSessionId='' -> replay UUID as explained (older parser had no bare-UUID rule)",
    )
    args = parser.parse_args()
    baseline = load_tasks(args.baseline)
    actual = load_tasks(args.actual)
    missing = sorted(set(baseline) - set(actual))
    extras = sorted(set(actual) - set(baseline))
    mismatches = []
    explained = []
    for task_id in sorted(set(baseline) & set(actual)):
        want = normalized(baseline[task_id])
        got = normalized(actual[task_id])
        for field in FIELDS:
            if want[field] == got[field]:
                continue
            if (args.explain_empty_worker and field == "workerSessionId"
                    and want[field] == "" and got[field] != ""):
                explained.append((task_id, field, want[field], got[field]))
                continue
            mismatches.append((task_id, field, want[field], got[field]))
    for task_id in sorted(set(baseline) & set(actual)):
        got = normalized(actual[task_id])
        bad = any(item[0] == task_id for item in mismatches)
        mark = "DIFF" if bad else "OK "
        print("%s %s  %-14s round=%s worker=%s  ✅%s/❌%s  %s" % (
            mark,
            task_id,
            got["status"],
            got["round"],
            got["workerSessionId"] or "-",
            got["acceptance"]["passed"],
            got["acceptance"]["failed"],
            got["title"],
        ))
    for task_id, field, want, got in mismatches:
        print("MISMATCH %s.%s baseline=%r actual=%r" % (task_id, field, want, got))
    for task_id, field, want, got in explained:
        print("EXPLAINED %s.%s baseline=%r actual=%r (baseline predates the bare-UUID 会话 rule)"
              % (task_id, field, want, got))
    for task_id in missing:
        print("MISSING %s (baseline only): %s" % (task_id, baseline[task_id].get("title")))
    for task_id in extras:
        task = actual[task_id]
        print("EXTRA   %s (replay only): %s" % (task_id, task.get("title")))
    print(
        "reconcile: baseline=%d actual=%d matched=%d mismatched=%d explained=%d missing=%d extra=%d"
        % (len(baseline), len(actual), len(set(baseline) & set(actual)), len(mismatches),
           len(explained), len(missing), len(extras))
    )
    if mismatches or missing:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS (baseline fields match or are explained; extras are explained in the report)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
