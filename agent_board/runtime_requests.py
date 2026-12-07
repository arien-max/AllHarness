"""Unified interactive runtime request gate (AskUserQuestion / ExitPlanMode) (P1-2).

Inspired by ``pingdotgg/t3code`` (``ClaudeAdapterV2.ts:13871-13985``,
``orchestrationV2.ts:1496-1521``) & ``stablyai/orca`` (``ask-methods.ts``,
``coordinator-decision-gates.ts``).

Models mid-turn interactive questions and plan approvals as durable SQLite rows
with ``status`` in ``{'pending', 'resolved', 'expired', 'cancelled'}`` and
``response_capability`` in ``{'live', 'message', 'not_resumable'}``, backed by
``threading.Event`` waiters so any surface (Cockpit, CLI, Remote Approval) can
answer without polling.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any
import uuid

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runtime_requests (
    id TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL DEFAULT 0,
    chat_id INTEGER NOT NULL DEFAULT 0,
    session_id TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'user_input',
    title TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    response_capability TEXT NOT NULL DEFAULT 'live',
    status TEXT NOT NULL DEFAULT 'pending',
    answer_json TEXT NOT NULL DEFAULT '',
    responder TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runtime_req_status ON runtime_requests(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runtime_req_chat ON runtime_requests(chat_id, status);
"""

_WAITERS_LOCK = threading.Lock()
_WAITERS: dict[str, threading.Event] = {}


def ensure_schema(storage: Any) -> None:
    if storage is None or not hasattr(storage, "conn"):
        return
    with storage._db_lock:
        for stmt in _SCHEMA_SQL.split(";"):
            s = stmt.strip()
            if s:
                storage.conn.execute(s)
        storage.conn.commit()


def _jload(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "taskId": int(row["task_id"] or 0),
        "chatId": int(row["chat_id"] or 0),
        "sessionId": row["session_id"],
        "harness": row["harness"],
        "kind": row["kind"],
        "title": row["title"],
        "payload": _jload(row["payload_json"], {}),
        "responseCapability": row["response_capability"],
        "status": row["status"],
        "answer": _jload(row["answer_json"], None) if row["answer_json"] else None,
        "responder": row["responder"],
        "createdAt": float(row["created_at"] or 0),
        "updatedAt": float(row["updated_at"] or 0),
        "expiresAt": float(row["expires_at"] or 0),
    }


def _publish(bus: Any, event_type: str, req: dict[str, Any]) -> None:
    if bus is None:
        return
    try:
        bus.publish(event_type, f"chat:{req.get('chatId') or 0}", {"request": req})
    except Exception:
        pass


def create_request(
    storage: Any,
    *,
    kind: str = "user_input",
    title: str = "",
    payload: dict[str, Any] | None = None,
    task_id: int = 0,
    chat_id: int = 0,
    session_id: str = "",
    harness: str = "",
    response_capability: str = "live",
    ttl_sec: float = 900.0,
    bus: Any = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    req_id = "rreq_" + uuid.uuid4().hex[:12]
    cap = response_capability if response_capability in ("live", "message", "not_resumable") else "live"
    k = str(kind or "user_input").strip()[:40]
    now = time.time()
    exp = now + max(10.0, float(ttl_sec or 900.0))
    with _WAITERS_LOCK:
        _WAITERS[req_id] = threading.Event()
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """INSERT INTO runtime_requests(
                       id, task_id, chat_id, session_id, harness, kind, title,
                       payload_json, response_capability, status, answer_json, responder,
                       created_at, updated_at, expires_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '', ?, ?, ?)""",
                (
                    req_id, int(task_id or 0), int(chat_id or 0), str(session_id or "")[:120],
                    str(harness or "")[:64], k, str(title or "")[:240],
                    json.dumps(payload or {}, ensure_ascii=False), cap, now, now, exp,
                ),
            )
            row = storage.conn.execute("SELECT * FROM runtime_requests WHERE id = ?", (req_id,)).fetchone()
    out = _row_to_dict(row) or {"id": req_id, "status": "pending"}
    _publish(bus, "runtime_request.created", out)
    return out


def get_request(storage: Any, req_id: str) -> dict[str, Any] | None:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM runtime_requests WHERE id = ?", (str(req_id),)).fetchone()
    return _row_to_dict(row)


def list_requests(storage: Any, *, status: str = "", chat_id: int = 0, limit: int = 50) -> list[dict[str, Any]]:
    ensure_schema(storage)
    clauses: list[str] = []
    args: list[Any] = []
    if status:
        clauses.append("status = ?")
        args.append(str(status).strip())
    if int(chat_id or 0) > 0:
        clauses.append("chat_id = ?")
        args.append(int(chat_id))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    args.append(max(1, min(200, int(limit or 50))))
    with storage._db_lock:
        rows = storage.conn.execute(
            f"SELECT * FROM runtime_requests {where} ORDER BY created_at DESC LIMIT ?",
            args,
        ).fetchall()
    return [r for r in (_row_to_dict(x) for x in rows) if r]


