#!/usr/bin/env python
"""mr_watch — 兼容薄包装：请改用 `python tools\\fleetd.py watch`。

T179 之后，盯 GitLab 是 fleetd 的第一类能力（adapter + 事件层 + 卡片状态推导），
本文件只负责把老参数翻译过去，方便今天还在跑的常驻实例与其调用脚本继续工作：

    mr_watch.py --mr <proj>!<iid> --once --json   →  fleetd watch --object mr=<proj>!<iid> --once --json
    mr_watch.py --mr <proj>!<iid> --watch         →  fleetd watch --object ...（常驻，不加 --once）
    mr_watch.py --mr-file <json> --once           →  fleetd watch --object ...（逐个展开）
    mr_watch.py --notify / --interval / --dry-run →  原样转发
    mr_watch.py --stop                             →  停掉命令行含 mr_watch.py 的旧实例

`--watch` 与 `--once` 同时出现时 `--once` 优先（保持旧脚本的一次性行为）。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
FLEETD = TOOL_DIR / "fleetd.py"
LEGACY_SCRIPT = "mr_watch.py"


def _stop_legacy() -> int:
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' } | "
              "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        data = json.loads(proc.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        data = []
    if isinstance(data, dict):
        data = [data]
    me = os.getpid()
    pids = [int(item["ProcessId"]) for item in data
            if isinstance(item, dict) and LEGACY_SCRIPT in (item.get("CommandLine") or "")
            and int(item.get("ProcessId") or 0) != me]
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    print("mr_watch: stopped %d legacy instance(s): %s" % (len(pids), pids))
    return 0


def translate(argv):
    """Translate legacy `mr_watch.py` args into `fleetd watch` args.

    `--watch` means resident: it is dropped (resident is `fleetd watch`'s
    default). `--once` means one cycle and is appended at the end so it is
    parsed after the translated `--object` values. `--once` wins if both appear.
    """
    argv = list(argv)
    translated = []
    once = False
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--mr" and index + 1 < len(argv):
            translated += ["--object", "mr=" + argv[index + 1]]
            index += 2
            continue
        if arg == "--mr-file" and index + 1 < len(argv):
            try:
                data = json.loads(Path(argv[index + 1]).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise ValueError("--mr-file 读取失败：%s" % exc)
            for item in data:
                spec = item if isinstance(item, str) else "%s!%s" % (item.get("project"), item.get("iid"))
                translated += ["--object", "mr=" + spec]
            index += 2
            continue
        if arg == "--watch":
            index += 1
            continue
        if arg == "--once":
            once = True
            index += 1
            continue
        translated.append(arg)
        index += 1
    if once:
        translated.append("--once")
    return translated


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--stop" in argv:
        return _stop_legacy()
    try:
        translated = translate(argv)
    except ValueError as exc:
        print("mr_watch: %s" % exc, file=sys.stderr)
        return 2
    print("mr_watch: 兼容包装 → fleetd watch（建议直接使用 python tools\\fleetd.py watch）", file=sys.stderr)
    return subprocess.run([sys.executable, str(FLEETD), "watch", *translated]).returncode


if __name__ == "__main__":
    sys.exit(main())
