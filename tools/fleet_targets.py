#!/usr/bin/env python3
"""Validate or initialise the Fleet watch workspace registry (``targets.json``).

The resident ``fleetd watch`` loop reads a per-machine registry from
``<state>/fleet_watch/targets.json``. That file is runtime state: it holds local
absolute paths, bound session aliases and the MRs to poll, so it never belongs
in git. This tool keeps the *shape* in the repository
(``examples/targets.example.json``) and writes the *instance* to local state.

Usage::

    python tools/fleet_targets.py validate <targets.json> [--json] [--strict]
    python tools/fleet_targets.py init [--template PATH] [--dest PATH] [--force] [--json]

Exit codes: ``0`` valid / written, ``1`` invalid / refused to overwrite.
"""

import argparse
import json
import math
import os
import re
import sys
import tempfile

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOL_DIR)
DEFAULT_TEMPLATE = os.path.join(REPO_ROOT, "examples", "targets.example.json")

TOP_LEVEL_KEYS = {"workspaces", "stale_minutes", "beat_notify"}
# Heartbeat notification policy written by `fleetd beat --config` and read by
# `fleetd watch`. Canonical values plus the aliases fleetd normalizes; the
# cross-module test `test_beat_notify_contract_matches_fleetd` keeps the two
# lists identical.
BEAT_NOTIFY_VALUES = ("off", "dead-only", "all")
BEAT_NOTIFY_ALIASES = {
    "off": "off", "none": "off", "no": "off", "0": "off", "false": "off",
    "disable": "off", "disabled": "off", "mute": "off", "dnd": "off",
    "dead-only": "dead-only", "dead_only": "dead-only", "only-dead": "dead-only",
    "only_dead": "dead-only", "dead": "dead-only",
    "all": "all", "on": "all", "1": "all", "true": "all", "verbose": "all",
}
WORKSPACE_KEYS = {
    "name",
    "path",
    "session",
    "worker",
    "mrs",
    "notify",
    "heartbeat_minutes",
    "review_gate",
    "deploy_branch",
}
MR_KEYS = {"project", "iid"}
DEFAULT_CONFIG_PATH = os.path.join("~", ".config", "fleetcord", "config.json")
CONFIG_ENV = "FLEET_CONFIG"

# A fleetd alias or a DSH session id: no spaces, slashes or backslashes, so a
# value that looks like a filesystem path can never silently become a target.
ALIAS_OR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
# GitLab project path: at least one namespace plus a project, no scheme/host.
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+\Z")
PLACEHOLDER_RE = re.compile(r"^<[^<>\r\n\0]+>\Z")
DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
# The watch consumer formats this value into `mr=<project>!<iid>` and
# `gitlab.parse_object` accepts ASCII digits only. Keep the contract identical
# here so a registry cannot validate while the watcher rejects the same value.
IID_RE = re.compile(r"[0-9]+\Z")


