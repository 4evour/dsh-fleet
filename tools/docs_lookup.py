#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FOFA 百科检索（只读）：索引标题/摘要 + 本地仓库 docs 正文 grep。

数据源
  1) state/knowledge-lighthouse/index.md  —— 80 条分类索引（K01–K80）的标题与摘要
  2) $LIGHTHOUSE_REPO/docs/**/*.md   —— 百科仓库正文（只读扫描，不写任何文件）

用法
  python tools\\docs_lookup.py "doris 超时"
  python tools\\docs_lookup.py cert --top 5
  python tools\\docs_lookup.py "error code" --json
  python tools\\docs_lookup.py 凭据 --raw-only          # 只输出 /raw URL，便于贴任务书

排序（先比覆盖，再比字段）
  命中全部关键词的排在只命中部分词的前面；同一覆盖率内按 标题 > 摘要 > 正文；
  同层再比命中词数与正文出现次数。单关键词时即 标题命中 > 摘要命中 > 正文命中。

每条输出：标题 · 仓库相对路径 · /raw URL · 一句话摘要 · 命中片段（≤120 字）。
无命中时输出建议关键词，不返回空结果装成功。

退出码：0 有命中或无命中但正常给出建议；1 索引不可读；2 命令行用法错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote

RAW_BASE = "https://book.fofa.info/raw/"
DEFAULT_REPO = Path(
    os.environ.get("LIGHTHOUSE_REPO") or Path.home() / "project-lighthouse"
)
DEFAULT_INDEX = (
    Path(__file__).resolve().parent.parent
    / "state"
    / "knowledge-lighthouse"
    / "index.md"
)
TIER_LABELS = [
    "标题命中·全中",
    "摘要命中·全中",
    "正文命中·全中",
    "标题命中·部分",
    "摘要命中·部分",
    "正文命中·部分",
]
# 无命中时的关键词建议：先查同义词，再用索引标题里出现过的词兜底。
ALIASES = {
    "doris": ["compaction", "分区与分桶", "物化视图", "表设计", "数据仓库"],
    "超时": ["timeout", "性能", "排查", "compaction", "查询"],
    "cert": ["证书", "cert.is_valid", "cert.is_match", "TLS", "FID"],
    "证书": ["cert", "cert.is_valid", "cert.is_match", "TLS", "FID"],
    "error code": ["错误码", "状态码", "status-code", "error", "返回格式"],
    "error": ["错误码", "状态码", "返回格式", "异常"],
    "code": ["状态码", "错误码", "返回格式"],
    "凭据": ["密码", "Vaultwarden", "fail-fast", "认证", "环境变量"],
    "认证": ["凭据", "fail-fast", "登录", "401", "403"],
    "mcp": ["MCP 服务接入", "x-fofa-key", "工具注册"],
    "es": ["Elasticsearch", "索引", "历史归档"],
    "合并": ["MR", "评审", "AICR", "流水线"],
    "评审": ["AICR", "MR", "合并"],
}
FALLBACK_TERMS = [
    "doris",
    "compaction",
    "cert",
    "错误码",
    "凭据",
    "发布",
    "合并",
    "MCP",
    "环境",
    "排查",
]


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _strip_md(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"(?<!\w)[*_]([^*_]+)[*_](?!\w)", r"\1", text)
    return _collapse(text)


