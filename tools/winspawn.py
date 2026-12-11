#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal hidden-window launcher for the Fleet sidecar tools.

Vendored 2026-11-28 from the machine-local `D:\\local-review\\winspawn.py` so
`tools/` no longer imports code from outside the repository. Only the two
functions the sidecars use are kept:

    from winspawn import run_hidden, popen_hidden

Rules (same as the upstream helper):
  * Windows: add CREATE_NO_WINDOW and a hidden STARTUPINFO (SW_HIDE) so a
    detached/background parent never pops a console window for each command;
  * never pass DETACHED_PROCESS or CREATE_NEW_CONSOLE: they override
    CREATE_NO_WINDOW and the grandchildren become visible again;
  * stdin defaults to DEVNULL (these calls are non-interactive);
  * non-Windows: plain subprocess with the caller's kwargs.
"""
from __future__ import annotations

import os
import subprocess

IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0
_FORBIDDEN_FLAGS = _DETACHED_PROCESS | _CREATE_NEW_CONSOLE


def _startupinfo():
    info = subprocess.STARTUPINFO()
    info.dwFlags |= _STARTF_USESHOWWINDOW
    info.wShowWindow = _SW_HIDE
    return info


def hidden_kwargs() -> dict:
    if not IS_WINDOWS:
        return {}
    return {"creationflags": _CREATE_NO_WINDOW, "startupinfo": _startupinfo()}


def _merge_hidden(kwargs: dict) -> dict:
    merged = dict(kwargs)
    if not IS_WINDOWS:
        return merged
    flags = int(merged.pop("creationflags", 0) or 0) | _CREATE_NO_WINDOW
    flags &= ~_FORBIDDEN_FLAGS
    merged["creationflags"] = flags
    if merged.get("startupinfo") is None:
        merged["startupinfo"] = _startupinfo()
    return merged


def run_hidden(cmd, **kwargs):
    """subprocess.run without a console window; stdin defaults to DEVNULL."""
    if "input" not in kwargs:
        kwargs.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.run(cmd, **_merge_hidden(kwargs))


def popen_hidden(cmd, **kwargs):
    """subprocess.Popen without a console window; stdin defaults to DEVNULL."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.Popen(cmd, **_merge_hidden(kwargs))