def _is_number(value):
    """True for real finite numbers; ``bool`` is not a number here."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_text(value):
    return isinstance(value, str) and value.strip() != ""


def _has_control(value):
    """Newlines / NUL inside a scalar break path and API consumers downstream."""
    return any(char in value for char in "\r\n\0")


def _is_placeholder(value):
    return isinstance(value, str) and bool(PLACEHOLDER_RE.match(value.strip()))


def _is_absolute_path(value):
    return (
        value.startswith("/")
        or value.startswith("\\\\")
        or bool(DRIVE_PATH_RE.match(value))
    )


def _is_comment_key(key):
    """``_doc`` / ``$schema`` style keys are documentation, not configuration."""
    return key.startswith("_") or key.startswith("$")


def _check_unknown_keys(where, mapping, known, warnings):
    for key in mapping:
        if key in known or _is_comment_key(key):
            continue
        warnings.append("%s.%s: 未知字段（已忽略）" % (where, key))


def _validate_name(ws, where, seen_names, errors, warnings):
    name = ws.get("name")
    if not _is_text(name):
        errors.append("%s.name: 必填，且必须是非空字符串" % where)
        return
    if _is_placeholder(name):
        warnings.append("%s.name: 仍是占位符 %r" % (where, name))
        return
    if _has_control(name):
        errors.append("%s.name: 不能包含换行或 NUL" % where)
        return
    if len(name) > 120:
        errors.append("%s.name: 超过 120 个字符" % where)
        return
    if name in seen_names:
        warnings.append("%s.name: 与 %s 重名（显示会混淆）" % (where, seen_names[name]))
    else:
        seen_names[name] = where


def _validate_path(ws, where, errors, warnings):
    path = ws.get("path")
    if not _is_text(path):
        errors.append("%s.path: 必填，且必须是非空字符串（本机绝对路径）" % where)
        return
    if _is_placeholder(path):
        warnings.append("%s.path: 仍是占位符 %r，使用前换成真实路径" % (where, path))
        return
    if any(char in path for char in "\r\n\0"):
        errors.append("%s.path: 不能包含换行或 NUL" % where)
        return
    if path.startswith("~"):
        warnings.append(
            "%s.path: 以 ~ 开头，watch 不会展开；请写完整的绝对路径" % where
        )
    elif not _is_absolute_path(path):
        warnings.append("%s.path: 看起来不是绝对路径（%r）" % (where, path))


def _validate_alias_field(ws, where, field, required, errors, warnings):
    if field not in ws:
        if required:
            errors.append("%s.%s: 必填字段缺失（fleetd 别名或 session id）" % (where, field))
        return
    value = ws[field]
    if not _is_text(value):
        errors.append("%s.%s: 必须是非空字符串（fleetd 别名或 session id）" % (where, field))
        return
    if _is_placeholder(value):
        warnings.append("%s.%s: 仍是占位符 %r" % (where, field, value))
        return
    if _has_control(value):
        errors.append("%s.%s: 不能包含换行或 NUL" % (where, field))
        return
    if not ALIAS_OR_ID_RE.match(value):
        errors.append(
            "%s.%s: %r 不是合法的别名/session id（不能含空格、斜杠或反斜杠）"
            % (where, field, value)
        )


def _validate_iid(value):
    """Return the canonical positive int, or ``None``.

    Strings must be raw ASCII digits: ``" 12"`` would survive validation but
    ``gitlab.parse_object`` would reject the ``mr=...! 12`` spec built from it.
    Unicode digits such as ``"²"`` are rejected instead of reaching ``int()``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and IID_RE.fullmatch(value):
        number = int(value)
        return number if number > 0 else None
    return None


def _validate_mrs(ws, where, seen_mrs, errors, warnings):
    mrs = ws.get("mrs")
    if mrs is None:
        return
    if not isinstance(mrs, list):
        errors.append("%s.mrs: 必须是数组" % where)
        return
    for index, mr in enumerate(mrs):
        mr_where = "%s.mrs[%d]" % (where, index)
        if not isinstance(mr, dict):
            errors.append("%s: 必须是对象 {\"project\", \"iid\"}" % mr_where)
            continue
        _check_unknown_keys(mr_where, mr, MR_KEYS, warnings)
        project = mr.get("project")
        if not _is_text(project):
            errors.append("%s.project: 必填，且必须是非空字符串" % mr_where)
            project = None
        elif _is_placeholder(project):
            warnings.append("%s.project: 仍是占位符 %r" % (mr_where, project))
            project = None
        elif not PROJECT_RE.match(project):
            errors.append(
                "%s.project: %r 必须是 namespace/project 路径（不含域名或首尾斜杠）"
                % (mr_where, project)
            )
            project = None
        iid = _validate_iid(mr.get("iid"))
        if iid is None:
            errors.append(
                "%s.iid: 必填，且必须是正整数（仅 ASCII 数字；不接受空格或全角/上标数字）"
                % mr_where
            )
        elif not isinstance(mr.get("iid"), int):
            # Normalise `"12"` / `"0012"` to `12` so `init` writes the exact
            # value `_watch_specs` will format into the MR object spec.
            mr["iid"] = iid
        if project is None or iid is None:
            continue
        key = (project, iid)
        if key in seen_mrs:
            warnings.append(
                "%s: 与 %s 重复（会重复采集同一个 MR）" % (mr_where, seen_mrs[key])
            )
        else:
            seen_mrs[key] = mr_where


def _validate_heartbeat(ws, where, errors, warnings):
    if "heartbeat_minutes" not in ws:
        return
    value = ws["heartbeat_minutes"]
    if not _is_number(value):
        errors.append("%s.heartbeat_minutes: 必须是数字（0 表示关闭）" % where)
    elif value < 0:
        errors.append("%s.heartbeat_minutes: 不能为负数" % where)
    elif value > 1440:
        warnings.append("%s.heartbeat_minutes: 超过 1440（约 24 小时），确认是否有意" % where)


def _validate_deploy_branch(ws, where, errors, warnings):
    if "deploy_branch" not in ws:
        return
    value = ws["deploy_branch"]
    if not _is_text(value):
        errors.append("%s.deploy_branch: 必须是非空字符串" % where)
    elif _has_control(value):
        errors.append("%s.deploy_branch: 不能包含换行或 NUL" % where)
    elif _is_placeholder(value):
        warnings.append("%s.deploy_branch: 仍是占位符 %r" % (where, value))