def clip(text: str, limit: int = 120) -> str:
    text = _strip_md(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def snippet_around(line: str, tokens: list[str], limit: int = 120) -> str:
    """从一行正文里裁出 ≤limit 字的片段，尽量包含命中的词。"""
    line = _strip_md(line)
    low = line.lower()
    positions = [low.find(t) for t in tokens if low.find(t) >= 0]
    if not positions:
        return clip(line, limit)
    pos = min(positions)
    if len(line) <= limit:
        return line
    start = max(0, pos - 16)
    end = min(len(line), start + limit)
    start = max(0, end - limit)
    piece = line[start:end].strip()
    if start > 0:
        piece = "…" + piece
    if end < len(line):
        piece = piece + "…"
    if len(piece) > limit:
        piece = piece[: limit - 1] + "…"
    return piece


def raw_url_for(path: str) -> str:
    return RAW_BASE + quote(path, safe="/")


def parse_index(index_path: Path) -> list[dict]:
    text = index_path.read_text(encoding="utf-8", errors="replace")
    entries: list[dict] = []
    section = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        heading = re.match(r"^###\s+(.+)$", line)
        if heading:
            section = _collapse(heading.group(1))
            continue
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        if not re.fullmatch(r"K\d{2}", cells[0]):
            continue
        kid, title, path_cell, summary, relation = cells[:5]
        url_match = re.search(r"https://book\.fofa\.info/raw/([^)\s]+)", path_cell)
        if not url_match:
            continue
        rel = unquote(url_match.group(1)).strip()
        if not rel:
            continue
        entries.append(
            {
                "id": kid,
                "title": _strip_md(title),
                "path": rel,
                "summary": _strip_md(summary),
                "relation": _strip_md(relation),
                "section": section,
            }
        )
    return entries


def iter_markdown(repo: Path):
    docs = repo / "docs"
    if not docs.is_dir():
        return
    for path in sorted(docs.rglob("*.md")):
        if "__pycache__" in path.parts:
            continue
        yield path


def file_title(text: str, path: Path) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return _strip_md(line[2:])
    return path.stem


def first_paragraph(text: str) -> str:
    """取正文第一段可读文字，作为没有索引条目时的摘要。"""
    buf: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("---"):
            if buf:
                break
            continue
        if s.startswith(("#", "|", "```", "<", "import ", "export ", "title:", "layout:")):
            if buf:
                break
            continue
        if re.fullmatch(r"https?://\S+", s):
            continue
        if s.startswith(">"):
            s = s.lstrip("> ").strip()
        buf.append(_strip_md(s))
        if len(" ".join(buf)) >= 120:
            break
    return clip(" ".join(buf), 120)


def load_body(repo: Path) -> dict[str, dict]:
    bodies: dict[str, dict] = {}
    for path in iter_markdown(repo):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.strip():
            continue
        rel = path.relative_to(repo).as_posix()
        heading = file_title(text, path)
        bodies[rel] = {
            "path": rel,
            "heading": heading,
            "text": text,
            "low": text.lower(),
            "lines": text.splitlines(),
            "summary": first_paragraph(text),
        }
    return bodies


def tier_for(
    tokens: list[str], title: str, summary: str, body_low: str | None
) -> tuple[int | None, list[str]]:
    title_low = title.lower()
    title_hits = [t for t in tokens if t in title_low]
    summary_hits = [t for t in tokens if t in summary.lower()]
    body_hits = [t for t in tokens if body_low is not None and t in body_low]
    # 全覆盖优先：先比"是否命中全部关键词"，同覆盖率内按 标题 > 摘要 > 正文。
    if len(title_hits) == len(tokens):
        return 0, title_hits
    if len(summary_hits) == len(tokens):
        return 1, summary_hits
    if len(body_hits) == len(tokens):
        return 2, body_hits
    if title_hits:
        return 3, title_hits
    if summary_hits:
        return 4, summary_hits
    if body_hits:
        return 5, body_hits
    return None, []


def best_snippet(body: dict, tokens: list[str]) -> str | None:
    """选一行做片段：优先命中词更全，其次更「稀有」的词（避免被 code 这类高频词带偏）。"""
    doc_counts = {t: body["low"].count(t) for t in tokens}
    best_line = ""
    best_key = (-1, -1.0, -1)
    for line in body["lines"]:
        low = line.lower()
        present = [t for t in tokens if t in low]
        if not present:
            continue
        # 稀有权重：该词在全文出现越少，命中它越有信息量。
        weight = sum(1.0 / (1 + doc_counts[t]) for t in present)
        key = (
            len(present),
            round(weight, 6),
            sum(low.count(t) for t in present),
            min(len(line), 120),
        )
        if key > best_key:
            best_key = key
            best_line = line
    if not best_line:
        return None
    return snippet_around(best_line, tokens)


def search(
    tokens: list[str], entries: list[dict], bodies: dict[str, dict], repo_ok: bool
) -> list[dict]:
    by_path: dict[str, dict] = {}
    index_paths = {e["path"] for e in entries}
    phrase = " ".join(tokens)
    has_phrase = len(tokens) > 1

    def key_of(item: dict):
        return (
            item["tier"],
            0 if item["phraseHits"] > 0 else 1,
            -len(item["matched"]) * 100000 - min(item["bodyHits"], 60),
        )

    def add(item: dict):
        old = by_path.get(item["path"])
        if old is None or key_of(item) < key_of(old):
            by_path[item["path"]] = item

    for entry in entries:
        body = bodies.get(entry["path"]) if repo_ok else None
        tier, matched = tier_for(
            tokens, entry["title"], entry["summary"], body["low"] if body else None
        )
        if tier is None:
            continue
        snippet = (best_snippet(body, tokens) if body else None) or clip(
            entry["summary"], 120
        )
        add(
            {
                "id": entry["id"],
                "title": entry["title"],
                "path": entry["path"],
                "rawUrl": raw_url_for(entry["path"]),
                "summary": entry["summary"],
                "snippet": snippet,
                "tier": tier,
                "matched": matched,
                "bodyHits": sum(body["low"].count(t) for t in tokens) if body else 0,
                "phraseHits": body["low"].count(phrase) if (body and has_phrase) else 0,
                "section": entry["section"],
                "source": "index+body" if body else "index",
            }
        )

    for rel, body in bodies.items():
        if rel in index_paths:
            continue
        tier, matched = tier_for(tokens, body["heading"], body["summary"], body["low"])
        if tier is None:
            continue
        add(
            {
                "id": "",
                "title": body["heading"],
                "path": rel,
                "rawUrl": raw_url_for(rel),
                "summary": body["summary"],
                "snippet": best_snippet(body, tokens) or body["summary"],
                "tier": tier,
                "matched": matched,
                "bodyHits": sum(body["low"].count(t) for t in tokens),
                "phraseHits": body["low"].count(phrase) if has_phrase else 0,
                "section": "",
                "source": "body",
            }
        )

    def sort_key(item: dict):
        return (
            item["tier"],
            0 if item["phraseHits"] > 0 else 1,
            -len(item["matched"]) * 1000 - min(item["bodyHits"], 60),
            len(item["path"]),
        )

    return sorted(by_path.values(), key=sort_key)


def suggest(tokens: list[str], entries: list[dict]) -> list[str]:
    out: list[str] = []
    for token in tokens:
        for word in ALIASES.get(token, []):
            if word not in out:
                out.append(word)
    corpus = " ".join((e["title"] + " " + e["summary"]).lower() for e in entries)
    for term in FALLBACK_TERMS:
        if term not in out and term.lower() in corpus:
            out.append(term)
    return out[:6]


def format_text(query: str, all_hits: list[dict], top: int, entries: list[dict],
                bodies: int, suggestions: list[str], raw_only: bool) -> str:
    hits = all_hits[:top]
    if not all_hits:
        lines = [f"未命中：{query}", f"已检索 index.md 的 {len(entries)} 条索引 + 本地 {bodies} 篇 md 正文"]
        if suggestions:
            lines.append("建议关键词：" + " / ".join(suggestions))
        lines.append('提示：关键词可换同义词或拆开试，如 python tools\\docs_lookup.py "compaction 积压" --top 5')
        return "\n".join(lines)

    if raw_only:
        return "\n".join(hit["rawUrl"] for hit in hits)

    counts = {tier: 0 for tier in range(6)}
    for hit in all_hits:
        counts[hit["tier"]] += 1
    tier_desc = "，".join(
        f"{TIER_LABELS[t]} {counts[t]}" for t in range(6) if counts[t]
    )
    shown = len(hits)
    if shown < len(all_hits):
        head = f"查询：{query} · 命中 {len(all_hits)} 条，显示前 {shown} 条（{tier_desc}）"
    else:
        head = f"查询：{query} · 命中 {len(all_hits)} 条（{tier_desc}）"
    out = [
        head,
        f"数据源：index.md {len(entries)} 条 + 本地仓库 {bodies} 篇 md 正文（只读）",
        "",
    ]
    for i, hit in enumerate(hits, 1):
        label = TIER_LABELS[hit["tier"]]
        kid = f"{hit['id']} · " if hit["id"] else ""
        out.append(f"{i}. [{label}] {kid}{hit['title']}")
        out.append(f"   路径：{hit['path']}")
        out.append(f"   /raw：{hit['rawUrl']}")
        out.append(f"   摘要：{hit['summary'] or '（索引无摘要）'}")
        out.append(f"   片段：{hit['snippet']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(
        prog="docs_lookup.py",
        description="FOFA 百科检索：index.md 标题/摘要 + 本地仓库 docs 正文 grep（只读）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "排序：命中全部关键词 > 只命中部分词；同覆盖率内 标题 > 摘要 > 正文。\n"
            "单关键词即：标题命中 > 摘要命中 > 正文命中。\n"
            "无命中时给出建议关键词。--raw-only 只输出 /raw URL。\n"
            "环境变量 LIGHTHOUSE_REPO 可覆盖本地仓库路径（默认 ~/project-lighthouse）。"
        ),
    )
    parser.add_argument("query", nargs="+", help="关键词，可多个，用空格分隔")
    parser.add_argument("--top", type=int, default=8, help="最多返回条数（默认 8）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--raw-only", action="store_true", help="只输出 /raw URL，每行一条")
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="百科仓库根目录（只读）")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX, help="索引文件路径")
    args = parser.parse_args(argv)

    if args.top < 1:
        parser.error("--top 必须是正整数")

    query = _collapse(" ".join(args.query))
    tokens = [t.lower() for t in re.split(r"\s+", query) if t]
    if not tokens:
        parser.error("关键词不能为空")

    if not args.index.is_file():
        print(f"错误：索引文件不存在：{args.index}", file=sys.stderr)
        return 1

    entries = parse_index(args.index)
    repo_ok = (args.repo / "docs").is_dir()
    if not repo_ok:
        print(
            f"警告：本地仓库 {args.repo} 不存在或没有 docs/，本次只查索引。",
            file=sys.stderr,
        )
    bodies = load_body(args.repo) if repo_ok else {}
    all_hits = search(tokens, entries, bodies, repo_ok)
    hits = all_hits[: args.top]
    suggestions = suggest(tokens, entries) if not all_hits else []

    stats = {
        "indexEntries": len(entries),
        "bodyFiles": len(bodies),
        "totalHits": len(all_hits),
        "repo": str(args.repo) if repo_ok else None,
        "indexFile": str(args.index),
        "top": args.top,
    }
    if args.json:
        payload = {
            "query": query,
            "tokens": tokens,
            "stats": stats,
            "hits": hits,
            "suggestions": suggestions,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_text(query, all_hits, args.top, entries, len(bodies), suggestions, args.raw_only))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
