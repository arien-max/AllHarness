"""Persistence helpers for user-configured harness context scan roots."""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def _iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts or 0)).isoformat(sep=" ", timespec="seconds") if ts else ""
    except (ValueError, OverflowError, OSError):
        return ""


def _norm_path(path: str) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").lower()


def validate_scan_root_path(raw: str, repo_root: str | Path = "") -> tuple[Path | None, str]:
    text = str(raw or "").strip().strip('"')
    if not text:
        return None, "扫描目录不能为空"
    path = Path(text).expanduser()
    if not path.is_absolute():
        base = Path(repo_root) if repo_root else Path.cwd()
        path = base / path
    try:
        path = path.resolve()
    except OSError as exc:
        return None, f"扫描目录无法解析: {exc}"
    if not path.is_dir():
        return None, f"扫描目录不存在或不是文件夹: {path}"
    if path.parent == path or len(path.parts) <= 1:
        return None, "不能把磁盘根目录作为扫描目录"
    try:
        if path == Path.home().resolve():
            return None, "不能把用户 home 根目录作为扫描目录，请指定具体客户端会话目录"
    except OSError:
        pass
    norm = "/" + _norm_path(str(path)).strip("/") + "/"
    for blocked in ("/.ssh/", "/.aws/", "/.gnupg/", "/backend/.keys/"):
        if blocked in norm:
            return None, "敏感配置/凭证目录不允许加入上下文扫描"
    return path, ""


def _row_to_scan_root(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "rootPath": row["root_path"],
        "harness": row["harness"],
        "label": row["label"],
        "enabled": bool(row["enabled"]),
        "createdBy": row["created_by"],
        "createdAt": _iso(row["created_at"]),
        "updatedAt": _iso(row["updated_at"]),
        "lastScanAt": _iso(row["last_scan_at"]),
        "lastScanCount": int(row["last_scan_count"] or 0),
        "lastError": row["last_error"] or "",
    }


def list_scan_roots(storage: Any, *, enabled_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM context_scan_roots"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY enabled DESC, updated_at DESC, label ASC"
    with storage._db_lock:
        rows = storage.conn.execute(sql).fetchall()
    return [_row_to_scan_root(r) for r in rows]


def upsert_scan_root(
    storage: Any,
    root_path: str | Path,
    *,
    harness: str = "auto",
    label: str = "",
    created_by: str = "",
) -> dict[str, Any]:
    raw = str(root_path or "").strip()
    rid = hashlib.sha1(_norm_path(raw).encode("utf-8", "replace")).hexdigest()[:16]
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """
                INSERT INTO context_scan_roots(
                    id, root_path, harness, label, enabled, created_by, created_at, updated_at
                ) VALUES(?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(root_path) DO UPDATE SET
                    harness = excluded.harness,
                    label = excluded.label,
                    enabled = 1,
                    updated_at = excluded.updated_at,
                    last_error = ''
                """,
                (rid, raw[:700], str(harness or "auto")[:60], str(label or "")[:120], str(created_by or "")[:80], now, now),
            )
        row = storage.conn.execute("SELECT * FROM context_scan_roots WHERE root_path = ?", (raw[:700],)).fetchone()
    return _row_to_scan_root(row)


def delete_scan_root(storage: Any, root_id_or_path: str) -> dict[str, Any] | None:
    key = str(root_id_or_path or "").strip()
    if not key:
        return None
    norm = _norm_path(key)
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM context_scan_roots WHERE id = ? OR LOWER(REPLACE(root_path, '\\', '/')) = ?",
            (key, norm),
        ).fetchone()
        if not row:
            return None
        out = _row_to_scan_root(row)
        with storage.conn:
            storage.conn.execute("DELETE FROM context_scan_roots WHERE id = ?", (row["id"],))
    return out


def mark_scan_root_result(storage: Any, root_id: str, count: int, error: str = "") -> None:
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                "UPDATE context_scan_roots SET last_scan_at = ?, last_scan_count = ?, last_error = ? WHERE id = ?",
                (time.time(), int(count or 0), str(error or "")[:500], str(root_id or "")),
            )


def get_discovered_payload(storage: Any, source_key: str) -> dict[str, Any]:
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT payload_json FROM discovered_sessions WHERE source_key = ?",
            (str(source_key or "")[:160],),
        ).fetchone()
    if not row:
        return {}
    try:
        data = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def delete_discovered_by_scan_root(storage: Any, root_id: str) -> int:
    rid = str(root_id or "")
    if not rid:
        return 0
    with storage._db_lock:
        with storage.conn:
            try:
                cur = storage.conn.execute(
                    "DELETE FROM discovered_sessions WHERE json_extract(payload_json, '$.scanRootId') = ?",
                    (rid,),
                )
            except Exception:
                cur = storage.conn.execute(
                    "DELETE FROM discovered_sessions WHERE payload_json LIKE ?",
                    (f'%"scanRootId": "{rid}"%',),
                )
    return int(cur.rowcount or 0)


def discovered_stats(storage: Any) -> dict[str, Any]:
    with storage._db_lock:
        total = int(storage.conn.execute("SELECT COUNT(*) FROM discovered_sessions").fetchone()[0])
        rows = storage.conn.execute(
            """
            SELECT harness, COUNT(*) AS count,
                   SUM(CASE WHEN msg_count > 0 THEN 1 ELSE 0 END) AS with_messages,
                   MAX(updated_ts) AS latest_ts
            FROM discovered_sessions GROUP BY harness
            """
        ).fetchall()
    return {
        "total": total,
        "byHarness": {
            str(r["harness"] or ""): {
                "count": int(r["count"] or 0),
                "withMessages": int(r["with_messages"] or 0),
                "latestTs": float(r["latest_ts"] or 0.0),
            }
            for r in rows
        },
    }