def _validate_review_gate(ws, where, errors):
    if "review_gate" not in ws:
        return
    if not isinstance(ws["review_gate"], bool):
        errors.append(
            "%s.review_gate: 必须是布尔值（false = 关闭本地 review 缺失检查）" % where
        )


def _validate_workspaces(workspaces, errors, warnings):
    seen_names = {}
    seen_mrs = {}
    for index, ws in enumerate(workspaces):
        where = "workspaces[%d]" % index
        if not isinstance(ws, dict):
            errors.append("%s: 必须是对象" % where)
            continue
        _check_unknown_keys(where, ws, WORKSPACE_KEYS, warnings)
        _validate_name(ws, where, seen_names, errors, warnings)
        _validate_path(ws, where, errors, warnings)
        _validate_alias_field(ws, where, "session", True, errors, warnings)
        _validate_alias_field(ws, where, "worker", False, errors, warnings)
        _validate_alias_field(ws, where, "notify", False, errors, warnings)
        _validate_mrs(ws, where, seen_mrs, errors, warnings)
        _validate_heartbeat(ws, where, errors, warnings)
        _validate_review_gate(ws, where, errors)
        _validate_deploy_branch(ws, where, errors, warnings)


def validate_targets(data):
    """Validate a decoded registry; returns ``{errors, warnings, workspaces}``."""
    errors = []
    warnings = []
    if not isinstance(data, dict):
        errors.append("根节点必须是 JSON 对象")
        return {"errors": errors, "warnings": warnings, "workspaces": 0}

    for key in data:
        if key not in TOP_LEVEL_KEYS and not _is_comment_key(key):
            warnings.append("%s: 未知顶层字段（已忽略）" % key)

    workspaces = data.get("workspaces")
    count = 0
    if workspaces is None:
        errors.append("缺少必填字段 workspaces")
    elif not isinstance(workspaces, list):
        errors.append("workspaces: 必须是数组")
    elif not workspaces:
        warnings.append("workspaces: 为空，watch 不会采集任何工作区")
    else:
        count = len(workspaces)
        _validate_workspaces(workspaces, errors, warnings)

    if "stale_minutes" in data:
        stale = data["stale_minutes"]
        if not _is_number(stale):
            errors.append("stale_minutes: 必须是数字")
        elif stale <= 0:
            errors.append("stale_minutes: 必须大于 0")

    if "beat_notify" in data:
        policy = data["beat_notify"]
        if not isinstance(policy, str):
            errors.append("beat_notify: 必须是字符串")
        elif policy.strip().lower() not in BEAT_NOTIFY_ALIASES:
            errors.append("beat_notify: 只接受 %s（或别名），收到 %r"
                          % ("/".join(BEAT_NOTIFY_VALUES), policy))

    return {"errors": errors, "warnings": warnings, "workspaces": count}


def load_targets(path):
    """Read a UTF-8 (BOM tolerated by fleetd) JSON registry."""
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def validate_file(path, strict=False):
    path = os.path.abspath(os.path.expanduser(str(path)))
    result = {
        "ok": False,
        "path": path,
        "workspaces": 0,
        "errors": [],
        "warnings": [],
    }
    try:
        data = load_targets(path)
    except OSError as exc:
        result["errors"].append("无法读取 %s：%s" % (path, exc))
        return result
    except (ValueError, UnicodeDecodeError) as exc:
        result["errors"].append("%s 不是合法 JSON：%s" % (path, exc))
        return result
    checked = validate_targets(data)
    result.update(checked)
    if strict and result["warnings"]:
        result["errors"].extend(result["warnings"])
        result["warnings"] = []
    result["ok"] = not result["errors"]
    return result


