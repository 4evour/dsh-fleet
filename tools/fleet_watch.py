#!/usr/bin/env python
"""fleet_watch — 兼容薄包装：请改用 `python tools\\fleetd.py watch`。

T179 把「盯 GitLab」内化成 fleetd 的第一类能力：
  tools/fleet_adapters/gitlab.py（只读 adapter）+ tools/fleet_events.py（事件层）+ fleetd watch（入口）
本文件只做参数转译，方便旧脚本继续跑：

    fleet_watch.py --once --json      →  fleetd watch --once --json
    fleet_watch.py --stale-minutes 1  →  原样转发
    fleet_watch.py --notify           →  fleetd watch --notify [lead]
"""
import subprocess
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
FLEETD = TOOL_DIR / "fleetd.py"


def translate(argv):
    """Translate legacy args; `--watch` is resident (drop), `--once` is one-shot."""
    argv = list(argv)
    translated = []
    once = False
    for arg in argv:
        if arg == "--watch":
            continue
        if arg == "--once":
            once = True
            continue
        translated.append(arg)
    if once:
        translated.append("--once")
    return translated


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    translated = translate(argv)
    print("fleet_watch: 兼容包装 → fleetd watch（建议直接使用 python tools\\fleetd.py watch）", file=sys.stderr)
    return subprocess.run([sys.executable, str(FLEETD), "watch", *translated]).returncode


if __name__ == "__main__":
    sys.exit(main())
