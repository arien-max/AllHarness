"""SQLite FTS5 cross-harness session search + LLMLingua/SWE-agent transcript pyramid.

Zero external dependencies (Python 3.11+ stdlib + built-in SQLite FTS5 when compiled).
Gracefully degrades to LIKE / salience scoring if FTS5 is unavailable.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|[./~])[\w.\-/\\]{2,120}")
_ERROR_RE = re.compile(r"(?:\b(?:error|exception|traceback|failed|fatal|panic|404|500|403|401)\b|报错|失败|异常)", re.IGNORECASE)
_DECISION_RE = re.compile(r"(?:\b(?:decided|decision|fix|fixed|root cause|conclusion|summary|plan|verified|passed)\b|结论|修复|根因|决定|方案|验证)", re.IGNORECASE)
_ROUTE_RE = re.compile(r"(?:/_board/|/_deploy/|/api/[\w/\-]+)")


def fts5_available(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()
        return bool(row and row[0])
    except sqlite3.Error:
        return False


def ensure_fts_schema(conn: sqlite3.Connection) -> bool:
    if not fts5_available(conn):
        return False
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS discovered_sessions_fts
            USING fts5(
                source_key UNINDEXED,
                harness,
                project_name,
                title,
                summary,
                tokenize='unicode61 remove_diacritics 2'
            )
            """
        )
        return True
    except sqlite3.Error:
        return False


def sync_discovered_fts(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    if not rows or not ensure_fts_schema(conn):
        return 0
    synced = 0
    for r in rows:
        key = str(r.get("sourceKey") or r.get("source_key") or "").strip()
        if not key:
            continue
        try:
            conn.execute("DELETE FROM discovered_sessions_fts WHERE source_key = ?", (key,))
            conn.execute(
                """
                INSERT INTO discovered_sessions_fts(source_key, harness, project_name, title, summary)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    key,
                    str(r.get("harness") or ""),
                    str(r.get("projectName") or r.get("project_name") or ""),
                    str(r.get("title") or ""),
                    str(r.get("summary") or r.get("preview") or "")[:1200],
                ),
            )
            synced += 1
        except sqlite3.Error:
            continue
    return synced


def _safe_fts_query(query: str) -> str:
    tokens = [re.sub(r'["\'*():^]', "", t) for t in re.findall(r"[\w\u4e00-\u9fff.\-/]{2,}", query or "")]
    tokens = [t for t in tokens if t]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"*' for t in tokens[:8])


def search_discovered_fts(conn: sqlite3.Connection, query: str, limit: int = 80) -> list[str]:
    q_expr = _safe_fts_query(query)
    if not q_expr:
        return []
    if not ensure_fts_schema(conn):
        return []
    try:
        rows = conn.execute(
            """
            SELECT source_key
            FROM discovered_sessions_fts
            WHERE discovered_sessions_fts MATCH ?
            ORDER BY bm25(discovered_sessions_fts, 1.0, 1.2, 2.5, 1.5)
            LIMIT ?
            """,
            (q_expr, max(1, min(500, int(limit or 80)))),
        ).fetchall()
        return [str(r[0]) for r in rows if r and r[0]]
    except sqlite3.Error:
        return []


def _extract_entities(text: str) -> list[str]:
    found: list[str] = []
    for pat in (_ROUTE_RE, _PATH_RE):
        for m in pat.findall(text or ""):
            if m not in found:
                found.append(m)
            if len(found) >= 8:
                return found
    return found


def build_transcript_pyramid(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Build P0/P1/P2 salience pyramid + SWE-agent observation masking spans."""
    if not messages:
        return {
            "version": "pyramid-v1",
            "totalTurns": 0,
            "p0Count": 0,
            "p1Count": 0,
            "p2MaskedCount": 0,
            "facts": [],
            "p0": [],
            "p1": [],
            "p2Spans": [],
        }

    total = len(messages)
    p0: list[dict[str, Any]] = []
    p1: list[dict[str, Any]] = []
    p2_turns: list[dict[str, Any]] = []
    all_facts: list[str] = []

    first_user_idx = next((i for i, m in enumerate(messages) if str(m.get("role") or "").lower() == "user"), 0)
    tail_start = max(0, total - 2)

    for idx, msg in enumerate(messages):
        role = str(msg.get("role") or "unknown").lower()
        text = str(msg.get("text") or msg.get("content") or "").strip()
        entities = _extract_entities(text)
        for ent in entities:
            if ent not in all_facts:
                all_facts.append(ent)

        is_anchor = idx == first_user_idx or idx >= tail_start or bool(_ERROR_RE.search(text)) or len(entities) >= 2
        is_decision = bool(_DECISION_RE.search(text)) or (role == "assistant" and len(text) >= 180 and idx >= total // 2)
        is_tool_like = role in {"tool", "system", "function", "observation"} or (len(text) > 1200 and not is_anchor and not is_decision)

        item = {
            "index": idx,
            "role": role,
            "chars": len(text),
            "entities": entities[:5],
            "preview": text[:360] + ("..." if len(text) > 360 else ""),
            "text": text[:1600] if is_anchor else text[:800],
        }
        if is_anchor and not is_tool_like:
            p0.append(item)
        elif is_decision and not is_tool_like:
            p1.append(item)
        else:
            p2_turns.append(item)

    # Coalesce contiguous/non-contiguous P2 turns into Observation Masking spans
    p2_spans: list[dict[str, Any]] = []
    if p2_turns:
        cur_group: list[dict[str, Any]] = []
        for t in p2_turns:
            if not cur_group or t["index"] == cur_group[-1]["index"] + 1:
                cur_group.append(t)
            else:
                p2_spans.append(_summarize_p2_span(cur_group))
                cur_group = [t]
        if cur_group:
            p2_spans.append(_summarize_p2_span(cur_group))

    return {
        "version": "pyramid-v1",
        "totalTurns": total,
        "p0Count": len(p0),
        "p1Count": len(p1),
        "p2MaskedCount": len(p2_turns),
        "facts": all_facts[:16],
        "p0": p0[:24],
        "p1": p1[:24],
        "p2Spans": p2_spans[:32],
    }


def _summarize_p2_span(turns: list[dict[str, Any]]) -> dict[str, Any]:
    start_idx = turns[0]["index"]
    end_idx = turns[-1]["index"]
    total_chars = sum(int(t.get("chars") or 0) for t in turns)
    files: list[str] = []
    for t in turns:
        for ent in t.get("entities") or []:
            if ent not in files:
                files.append(ent)
    return {
        "startIndex": start_idx,
        "endIndex": end_idx,
        "turnCount": len(turns),
        "totalChars": total_chars,
        "entities": files[:6],
        "label": f"[Masked {len(turns)} observation turns #{start_idx}-#{end_idx}, {total_chars} chars]",
        "turns": [{"index": t["index"], "role": t["role"], "preview": t["preview"]} for t in turns[:12]],
    }