def _load_config():
    path = os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH
    try:
        with open(os.path.expanduser(path), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _config_value(config, section, key):
    value = config.get(section)
    if isinstance(value, dict):
        candidate = value.get(key)
        if candidate is not None and candidate != "":
            return candidate
    return None


def default_dest():
    """Resolve the same registry path ``fleetd watch`` reads.

    Precedence mirrors ``tools/fleetd.py``: ``FLEET_WORKSPACES_FILE`` wins,
    otherwise ``<FLEET_WORKSPACE>/state/fleet_watch/targets.json`` where
    ``FLEET_WORKSPACE`` falls back to ``config.core.workspace`` and then
    ``HOME``; ``HOME`` is ``FLEET_HOME`` / ``config.core.home`` /
    ``<DSH_HOME>/fleetcord``; ``DSH_HOME`` is ``DSH_HOME`` /
    ``config.runner.dsh_home`` / ``~/.dsh``.
    """
    override = os.environ.get("FLEET_WORKSPACES_FILE")
    if isinstance(override, str) and override.strip() != "":
        return os.path.expanduser(override.strip())

    config = _load_config()
    dsh_home = os.path.expanduser(
        str(
            os.environ.get("DSH_HOME")
            or _config_value(config, "runner", "dsh_home")
            or "~/.dsh"
        )
    )
    home = os.path.expanduser(
        str(
            os.environ.get("FLEET_HOME")
            or _config_value(config, "core", "home")
            or os.path.join(dsh_home, "fleetcord")
        )
    )
    workspace = os.path.expanduser(
        str(
            os.environ.get("FLEET_WORKSPACE")
            or _config_value(config, "core", "workspace")
            or home
        )
    )
    return os.path.join(workspace, "state", "fleet_watch", "targets.json")


def _write_json_atomic(path, data):
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    handle, temp_path = tempfile.mkstemp(
        prefix=".fleet-targets-", suffix=".tmp", dir=parent
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _print_validate(result):
    state = "OK" if result["ok"] else "FAIL"
    print(
        "%s %s（workspaces=%d, errors=%d, warnings=%d）"
        % (
            state,
            result["path"],
            result["workspaces"],
            len(result["errors"]),
            len(result["warnings"]),
        )
    )
    for message in result["errors"]:
        print("  error: %s" % message)
    for message in result["warnings"]:
        print("  warn:  %s" % message)


def _emit(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        if result.get("action") == "init" and result["ok"]:
            print("created %s（workspaces=%d）" % (result["dest"], result["workspaces"]))
            for message in result["warnings"]:
                print("  warn:  %s" % message)
            print("next: 替换占位符后运行")
            print(
                '  python tools/fleet_targets.py validate "%s" --strict'
                % result["dest"]
            )
            print("然后确认 watch 读到新配置：python tools/fleetd.py watch --once --json")
            print("（targets.json 每轮重读；改了 fleetd 代码才需要重启常驻进程。）")
        else:
            _print_validate(result)


def _cmd_validate(args):
    result = validate_file(args.path, strict=args.strict)
    result["action"] = "validate"
    _emit(result, args.json)
    return 0 if result["ok"] else 1


def _cmd_init(args):
    template = os.path.abspath(os.path.expanduser(args.template))
    dest = os.path.abspath(os.path.expanduser(args.dest or default_dest()))
    result = {
        "ok": False,
        "action": "init",
        "template": template,
        "dest": dest,
        "path": dest,
        "workspaces": 0,
        "created": False,
        "errors": [],
        "warnings": [],
    }

    if os.path.exists(dest) and not args.force:
        result["errors"].append("%s 已存在；先备份，或加 --force 覆盖" % dest)
        _emit(result, args.json)
        return 1

    try:
        data = load_targets(template)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        result["errors"].append("读取模板失败：%s" % exc)
        _emit(result, args.json)
        return 1

    # Validate and write the same object: validation normalises values (for
    # example string iids) and the file must contain exactly what was checked.
    checked = validate_targets(data)
    result["workspaces"] = checked["workspaces"]
    result["warnings"] = checked["warnings"]
    if checked["errors"]:
        result["errors"] = ["模板校验失败"] + checked["errors"]
        _emit(result, args.json)
        return 1

    try:
        _write_json_atomic(dest, data)
    except OSError as exc:
        result["errors"].append("写入 %s 失败：%s" % (dest, exc))
        _emit(result, args.json)
        return 1

    result["ok"] = True
    result["created"] = True
    _emit(result, args.json)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="fleet_targets.py",
        description="校验 / 初始化 Fleet 常驻 watch 的 targets.json（运行时配置，不进仓库）。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate", help="校验字段、类型、必填项与 notify/worker 别名形状"
    )
    validate.add_argument("path", help="要校验的 targets.json")
    validate.add_argument("--json", action="store_true", help="输出 JSON（便于 CI/脚本）")
    validate.add_argument(
        "--strict", action="store_true", help="把警告（未知字段/占位符等）也当作错误"
    )
    validate.set_defaults(func=_cmd_validate)

    init = subparsers.add_parser("init", help="把脱敏模板写到本机 state 目录")
    init.add_argument(
        "--template",
        default=DEFAULT_TEMPLATE,
        help="模板路径（默认 examples/targets.example.json）",
    )
    init.add_argument(
        "--dest",
        default=None,
        help="目标路径（默认与 fleetd watch 读取的 registry 路径一致）",
    )
    init.add_argument("--force", action="store_true", help="允许覆盖已存在的 targets.json")
    init.add_argument("--json", action="store_true", help="输出 JSON（便于 CI/脚本）")
    init.set_defaults(func=_cmd_init)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
