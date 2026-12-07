"""Persistent durable mutation receipts and payload-hash conflict guard (P0-1).

Inspired by:
- ``stablyai/orca`` (``orchestration-mutation-executor.ts``): durable
  ``MutationReceiptRow`` keyed by ``(caller_fingerprint, request_id)``,
  canonical ``payload_hash`` mismatch rejection (``effectsApplied: false``),
  and ``isReplayOnlyRequest`` safety.
- ``pingdotgg/t3code`` (``CommandReceiptStore.ts``): idempotent command receipt
  table with ``insertIfAbsent`` semantics.

Adapted for AllHarness (Python 3.11+ stdlib + SQLite WAL): O(1) zero-overhead
pass-through when no ``request_id`` / ``idempotencyKey`` is supplied, atomic
``BEGIN IMMEDIATE`` claim-or-replay, and throttled TTL garbage collection.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from . import env_compat

_DEFAULT_TTL_SEC = 86400.0
_PENDING_STALE_SEC = 120.0
_MUTATING_METHODS = frozenset(("POST", "PUT", "PATCH", "DELETE"))
_SKIP_ROUTES = frozenset((
    "/_board/api/unlock",
    "/_board/api/lock",
    "/_board/api/stream",
    "/_board/api/events",
    "/_board/api/auth/setup",
    "/_board/api/remote-approval/decide",
))

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mutation_receipts (
    caller_fp TEXT NOT NULL,
    request_id TEXT NOT NULL,
    method TEXT NOT NULL,
    route TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    status_code INTEGER NOT NULL DEFAULT 200,
    body_json TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (caller_fp, request_id)
);
CREATE INDEX IF NOT EXISTS idx_mutation_receipts_exp ON mutation_receipts(expires_at);
"""

_WRITE_COUNTER = 0
_WRITE_LOCK = threading.Lock()


def ensure_schema(storage: Any) -> None:
    if storage is None or not hasattr(storage, "conn"):
        return
    with storage._db_lock:
        for stmt in _SCHEMA_SQL.split(";"):
            s = stmt.strip()
            if s:
                storage.conn.execute(s)
        storage.conn.commit()


def _header(headers: Any, name: str) -> str:
    if not headers:
        return ""
    wanted = name.lower()
    try:
        items = headers.items()
    except AttributeError:
        return ""
    for k, v in items:
        if str(k).lower() == wanted:
            return str(v or "").strip()
    return ""


def extract_request_id(headers: Any, body: bytes) -> str:
    """Fast-path extraction of ``X-Request-Id`` / ``X-Idempotency-Key`` or JSON body key."""
    rid = _header(headers, "x-request-id") or _header(headers, "x-idempotency-key")
    if rid:
        return rid[:120]
    if not body or (b"requestId" not in body and b"idempotencyKey" not in body):
        return ""
    try:
        parsed = json.loads(body)
    except Exception:
        return ""
    if isinstance(parsed, dict):
        val = parsed.get("requestId") or parsed.get("idempotencyKey") or ""
        return str(val).strip()[:120]
    return ""


def compute_payload_hash(method: str, route: str, body: bytes) -> str:
    """Compute canonical SHA-256 over method + route + normalized JSON or raw body."""
    m = str(method or "").upper()
    r = str(route or "").rstrip("/")
    norm_body = ""
    if body:
        try:
            parsed = json.loads(body)
            norm_body = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        except Exception:
            norm_body = hashlib.sha256(body).hexdigest()
    raw = f"{m}:{r}:{norm_body}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _caller_fingerprint(headers: Any, is_local: bool, auth: dict[str, Any] | None = None, query: dict | None = None) -> str:
    cred = ""
    try:
        from . import api as _board_api
        cred = str(_board_api._extract_credential(headers, query or {}) or "")
    except Exception:
        pass
    if not cred:
        cred = (
            _header(headers, env_compat.PROJECT_TOKEN_HEADER.lower())
            or _header(headers, env_compat.LEGACY_PROJECT_TOKEN_HEADER.lower())
            or _header(headers, "x-maintenance-key")
            or _header(headers, "authorization")
            or _header(headers, "cookie")
        )
    role = str((auth or {}).get("role") or ("local" if is_local else "remote"))
    proj = str((auth or {}).get("project") or "")
    if cred:
        digest = hashlib.sha256(cred.encode("utf-8", errors="ignore")).hexdigest()[:24]
        return f"{role}:{proj}:{digest}"
    return f"{role}:{proj}:{'local' if is_local else 'remote'}"


