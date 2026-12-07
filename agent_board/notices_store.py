"""SQLite-backed store and formatters for time-limited gateway broadcast notices."""
from __future__ import annotations

import math
import time
from typing import Any

VALID_LEVELS = ("info", "warn", "critical")
_LEVEL_RANK = {"critical": 0, "warn": 1, "info": 2}
MIN_TTL_MIN = 1
MAX_TTL_MIN = 10080  # 7 days
DEFAULT_TTL_MIN = 60
MAX_CONTENT_LEN = 2000
MAX_TITLE_LEN = 120


def _iso(ts: float | None) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return ""


def _redact(text: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    try:
        from .session_discovery import _redact_secrets
        return _redact_secrets(raw)
    except Exception:
        return raw


def _norm_project(project: str) -> str:
    raw = str(project or "").strip()
    if not raw or raw.lower() in ("all", "global", "*"):
        return ""
    try:
        from .hub import norm_project_key
        return norm_project_key(raw)
    except Exception:
        import re
        return re.sub(r"[^a-zA-Z0-9_.-]+", "-", raw).strip("-.")[:48]


def _norm_level(level: str) -> str:
    val = str(level or "warn").strip().lower()
    if val in ("warning", "medium"):
        return "warn"
    if val in ("error", "urgent", "high", "danger"):
        return "critical"
    return val if val in VALID_LEVELS else "warn"


def ensure_schema(storage: Any) -> None:
    if getattr(storage, "_notices_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_notices_schema_ready", False):
            return
        with storage.conn:
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_notices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'warn',
                    project TEXT NOT NULL DEFAULT '',
                    author TEXT NOT NULL DEFAULT 'operator',
                    ttl_minutes INTEGER NOT NULL DEFAULT 60,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    revoked_at REAL,
                    revoked_by TEXT NOT NULL DEFAULT ''
                )
                """
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_gateway_notices_active "
                "ON gateway_notices(revoked_at, expires_at DESC)"
            )
        storage._notices_schema_ready = True


def _row_to_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    keys = (
        "id", "title", "content", "level", "project", "author",
        "ttl_minutes", "created_at", "expires_at", "revoked_at", "revoked_by",
    )
    return {k: row[k] if hasattr(row, "keys") else row[idx] for idx, k in enumerate(keys)}


def serialize_notice(row: Any, now: float | None = None) -> dict[str, Any]:
    d = _row_to_dict(row)
    cur = time.time() if now is None else float(now)
    created_at = float(d.get("created_at") or 0.0)
    expires_at = float(d.get("expires_at") or 0.0)
    revoked_raw = d.get("revoked_at")
    revoked_at = float(revoked_raw) if revoked_raw is not None else None
    is_revoked = revoked_at is not None
    is_active = (not is_revoked) and (expires_at > cur)
    remaining_sec = max(0, int(math.ceil(expires_at - cur))) if is_active else 0
    remaining_min = max(1, int(math.ceil(remaining_sec / 60.0))) if remaining_sec > 0 else 0
    status = "revoked" if is_revoked else ("active" if is_active else "expired")
    project = str(d.get("project") or "")
    return {
        "id": int(d.get("id") or 0),
        "title": str(d.get("title") or ""),
        "content": str(d.get("content") or ""),
        "level": _norm_level(str(d.get("level") or "warn")),
        "project": project,
        "scope": project if project else "global",
        "author": str(d.get("author") or "operator"),
        "ttlMinutes": int(d.get("ttl_minutes") or DEFAULT_TTL_MIN),
        "createdAt": created_at,
        "createdAtIso": _iso(created_at),
        "expiresAt": expires_at,
        "expiresAtIso": _iso(expires_at),
        "revokedAt": revoked_at,
        "revokedAtIso": _iso(revoked_at),
        "revokedBy": str(d.get("revoked_by") or ""),
        "remainingSec": remaining_sec,
        "remainingMin": remaining_min,
        "active": is_active,
        "status": status,
    }


def _parse_ttl(ttl_minutes: Any) -> int:
    try:
        ttl = int(ttl_minutes)
    except (TypeError, ValueError):
        raise ValueError("时效分钟数必须为整数")
    if ttl < MIN_TTL_MIN or ttl > MAX_TTL_MIN:
        raise ValueError(f"时效分钟数必须在 {MIN_TTL_MIN}–{MAX_TTL_MIN} 之间")
    return ttl


def create_notice(
    storage: Any,
    *,
    content: str,
    ttl_minutes: Any = DEFAULT_TTL_MIN,
    level: str = "warn",
    title: str = "",
    project: str = "",
    author: str = "operator",
    now: float | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    clean_content = _redact(str(content or "").strip())
    if not clean_content:
        raise ValueError("通告内容不能为空")
    if len(clean_content) > MAX_CONTENT_LEN:
        clean_content = clean_content[:MAX_CONTENT_LEN]
    clean_title = _redact(str(title or "").strip())[:MAX_TITLE_LEN]
    ttl = _parse_ttl(ttl_minutes if ttl_minutes not in (None, "") else DEFAULT_TTL_MIN)
    lvl = _norm_level(level)
    proj = _norm_project(project)
    actor = str(author or "operator").strip()[:80] or "operator"
    cur = time.time() if now is None else float(now)
    expires = cur + ttl * 60.0
    with storage._db_lock:
        with storage.conn:
            cursor = storage.conn.execute(
                """
                INSERT INTO gateway_notices
                    (title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, '')
                """,
                (clean_title, clean_content, lvl, proj, actor, ttl, cur, expires),
            )
            nid = int(cursor.lastrowid)
            row = storage.conn.execute(
                "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
                "FROM gateway_notices WHERE id = ?",
                (nid,),
            ).fetchone()
    return serialize_notice(row, now=cur)


def list_active_notices(
    storage: Any,
    *,
    project: str = "",
    now: float | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    cur = time.time() if now is None else float(now)
    proj = _norm_project(project)
    lim = max(1, min(100, int(limit or 20)))
    sql = (
        "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
        "FROM gateway_notices WHERE revoked_at IS NULL AND expires_at > ?"
    )
    params: list[Any] = [cur]
    if proj:
        sql += " AND (project = '' OR project = ?)"
        params.append(proj)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(lim)
    with storage._db_lock:
        rows = storage.conn.execute(sql, params).fetchall()
    items = [serialize_notice(r, now=cur) for r in rows]
    items.sort(key=lambda item: (_LEVEL_RANK.get(item["level"], 9), -float(item["createdAt"]), -int(item["id"])))
    return items


def list_notices(
    storage: Any,
    *,
    include_expired: bool = False,
    project: str = "",
    limit: int = 30,
    now: float | None = None,
) -> list[dict[str, Any]]:
    if not include_expired:
        return list_active_notices(storage, project=project, now=now, limit=limit)
    ensure_schema(storage)
    cur = time.time() if now is None else float(now)
    proj = _norm_project(project)
    lim = max(1, min(100, int(limit or 30)))
    sql = (
        "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
        "FROM gateway_notices"
    )
    params: list[Any] = []
    if proj:
        sql += " WHERE (project = '' OR project = ?)"
        params.append(proj)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(lim)
    with storage._db_lock:
        rows = storage.conn.execute(sql, params).fetchall()
    items = [serialize_notice(r, now=cur) for r in rows]
    items.sort(key=lambda item: (0 if item["active"] else 1, _LEVEL_RANK.get(item["level"], 9) if item["active"] else 0, -float(item["createdAt"]), -int(item["id"])))
    return items


def revoke_notice(
    storage: Any,
    notice_id: Any,
    *,
    actor: str = "operator",
    now: float | None = None,
) -> dict[str, Any] | None:
    ensure_schema(storage)
    try:
        nid = int(notice_id)
    except (TypeError, ValueError):
        return None
    if nid <= 0:
        return None
    cur = time.time() if now is None else float(now)
    revoker = str(actor or "operator").strip()[:80] or "operator"
    with storage._db_lock:
        with storage.conn:
            res = storage.conn.execute(
                "UPDATE gateway_notices SET revoked_at = ?, revoked_by = ? WHERE id = ? AND revoked_at IS NULL",
                (cur, revoker, nid),
            )
            if res.rowcount <= 0:
                return None
            row = storage.conn.execute(
                "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
                "FROM gateway_notices WHERE id = ?",
                (nid,),
            ).fetchone()
    return serialize_notice(row, now=cur) if row else None


def extend_notice(
    storage: Any,
    notice_id: Any,
    *,
    add_minutes: Any = 30,
    actor: str = "operator",
    now: float | None = None,
) -> dict[str, Any] | None:
    ensure_schema(storage)
    try:
        nid = int(notice_id)
    except (TypeError, ValueError):
        return None
    if nid <= 0:
        return None
    try:
        add_min = max(MIN_TTL_MIN, min(MAX_TTL_MIN, int(add_minutes)))
    except (TypeError, ValueError):
        add_min = 30
    cur = time.time() if now is None else float(now)
    with storage._db_lock:
        with storage.conn:
            row = storage.conn.execute(
                "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
                "FROM gateway_notices WHERE id = ? AND revoked_at IS NULL",
                (nid,),
            ).fetchone()
            if not row:
                return None
            d = _row_to_dict(row)
            base = max(cur, float(d["expires_at"] or cur))
            new_exp = base + add_min * 60.0
            new_ttl = max(1, int(round((new_exp - float(d["created_at"] or cur)) / 60.0)))
            storage.conn.execute(
                "UPDATE gateway_notices SET expires_at = ?, ttl_minutes = ? WHERE id = ?",
                (new_exp, new_ttl, nid),
            )
            updated = storage.conn.execute(
                "SELECT id, title, content, level, project, author, ttl_minutes, created_at, expires_at, revoked_at, revoked_by "
                "FROM gateway_notices WHERE id = ?",
                (nid,),
            ).fetchone()
    return serialize_notice(updated, now=cur) if updated else None


def compact_notices(notices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n in notices or []:
        if not isinstance(n, dict):
            continue
        out.append({
            "id": n.get("id"),
            "level": n.get("level") or "warn",
            "title": n.get("title") or "",
            "content": n.get("content") or "",
            "scope": n.get("scope") or (n.get("project") or "global"),
            "expiresAtIso": n.get("expiresAtIso") or "",
            "remainingMin": n.get("remainingMin") or 0,
        })
    return out


def format_notices_prompt(notices: list[dict[str, Any]] | None) -> str:
    items = [n for n in (notices or []) if isinstance(n, dict) and n.get("content")]
    if not items:
        return ""
    lines = [
        "[ALLHARNESS GATEWAY NOTICE — ACTIVE]",
        "All connected harnesses and agents MUST follow these active operator notices until they expire or are revoked:",
    ]
    for n in items:
        lvl = str(n.get("level") or "warn").upper()
        rem = int(n.get("remainingMin") or 0)
        exp = str(n.get("expiresAtIso") or "")
        scope = str(n.get("scope") or "global")
        title = str(n.get("title") or "").strip()
        head = f"- #{n.get('id', '?')} [{lvl}][{scope}] (剩 {rem}m, 截止 {exp})"
        if title:
            head += f" {title}:"
        lines.append(f"{head} {n.get('content')}")
    return "\n".join(lines)


def format_notices_cli(notices: list[dict[str, Any]] | None, prefix: str = "[notice]") -> list[str]:
    items = [n for n in (notices or []) if isinstance(n, dict) and n.get("content")]
    if not items:
        return []
    lines = [f"{prefix} ⚠ 生效中的网关通告（{len(items)} 条，所有 Harness/Agent 必读）："]
    for n in items:
        lvl = str(n.get("level") or "warn").upper()
        rem = n.get("remainingMin") or 0
        exp = n.get("expiresAtIso") or ""
        scope = n.get("scope") or "global"
        title = str(n.get("title") or "").strip()
        head = f"  #{n.get('id', '?')} [{lvl}] [{scope}] 剩 {rem}′ (至 {exp})"
        if title:
            head += f" {title}:"
        lines.append(f"{head} {n.get('content')}")
    return lines