def expire_stale(storage: Any, *, now: float | None = None) -> int:
    ensure_schema(storage)
    ts = time.time() if now is None else float(now)
    with storage._db_lock:
        with storage.conn:
            rows = storage.conn.execute(
                "SELECT id FROM runtime_requests WHERE status = 'pending' AND expires_at < ? LIMIT 500", (ts,)
            ).fetchall()
            cur = storage.conn.execute(
                "UPDATE runtime_requests SET status = 'expired', updated_at = ? WHERE status = 'pending' AND expires_at < ?",
                (ts, ts),
            )
            cnt = int(cur.rowcount or 0)
    with _WAITERS_LOCK:
        for r in rows:
            ev = _WAITERS.pop(str(r["id"]), None)
            if ev is not None:
                ev.set()
    return cnt


def respond_request(
    storage: Any,
    req_id: str,
    answer: Any,
    *,
    responder: str = "operator",
    status: str = "resolved",
    bus: Any = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    target_status = "cancelled" if status == "cancelled" else "resolved"
    now = time.time()
    ans_json = json.dumps(answer if answer is not None else {}, ensure_ascii=False)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute("SELECT * FROM runtime_requests WHERE id = ?", (str(req_id),)).fetchone()
            if row is None:
                storage.conn.rollback()
                return {"ok": False, "code": "not_found", "error": f"runtime_request {req_id} not found"}
            if row["status"] != "pending":
                storage.conn.rollback()
                return {"ok": False, "code": "already_settled", "request": _row_to_dict(row)}
            if float(row["expires_at"] or 0.0) < now:
                storage.conn.execute(
                    "UPDATE runtime_requests SET status = 'expired', updated_at = ? WHERE id = ?",
                    (now, str(req_id)),
                )
                storage.conn.commit()
                with _WAITERS_LOCK:
                    ev_exp = _WAITERS.pop(str(req_id), None)
                    if ev_exp is not None:
                        ev_exp.set()
                return {"ok": False, "code": "expired", "error": "runtime_request expired"}
            storage.conn.execute(
                """UPDATE runtime_requests
                   SET status = ?, answer_json = ?, responder = ?, updated_at = ?
                   WHERE id = ?""",
                (target_status, ans_json, str(responder or "operator")[:80], now, str(req_id)),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM runtime_requests WHERE id = ?", (str(req_id),)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    with _WAITERS_LOCK:
        ev = _WAITERS.pop(str(req_id), None)
        if ev is not None:
            ev.set()
    out = _row_to_dict(updated) or {"id": str(req_id), "status": target_status}
    _publish(bus, "runtime_request.updated", out)
    return {"ok": True, "request": out}


def wait_for_request(storage: Any, req_id: str, *, timeout_sec: float = 120.0) -> dict[str, Any]:
    """Zero-polling wait until a runtime_request leaves 'pending' or times out."""
    req = get_request(storage, req_id)
    if req is None:
        with _WAITERS_LOCK:
            _WAITERS.pop(str(req_id), None)
        return {"ok": False, "settled": False, "code": "not_found", "request": None}
    if req["status"] != "pending":
        return {"ok": True, "settled": True, "request": req}
    with _WAITERS_LOCK:
        ev = _WAITERS.get(str(req_id))
        if ev is None:
            ev = threading.Event()
            _WAITERS[str(req_id)] = ev
    ev.wait(timeout=max(0.05, float(timeout_sec or 120.0)))
    req_after = get_request(storage, req_id)
    if req_after and req_after["status"] != "pending":
        return {"ok": True, "settled": True, "request": req_after}
    return {"ok": True, "settled": False, "timeout": True, "request": req_after}


def _json_resp(status: int, obj: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(obj, ensure_ascii=False).encode("utf-8")


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    storage = board.storage
    bus = getattr(board, "stream_bus", None)
    try:
        if route == "/_board/api/runtime-requests" and method == "GET":
            expire_stale(storage)
            st = str((query.get("status") or [""])[0] or "")
            cid = int((query.get("chatId") or ["0"])[0] or 0)
            return _json_resp(200, {"ok": True, "items": list_requests(storage, status=st, chat_id=cid)})
        if route == "/_board/api/runtime-requests" and method == "POST":
            if not (is_local and auth.get("role") == "operator"):
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            req = create_request(
                storage,
                kind=str(data.get("kind") or "user_input"),
                title=str(data.get("title") or ""),
                payload=data.get("payload") if isinstance(data.get("payload"), dict) else {},
                task_id=int(data.get("taskId") or 0),
                chat_id=int(data.get("chatId") or 0),
                session_id=str(data.get("sessionId") or ""),
                harness=str(data.get("harness") or ""),
                response_capability=str(data.get("responseCapability") or "live"),
                bus=bus,
            )
            return _json_resp(201, {"ok": True, "request": req})
        if route.startswith("/_board/api/runtime-requests/") and route.endswith("/respond") and method == "POST":
            if not (is_local and auth.get("role") == "operator"):
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            parts = route.split("/")
            if len(parts) < 5 or not parts[4]:
                return _json_resp(400, {"ok": False, "error": "invalid request id"})
            req_id = parts[4]
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            res = respond_request(
                storage,
                req_id,
                data.get("answer"),
                responder=str(data.get("responder") or auth.get("actor") or "operator"),
                status=str(data.get("status") or "resolved"),
                bus=bus,
            )
            return _json_resp(200 if res.get("ok") else 409, res)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return _json_resp(400, {"ok": False, "error": f"invalid request parameter: {str(exc)[:180]}"})
    return None
