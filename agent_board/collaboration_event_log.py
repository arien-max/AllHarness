"""Append-only SQLite EventLog for Multi-Agent Collaboration (OpenHands / Codex EventStream pattern)."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any

logger = logging.getLogger(__name__)

MAX_EVENT_PAYLOAD_BYTES = 16384

TERMINAL_EVENT_KINDS = frozenset(
    {
        "run.completed",
        "run.failed",
        "run.rejected",
        "run.cancelled",
    }
)

SUSPENDED_EVENT_KINDS = frozenset(
    {
        "run.paused",
        "run.awaiting_user",
        "run.awaiting_acceptance",
        "run.awaiting_approval",
    }
)

_STATUS_TO_EVENT_KIND = {
    "completed": "run.completed",
    "failed": "run.failed",
    "rejected": "run.rejected",
    "cancelled": "run.cancelled",
    "interrupted": "run.paused",
    "paused": "run.paused",
    "awaiting_user": "run.awaiting_user",
    "awaiting_acceptance": "run.awaiting_acceptance",
    "awaiting_approval": "run.awaiting_approval",
    "queued": "run.queued",
    "running": "run.running",
}


def status_to_event_kind(status: str) -> str:
    return _STATUS_TO_EVENT_KIND.get(str(status or "").strip().lower(), "run.unknown")


def _encode_payload(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict) or not payload:
        return "{}"
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode("utf-8")) <= MAX_EVENT_PAYLOAD_BYTES:
        return raw
    clipped: dict[str, Any] = {}
    for k, v in payload.items():
        if isinstance(v, str) and len(v) > 512:
            clipped[k] = v[:512] + "…"
        else:
            clipped[k] = v
    raw2 = json.dumps(clipped, ensure_ascii=False, separators=(",", ":"))
    if len(raw2.encode("utf-8")) <= MAX_EVENT_PAYLOAD_BYTES:
        return raw2
    return json.dumps({"truncated": True}, separators=(",", ":"))


class CollaborationEventLog:
    """Single-source-of-truth append-only event stream backed by SQLite."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.write_errors = 0
        self.last_write_ok = True
        self._ensure_table()

    def _ensure_table(self) -> None:
        storage = getattr(self.store, "storage", None)
        if storage is None:
            return
        try:
            with storage._db_lock, storage.conn:
                for stmt in (
                    """
                    CREATE TABLE IF NOT EXISTS collaboration_events (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        room_id TEXT NOT NULL,
                        run_id TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        step TEXT NOT NULL DEFAULT '',
                        expert_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT '',
                        payload TEXT NOT NULL DEFAULT '{}',
                        created_at REAL NOT NULL
                    )
                    """,
                    "CREATE INDEX IF NOT EXISTS idx_collab_events_room_seq ON collaboration_events(room_id, seq)",
                    "CREATE INDEX IF NOT EXISTS idx_collab_events_run_seq ON collaboration_events(run_id, seq)",
                ):
                    try:
                        storage.conn.execute(stmt)
                    except sqlite3.Error:
                        pass
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            pass

    def append(
        self,
        room_id: str,
        run_id: str,
        kind: str,
        *,
        step: str = "",
        expert_id: str = "",
        status: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        storage = getattr(self.store, "storage", None)
        if storage is None:
            return None
        rid = str(room_id or "").strip()
        run_ident = str(run_id or "").strip()
        kind_s = str(kind or "").strip()[:80]
        if not kind_s:
            return None
        now_ts = time.time()
        payload_json = _encode_payload(payload)
        try:
            with storage._db_lock, storage.conn:
                cur = storage.conn.execute(
                    """
                    INSERT INTO collaboration_events(room_id, run_id, kind, step, expert_id, status, payload, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        run_ident,
                        kind_s,
                        str(step or "")[:120],
                        str(expert_id or "")[:80],
                        str(status or "")[:40],
                        payload_json,
                        now_ts,
                    ),
                )
                seq = int(cur.lastrowid or 0)
            self.last_write_ok = True
        except Exception as exc:
            self.write_errors += 1
            self.last_write_ok = False
            logger.warning("EventLog append failed (%s): %s", kind_s, exc)
            return None
        return {
            "seq": seq,
            "roomId": rid,
            "runId": run_ident,
            "kind": kind_s,
            "step": str(step or "")[:120],
            "expertId": str(expert_id or "")[:80],
            "status": str(status or "")[:40],
            "payload": json.loads(payload_json),
            "createdAt": now_ts,
        }

    def list_events_page(
        self,
        room_id: str = "",
        *,
        run_id: str = "",
        after_seq: int = 0,
        limit: int = 200,
        light: bool = False,
    ) -> dict[str, Any]:
        if not hasattr(self.store, "_ro"):
            return {"items": [], "nextCursor": max(0, int(after_seq or 0)), "hasMore": False}
        after_n = max(0, int(after_seq or 0))
        lim = max(1, min(500, int(limit or 200)))
        clauses: list[str] = ["seq > ?"]
        params: list[Any] = [after_n]
        if room_id:
            clauses.append("room_id = ?")
            params.append(str(room_id))
        if run_id:
            clauses.append("run_id = ?")
            params.append(str(run_id))
        params.append(lim + 1)
        cols = (
            "seq, room_id, run_id, kind, step, status, created_at"
            if light
            else "seq, room_id, run_id, kind, step, expert_id, status, payload, created_at"
        )
        sql = f"SELECT {cols} FROM collaboration_events WHERE {' AND '.join(clauses)} ORDER BY seq ASC LIMIT ?"
        try:
            conn, lock = self.store._ro()
            with lock:
                rows = conn.execute(sql, tuple(params)).fetchall()
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            return {"items": [], "nextCursor": after_n, "hasMore": False}

        has_more = len(rows) > lim
        rows = rows[:lim]
        out: list[dict[str, Any]] = []
        for row in rows:
            if light:
                out.append(
                    {
                        "seq": int(row[0] or 0),
                        "roomId": str(row[1] or ""),
                        "runId": str(row[2] or ""),
                        "kind": str(row[3] or ""),
                        "step": str(row[4] or ""),
                        "status": str(row[5] or ""),
                        "createdAt": float(row[6] or 0.0),
                    }
                )
            else:
                try:
                    pl = json.loads(row[7] or "{}")
                except Exception:
                    pl = {}
                out.append(
                    {
                        "seq": int(row[0] or 0),
                        "roomId": str(row[1] or ""),
                        "runId": str(row[2] or ""),
                        "kind": str(row[3] or ""),
                        "step": str(row[4] or ""),
                        "expertId": str(row[5] or ""),
                        "status": str(row[6] or ""),
                        "payload": pl if isinstance(pl, dict) else {},
                        "createdAt": float(row[8] or 0.0),
                    }
                )
        next_cursor = out[-1]["seq"] if out else after_n
        return {"items": out, "nextCursor": next_cursor, "hasMore": has_more}

    def list_events(
        self,
        room_id: str = "",
        *,
        run_id: str = "",
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self.list_events_page(room_id, run_id=run_id, after_seq=after_seq, limit=limit)["items"]

    def latest_seq(self, room_id: str = "", *, run_id: str = "") -> int:
        if not hasattr(self.store, "_ro"):
            return 0
        clauses: list[str] = []
        params: list[Any] = []
        if room_id:
            clauses.append("room_id = ?")
            params.append(str(room_id))
        if run_id:
            clauses.append("run_id = ?")
            params.append(str(run_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        try:
            conn, lock = self.store._ro()
            with lock:
                row = conn.execute(
                    f"SELECT seq FROM collaboration_events {where} ORDER BY seq DESC LIMIT 1",
                    tuple(params),
                ).fetchone()
            return int(row[0] or 0) if row else 0
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            return 0

    def project_graph_trace(self, run_id: str) -> list[dict[str, Any]]:
        rid = str(run_id or "").strip()
        if not rid or not hasattr(self.store, "_ro"):
            return []
        try:
            conn, lock = self.store._ro()
            with lock:
                rows = conn.execute(
                    "SELECT kind, step, payload, created_at FROM collaboration_events WHERE run_id = ? AND kind IN (?, ?, ?, ?) ORDER BY seq DESC LIMIT 300",
                    (rid, "node.entered", "node.completed", "node.failed", "node.paused"),
                ).fetchall()
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            return []
        rows.reverse()
        trace: list[dict[str, Any]] = []
        open_idx: dict[str, int] = {}
        for row in rows:
            kind = str(row[0] or "")
            try:
                pl = json.loads(row[2] or "{}")
            except Exception:
                pl = {}
            node = str(row[1] or (pl.get("node") if isinstance(pl, dict) else "") or "").strip()
            if not node:
                continue
            ts = float(row[3] or 0.0)
            if kind == "node.entered":
                entry = {
                    "node": node,
                    "status": "running",
                    "enteredAt": ts,
                    "finishedAt": 0.0,
                    "durationSec": 0.0,
                }
                open_idx[node] = len(trace)
                trace.append(entry)
            elif kind in ("node.completed", "node.failed", "node.paused"):
                st = "completed" if kind == "node.completed" else ("paused" if kind == "node.paused" else "failed")
                idx = open_idx.pop(node, None)
                if idx is not None and 0 <= idx < len(trace):
                    trace[idx]["status"] = st
                    trace[idx]["finishedAt"] = ts
                    trace[idx]["durationSec"] = round(max(0.0, ts - float(trace[idx]["enteredAt"] or ts)), 3)
                else:
                    trace.append(
                        {
                            "node": node,
                            "status": st,
                            "enteredAt": ts,
                            "finishedAt": ts,
                            "durationSec": 0.0,
                        }
                    )
        return trace

    def is_run_suspended(self, run_id: str) -> bool:
        rid = str(run_id or "").strip()
        if not rid or not hasattr(self.store, "_ro"):
            return False
        try:
            conn, lock = self.store._ro()
            with lock:
                row = conn.execute(
                    "SELECT kind FROM collaboration_events WHERE run_id = ? AND kind LIKE 'run.%' ORDER BY seq DESC LIMIT 1",
                    (rid,),
                ).fetchone()
            return bool(row and str(row[0] or "") in SUSPENDED_EVENT_KINDS)
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            return False

    def is_run_terminal(self, run_id: str) -> bool:
        rid = str(run_id or "").strip()
        if not rid or not hasattr(self.store, "_ro"):
            return False
        try:
            conn, lock = self.store._ro()
            with lock:
                row = conn.execute(
                    "SELECT kind FROM collaboration_events WHERE run_id = ? AND kind LIKE 'run.%' ORDER BY seq DESC LIMIT 1",
                    (rid,),
                ).fetchone()
            if row:
                kind = str(row[0] or "")
                if kind in TERMINAL_EVENT_KINDS:
                    return True
                if kind in SUSPENDED_EVENT_KINDS:
                    return False
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            pass
        if not self.last_write_ok and hasattr(self.store, "get"):
            try:
                r = self.store.get("run", rid, read_only=True)
                return bool(r and str(r.get("status") or "").lower() in ("completed", "failed", "rejected", "cancelled"))
            except Exception:
                pass
        return False