def _json_resp(status: int, obj: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _maybe_gc(storage: Any, now: float) -> None:
    global _WRITE_COUNTER
    with _WRITE_LOCK:
        _WRITE_COUNTER += 1
        do_gc = (_WRITE_COUNTER % 64) == 0
    if not do_gc:
        return
    try:
        with storage._db_lock:
            with storage.conn:
                storage.conn.execute("DELETE FROM mutation_receipts WHERE expires_at < ?", (now,))
    except Exception:
        pass


def wrap_dispatch(
    method: str,
    path: str,
    headers: Any,
    body: bytes,
    is_local: bool,
    board: Any,
    next_fn: Callable[[], tuple[int, dict[str, str], bytes]],
    *,
    require_auth: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """Wrap mutating ``/_board/api/*`` calls with durable idempotency & mismatch rejection."""
    m = str(method or "").upper()
    if m not in _MUTATING_METHODS or board is None or not hasattr(board, "storage"):
        return next_fn()

    parts = urlsplit(path)
    route = parts.path.rstrip("/")
    if not (route == "/_board/api" or route.startswith("/_board/api/")) or route in _SKIP_ROUTES:
        return next_fn()
    if route in ("/_board/api/executions/begin", "/_board/api/v1/executions/begin") and not (
        _header(headers, "x-request-id") or _header(headers, "x-idempotency-key")
    ):
        # Delegate body-level `idempotencyKey` to execution_recovery's native (task_id, action, idempotency_key) table.
        return next_fn()

    req_id = extract_request_id(headers, body)
    if not req_id:
        return next_fn()

    from urllib.parse import parse_qs as _parse_qs
    query = _parse_qs(parts.query)
    auth: dict[str, Any] | None = None
    if require_auth:
        try:
            from . import api as _board_api
            auth = _board_api.auth_context(headers, is_local, True, query, board=board)
            if not auth and route.startswith("/_board/api/openai-providers"):
                _kind, cred_role = _board_api.credential_kind(_board_api._extract_credential(headers, query))
                if _kind == "ticket" and cred_role in ("viewer", "operator"):
                    auth = {"role": cred_role, "project": ""}
        except Exception:
            auth = None
        if not auth:
            # Never claim or replay receipts for unauthenticated requests; delegate to normal 403 path.
            return next_fn()

    storage = board.storage
    ensure_schema(storage)
    caller_fp = _caller_fingerprint(headers, is_local, auth, query)
    payload_hash = compute_payload_hash(m, route, body)
    replay_only = _header(headers, "x-replay-only").lower() in ("1", "true", "yes")
    now = time.time()
    expires_at = now + _DEFAULT_TTL_SEC

    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute(
                "SELECT method, route, payload_hash, state, status_code, body_json, updated_at, expires_at "
                "FROM mutation_receipts WHERE caller_fp = ? AND request_id = ?",
                (caller_fp, req_id),
            ).fetchone()
            if row is not None and float(row["expires_at"] or 0.0) > now:
                if row["method"] != m or row["route"] != route or row["payload_hash"] != payload_hash:
                    storage.conn.rollback()
                    return _json_resp(409, {
                        "ok": False,
                        "code": "request_mismatch",
                        "effectsApplied": False,
                        "requestId": req_id,
                        "error": "request_id already used with a different method, route, or payload",
                    })
                state = str(row["state"] or "")
                if state == "completed":
                    storage.conn.rollback()
                    raw_cached = str(row["body_json"] or "{}")
                    try:
                        parsed_cached = json.loads(raw_cached)
                        if isinstance(parsed_cached, dict) and parsed_cached.get("deduplicated") is False:
                            parsed_cached["deduplicated"] = True
                            raw_cached = json.dumps(parsed_cached, ensure_ascii=False)
                    except Exception:
                        pass
                    cached_body = raw_cached.encode("utf-8")
                    return (
                        int(row["status_code"] or 200),
                        {
                            "Content-Type": "application/json; charset=utf-8",
                            "X-Idempotency-Replayed": "true",
                        },
                        cached_body,
                    )
                if state == "pending":
                    age = now - float(row["updated_at"] or 0.0)
                    if age < _PENDING_STALE_SEC:
                        storage.conn.rollback()
                        return _json_resp(409, {
                            "ok": False,
                            "code": "request_in_progress",
                            "effectsApplied": None,
                            "requestId": req_id,
                            "error": "mutation with this request_id is currently in progress",
                        })

            if replay_only:
                storage.conn.rollback()
                return _json_resp(409, {
                    "ok": False,
                    "code": "retry_not_replayable",
                    "effectsApplied": False,
                    "requestId": req_id,
                    "error": "no completed receipt found for replay-only retry",
                })

            storage.conn.execute(
                """INSERT OR REPLACE INTO mutation_receipts(
                       caller_fp, request_id, method, route, payload_hash,
                       state, status_code, body_json, created_at, updated_at, expires_at
                   ) VALUES (?, ?, ?, ?, ?, 'pending', 0, '', ?, ?, ?)""",
                (caller_fp, req_id, m, route, payload_hash, now, now, expires_at),
            )
            storage.conn.commit()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise

    try:
        status, resp_headers, resp_body = next_fn()
    except BaseException:
        with storage._db_lock:
            try:
                with storage.conn:
                    storage.conn.execute(
                        "DELETE FROM mutation_receipts WHERE caller_fp = ? AND request_id = ? AND state = 'pending'",
                        (caller_fp, req_id),
                    )
            except Exception:
                pass
        raise

    if int(status) >= 500:
        with storage._db_lock:
            try:
                with storage.conn:
                    storage.conn.execute(
                        "DELETE FROM mutation_receipts WHERE caller_fp = ? AND request_id = ? AND state = 'pending'",
                        (caller_fp, req_id),
                    )
            except Exception:
                pass
        return status, resp_headers, resp_body

    body_text = resp_body.decode("utf-8", errors="replace") if isinstance(resp_body, (bytes, bytearray)) else str(resp_body or "")
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """UPDATE mutation_receipts
                   SET state = 'completed', status_code = ?, body_json = ?, updated_at = ?
                   WHERE caller_fp = ? AND request_id = ?""",
                (int(status), body_text, time.time(), caller_fp, req_id),
            )
    _maybe_gc(storage, now)
    return status, resp_headers, resp_body


def list_receipts(storage: Any, *, limit: int = 50) -> list[dict[str, Any]]:
    ensure_schema(storage)
    lim = max(1, min(200, int(limit or 50)))
    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT caller_fp, request_id, method, route, payload_hash, state, status_code, created_at, updated_at, expires_at "
            "FROM mutation_receipts ORDER BY updated_at DESC LIMIT ?",
            (lim,),
        ).fetchall()
    return [dict(r) for r in rows]


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    if route == "/_board/api/receipts" and method == "GET":
        if not (is_local and auth.get("role") == "operator"):
            return _json_resp(403, {"ok": False, "error": "local operator required"})
        lim = int((query.get("limit") or ["50"])[0] or 50)
        return _json_resp(200, {"ok": True, "receipts": list_receipts(board.storage, limit=lim)})
    return None
