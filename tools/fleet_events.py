#!/usr/bin/env python
"""fleet_events — 统一事件层：只把「状态变化」变成事件，游标/去重持久化。

事件 schema（固定 6 字段）：
  {"object": "mr:<project>!<iid>", "kind": "review|pipeline|head|worker",
   "from": <旧值>, "to": <新值>, "head": <sha8>, "at": <ISO>, "evidence": <短证据>}

只产出变化：同一 object 的同一 kind，值不变就不出事件；首轮建基线（`replay=True` 才回放）。
状态文件默认 `state/fleet_watch/events_state.json`，调用方可以传入别的路径。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
DEFAULT_STATE = TOOL_DIR.parent / "state" / "fleet_watch" / "events_state.json"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_state(path: Path | str | None = None) -> dict:
    target = Path(path) if path else DEFAULT_STATE
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data.setdefault("objects", {})
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "objects": {}}


def save_state(state: dict, path: Path | str | None = None) -> None:
    target = Path(path) if path else DEFAULT_STATE
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)


def _event(obj: str, kind: str, before, after, head: str, evidence: str) -> dict:
    return {"object": obj, "kind": kind, "from": before, "to": after,
            "head": str(head or "")[:8], "at": _now(), "evidence": evidence}


def diff_facts(state: dict, facts: dict, replay: bool = False) -> list[dict]:
    """比较 facts 与该 object 的上次快照，返回「变化」事件列表（并就地更新 state）。"""
    obj = facts.get("object")
    if not obj:
        return []
    prev = state["objects"].get(obj)
    events: list[dict] = []
    head = facts.get("remote_head") or ""
    if facts.get("kind") == "mr":
        current = {
            "verdict": (facts.get("verdict") or {}).get("value"),
            "blocking": (facts.get("verdict") or {}).get("blocking"),
            "note_id": (facts.get("verdict") or {}).get("note_id"),
            "verdict_head": (facts.get("verdict") or {}).get("head_sha"),
            "verdict_stale": (facts.get("verdict") or {}).get("stale"),
            "pipeline": (facts.get("pipeline") or {}).get("status"),
            "head": head,
            "head_rel": facts.get("head_rel"),
            "local_head": facts.get("local_head"),
        }
        if prev is None and not replay:
            state["objects"][obj] = current           # 首轮只建基线
            return []
        if prev is None or replay:
            prev = {}                                 # 回放：现状全部当事件
        if current["note_id"] is not None and current["note_id"] != prev.get("note_id"):
            verdict = facts.get("verdict") or {}
            reviewed = str(current.get("verdict_head") or "")[:8] or "-"
            reviewed_raw = str(verdict.get("head_sha") or "")
            # 评审结论只能算在它实际审查的那个 head 上；旧 head 的结论不得压到新提交。
            stale = (bool(reviewed_raw) and bool(head)
                     and not head.startswith(reviewed_raw[:8])
                     and not reviewed_raw.startswith(head[:8]))
            events.append(_event(obj, "review", prev.get("verdict"), verdict.get("value"), head,
                                 f"note {verdict.get('note_id')} 阻塞{verdict.get('blocking')} "
                                 f"建议{verdict.get('suggestions')} · 评审 head {reviewed}"
                                 + (f"（评审覆盖旧 head {reviewed_raw[:8]}，当前 head 未评审）" if stale else "")))
        if current["pipeline"] is not None and current["pipeline"] != prev.get("pipeline"):
            failed = (facts.get("pipeline") or {}).get("failed") or []
            detail = "、".join(str(j.get("name")) for j in failed) or "无失败 job"
            events.append(_event(obj, "pipeline", prev.get("pipeline"), current["pipeline"], head,
                                 f"失败 job: {detail}"))
        if current["head"] != prev.get("head") or current["head_rel"] != prev.get("head_rel"):
            rel = current.get("head_rel")
            text = {"same": "一致", "ahead": "本地有未推送提交", "behind": "本地落后未拉取",
                    "diverged": "本地与远端已分叉", "offbranch": "本地不在 MR 分支"}.get(rel, str(rel))
            events.append(_event(obj, "head", prev.get("head_rel"), current.get("head_rel"), head,
                                 f"{text}（本地 {str(current.get('local_head') or '-')[:8]}）"))
        state["objects"][obj] = current
    elif facts.get("kind") in ("branch", "head"):
        pipe = (facts.get("pipeline") or {}).get("status")
        current = {"pipeline": pipe, "head": head}
        if prev is not None or replay:
            if pipe != (prev or {}).get("pipeline"):
                events.append(_event(obj, "pipeline", (prev or {}).get("pipeline"), pipe, head, ""))
        state["objects"][obj] = current
    return events


def worker_event(obj: str, alias: str, changed: bool, age_minutes: float, last_event: str,
                 last_time: str, card_status: str) -> dict | None:
    """worker 静默事件（kind=worker）：只在「刚超过阈值」时产生。"""
    if not changed:
        return None
    return _event(obj, "worker", card_status, "stalled", "-",
                  f"{alias} {int(age_minutes)} 分钟无事件（last={last_event} {last_time}，卡 {card_status}）")


def event_line(event: dict) -> str:
    return (f"[{event['kind']}] {event['object']} · {event.get('from')}→{event.get('to')}"
            f" · head {event.get('head') or '-'} · {str(event.get('at'))[11:16]}"
            + (f" · {event['evidence']}" if event.get("evidence") else ""))
