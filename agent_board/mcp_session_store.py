"""Persistent MCP session lifecycle, remote idle grace window, and token-bound renewal."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from . import mcp_catalog, security

# 延长远程会话空闲 TTL 至 72 小时，避免长任务/跨天使用因 404 unknown sid 触发客户端重新 OAuth 授权
SESSION_TTL_SEC = 259200.0
REMOTE_SESSION_IDLE_GRACE_SEC = 900.0
SSE_KEEPALIVE_SEC = 10.0
SSE_WRITE_TIMEOUT_SEC = 30.0
SESSION_TOUCH_PERSIST_SEC = 60.0

_TOMBSTONES: dict[tuple[str, str], float] = {}


def sessions_file(board: Any) -> Path | None:
    if board is None or not getattr(board, "dir", None):
        return None
    return Path(board.dir) / "mcp-sessions.json"


def board_dir_key(board: Any) -> str:
    if board is None or not getattr(board, "dir", None):
        return ""
    try:
        return str(Path(board.dir).resolve())
    except Exception:
        return str(board.dir)


def _serialize_session(s: Any, *, soft_closed_at: float = 0.0) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "id": s.id,
        "version": s.version,
        "client_name": s.client_name,
        "client_version": s.client_version,
        "role": s.role,
        "auth_fp": s.auth_fp,
        "token_id": str((getattr(s, "token_meta", None) or {}).get("id") or ""),
        "agent": s.agent,
        "toolsets": sorted(s.toolsets),
        "readonly": bool(s.readonly),
        "is_local": bool(s.is_local),
        "project": s.project,
        "created": float(s.created),
        "last_seen": float(s.last_seen),
        "ready": bool(s.ready),
    }
    if soft_closed_at > 0:
        rec["soft_closed_at"] = float(soft_closed_at)
    return rec


def _prune_tombstones(now: float, max_age: float) -> None:
    stale = [k for k, ts in _TOMBSTONES.items() if (now - ts) > max_age]
    for k in stale:
        _TOMBSTONES.pop(k, None)


def mark_sessions_deleted(board: Any, sids: list[str] | tuple[str, ...] | set[str]) -> None:
    bdir = board_dir_key(board)
    now = time.time()
    for sid in sids:
        if sid:
            _TOMBSTONES[(bdir, str(sid))] = now


def purge_disk_sessions_locked(
    board: Any,
    *,
    sids: set[str] | None = None,
    token_id: str = "",
    remote_only: bool = False,
    clear_all: bool = False,
) -> None:
    fp = sessions_file(board)
    bdir = board_dir_key(board)
    now = time.time()
    records: dict[str, dict[str, Any]] = {}
    if fp is not None and fp.is_file():
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            raw = data.get("sessions") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                records = dict(raw)
        except Exception:
            records = {}
    if clear_all:
        for sid in list(records.keys()):
            _TOMBSTONES[(bdir, sid)] = now
        records = {}
    else:
        for sid in list(records.keys()):
            rec = records.get(sid)
            if not isinstance(rec, dict):
                records.pop(sid, None)
                continue
            hit_sid = bool(sids and sid in sids)
            hit_tok = bool(token_id and str(rec.get("token_id") or "") == token_id and (not remote_only or not bool(rec.get("is_local", True))))
            if hit_sid or hit_tok:
                _TOMBSTONES[(bdir, sid)] = now
                records.pop(sid, None)
        if sids:
            for sid in sids:
                _TOMBSTONES[(bdir, str(sid))] = now
    if fp is not None:
        try:
            security.write_private_text(fp, json.dumps({"version": 1, "sessions": records}, ensure_ascii=False))
        except Exception:
            pass


def save_sessions_locked(
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    board: Any,
    *,
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
) -> None:
    fp = sessions_file(board)
    if fp is None:
        return
    bdir = board_dir_key(board)
    now = time.time()
    _prune_tombstones(now, ttl_sec + grace_sec)
    records: dict[str, dict[str, Any]] = {}
    if fp.is_file():
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            disk_raw = data.get("sessions") if isinstance(data, dict) else None
            if isinstance(disk_raw, dict):
                for sid, rec in disk_raw.items():
                    if not isinstance(rec, dict):
                        continue
                    if (bdir, sid) in _TOMBSTONES:
                        continue
                    sc_at = float(rec.get("soft_closed_at") or 0.0)
                    last_seen = float(rec.get("last_seen") or 0.0)
                    if sc_at > 0 and (now - sc_at) <= grace_sec:
                        records[sid] = rec
                    elif sc_at == 0 and (now - last_seen) <= ttl_sec:
                        records[sid] = rec
        except Exception:
            pass
    for sid, s in sessions.items():
        if s.closed or now - s.last_seen > ttl_sec:
            records.pop(sid, None)
            continue
        if s.board_dir and bdir and s.board_dir != bdir:
            continue
        _TOMBSTONES.pop((bdir, sid), None)
        s.last_persisted = now
        records[sid] = _serialize_session(s)
    for sid, s in soft_closed.items():
        if sid in sessions and not sessions[sid].closed:
            continue
        if s.is_local and not getattr(s, "token_meta", None):
            continue
        sc_at = float(getattr(s, "soft_closed_at", 0.0) or s.last_seen)
        if now - sc_at > grace_sec:
            records.pop(sid, None)
            continue
        if s.board_dir and bdir and s.board_dir != bdir:
            continue
        _TOMBSTONES.pop((bdir, sid), None)
        records[sid] = _serialize_session(s, soft_closed_at=sc_at)
    try:
        payload = json.dumps({"version": 1, "sessions": records}, ensure_ascii=False)
        security.write_private_text(fp, payload)
    except Exception:
        pass


def evict_sessions_locked(
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    now: float,
    *,
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
    max_sessions: int = 2048,
) -> None:
    expired = [sid for sid, s in sessions.items() if now - s.last_seen > ttl_sec]
    for sid in expired:
        s = sessions.pop(sid, None)
        if (
            s is not None
            and getattr(s, "token_meta", None)
            and (now - s.last_seen) <= (ttl_sec + grace_sec)
        ):
            s.closed = True
            s.soft_closed_at = s.last_seen + ttl_sec
            soft_closed[sid] = s
    while len(sessions) >= max_sessions:
        oldest_sid = min(sessions.items(), key=lambda item: item[1].last_seen)[0]
        sessions.pop(oldest_sid, None)

    sc_expired = [
        sid for sid, s in soft_closed.items()
        if now - float(getattr(s, "soft_closed_at", 0.0) or s.last_seen) > grace_sec
    ]
    for sid in sc_expired:
        soft_closed.pop(sid, None)
    while len(soft_closed) > max_sessions:
        oldest_sc = min(
            soft_closed.items(),
            key=lambda item: float(getattr(item[1], "soft_closed_at", 0.0) or item[1].last_seen),
        )[0]
        soft_closed.pop(oldest_sc, None)


def _refresh_session_from_auth(sess: Any, auth: Any, now: float) -> None:
    sess.role = auth.role
    sess.internal_headers = auth.internal_headers
    sess.is_local = auth.is_local
    tmeta = dict(auth.token_meta or {})
    sess.token_meta = tmeta
    if auth.project:
        sess.project = auth.project
    elif sess.project:
        allowed_projs = [str(p).strip() for p in (tmeta.get("projects") or []) if str(p).strip()]
        if allowed_projs and sess.project not in allowed_projs:
            sess.project = ""
    if auth.role == "viewer":
        sess.readonly = True
    sess.client_ip = auth.client_ip
    sess.client_origin = auth.client_origin
    sess.client_host = auth.client_host
    sess.closed = False
    sess.soft_closed_at = 0.0
    sess.last_seen = now


def _build_session_from_record(
    sid: str,
    rec: dict[str, Any],
    auth: Any,
    board: Any,
    now: float,
    *,
    session_cls: Any,
    default_proto: str,
) -> Any:
    raw_toolsets = rec.get("toolsets")
    toolsets = (
        {str(x) for x in raw_toolsets if str(x) in mcp_catalog.ALL_TOOLSETS}
        if isinstance(raw_toolsets, list)
        else set(mcp_catalog.ALL_TOOLSETS)
    )
    if not toolsets:
        toolsets = set(mcp_catalog.ALL_TOOLSETS)
    return session_cls(
        id=sid,
        version=str(rec.get("version") or default_proto),
        client_name=str(rec.get("client_name") or "mcp-client"),
        client_version=str(rec.get("client_version") or ""),
        role=auth.role,
        auth_fp=auth.fingerprint,
        internal_headers=auth.internal_headers,
        agent=str(rec.get("agent") or "mcp-client"),
        toolsets=toolsets,
        readonly=bool(rec.get("readonly", False)),
        is_local=auth.is_local,
        project=auth.project or str(rec.get("project") or ""),
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        board_dir=board_dir_key(board),
        created=float(rec.get("created") or now),
        last_seen=now,
        ready=bool(rec.get("ready", True)),
        last_persisted=now,
    )


def restore_session_from_disk_locked(
    sid: str,
    board: Any,
    auth: Any,
    now: float,
    *,
    session_cls: Any,
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
    max_sessions: int = 2048,
    default_proto: str = "2025-03-26",
    allow_grace: bool = False,
) -> tuple[Any | None, bool]:
    if not sid or auth is None:
        return None, False
    fp = sessions_file(board)
    if fp is None or not fp.is_file():
        return None, False
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return None, False
    records = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(records, dict):
        return None, False
    rec = records.get(sid)
    if not isinstance(rec, dict):
        return None, False
    if str(rec.get("auth_fp") or "") != auth.fingerprint:
        return None, False

    bdir = board_dir_key(board)
    if (bdir, sid) in _TOMBSTONES:
        return None, False
    has_scoped_token = bool(auth.token_meta)
    last_seen = float(rec.get("last_seen") or 0.0)
    sc_at = float(rec.get("soft_closed_at") or 0.0)
    renewed = False
    if sc_at > 0:
        if not (allow_grace and has_scoped_token and (now - sc_at) <= grace_sec):
            return None, False
        renewed = True
    elif now - last_seen > ttl_sec:
        if not (allow_grace and has_scoped_token and (now - last_seen) <= (ttl_sec + grace_sec)):
            return None, False
        renewed = True

    sess = _build_session_from_record(
        sid, rec, auth, board, now, session_cls=session_cls, default_proto=default_proto
    )
    evict_sessions_locked(
        sessions, soft_closed, now, ttl_sec=ttl_sec, grace_sec=grace_sec, max_sessions=max_sessions
    )
    sessions[sid] = sess
    if renewed and board is not None:
        save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
    return sess, renewed


def get_or_renew_session(
    sid: str,
    *,
    board: Any,
    auth: Any,
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    lock: Any,
    session_cls: Any,
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
    max_sessions: int = 2048,
    default_proto: str = "2025-03-26",
    touch_persist_sec: float = SESSION_TOUCH_PERSIST_SEC,
    allow_renew: bool = False,
) -> tuple[Any | None, bool]:
    now = time.time()
    bdir = board_dir_key(board)
    can_token_renew = bool(auth is not None and bool(auth.token_meta) and (allow_renew or auth.is_local) and (bdir, sid) not in _TOMBSTONES)
    with lock:
        sess = sessions.get(sid)
        if sess is not None:
            if auth is not None and sess.auth_fp != auth.fingerprint:
                return sess, False
            if not sess.closed and now - sess.last_seen <= ttl_sec:
                sess.last_seen = now
                if board is not None and (now - float(getattr(sess, "last_persisted", 0.0) or 0.0)) >= touch_persist_sec:
                    save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
                return sess, False
            if can_token_renew and sess.auth_fp == auth.fingerprint and (now - sess.last_seen) <= (ttl_sec + grace_sec):
                _refresh_session_from_auth(sess, auth, now)
                if board is not None:
                    save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
                return sess, True
            sessions.pop(sid, None)
            mark_sessions_deleted(board, [sid])
            if board is not None:
                save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
            return None, False

        if can_token_renew:
            sc = soft_closed.get(sid)
            if sc is not None:
                sc_at = float(getattr(sc, "soft_closed_at", 0.0) or sc.last_seen)
                if (now - sc_at) > grace_sec:
                    soft_closed.pop(sid, None)
                    mark_sessions_deleted(board, [sid])
                elif sc.auth_fp != auth.fingerprint:
                    return None, False
                elif not sc.board_dir or not bdir or sc.board_dir == bdir:
                    soft_closed.pop(sid, None)
                    _refresh_session_from_auth(sc, auth, now)
                    evict_sessions_locked(
                        sessions, soft_closed, now, ttl_sec=ttl_sec, grace_sec=grace_sec, max_sessions=max_sessions
                    )
                    sessions[sid] = sc
                    if board is not None:
                        save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
                    return sc, True

        return restore_session_from_disk_locked(
            sid,
            board,
            auth,
            now,
            session_cls=session_cls,
            sessions=sessions,
            soft_closed=soft_closed,
            ttl_sec=ttl_sec,
            grace_sec=grace_sec,
            max_sessions=max_sessions,
            default_proto=default_proto,
            allow_grace=can_token_renew,
        )


def resume_latest_remote_session_for_auth(
    auth: Any,
    *,
    board: Any,
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    lock: Any,
    session_cls: Any,
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
    max_sessions: int = 2048,
    default_proto: str = "2025-03-26",
    req_agent: str = "",
    req_readonly: bool | None = None,
    req_toolsets: set[str] | None = None,
    req_project: str = "",
) -> tuple[Any | None, bool]:
    if auth is None or auth.is_local or not auth.token_meta:
        return None, False
    now = time.time()
    bdir = board_dir_key(board)

    def _compat(agent_val: str, ro_val: bool, ts_val: Any, proj_val: str) -> bool:
        if req_agent and str(agent_val or "") != req_agent:
            return False
        if req_readonly is True and not bool(ro_val):
            return False
        if req_toolsets is not None:
            ts_set = {str(x) for x in (ts_val or ())}
            if not ts_set.issubset(req_toolsets):
                return False
        if req_project and proj_val and str(proj_val) != req_project:
            return False
        return True

    with lock:
        active_cands = [
            s for s in sessions.values()
            if not s.closed
            and not s.is_local
            and s.auth_fp == auth.fingerprint
            and (not s.board_dir or not bdir or s.board_dir == bdir)
            and (now - s.last_seen) <= ttl_sec
            and _compat(s.agent, s.readonly, s.toolsets, s.project)
        ]
        if active_cands:
            if not req_agent and len(active_cands) > 1:
                return None, False
            best = max(active_cands, key=lambda s: s.last_seen)
            _refresh_session_from_auth(best, auth, now)
            if board is not None:
                save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
            return best, True

        sc_cands = [
            s for s in soft_closed.values()
            if not s.is_local
            and s.auth_fp == auth.fingerprint
            and (not s.board_dir or not bdir or s.board_dir == bdir)
            and (now - float(getattr(s, "soft_closed_at", 0.0) or s.last_seen)) <= grace_sec
            and _compat(s.agent, s.readonly, s.toolsets, s.project)
        ]
        if sc_cands:
            best_sc = max(sc_cands, key=lambda s: float(getattr(s, "soft_closed_at", 0.0) or s.last_seen))
            soft_closed.pop(best_sc.id, None)
            _refresh_session_from_auth(best_sc, auth, now)
            evict_sessions_locked(
                sessions, soft_closed, now, ttl_sec=ttl_sec, grace_sec=grace_sec, max_sessions=max_sessions
            )
            sessions[best_sc.id] = best_sc
            if board is not None:
                save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
            return best_sc, True

        fp = sessions_file(board)
        if fp is not None and fp.is_file():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                records = data.get("sessions") if isinstance(data, dict) else None
            except Exception:
                records = None
            if isinstance(records, dict):
                disk_cands: list[tuple[float, str, dict[str, Any]]] = []
                for sid, rec in records.items():
                    if not isinstance(rec, dict):
                        continue
                    if (bdir, sid) in _TOMBSTONES:
                        continue
                    if str(rec.get("auth_fp") or "") != auth.fingerprint or bool(rec.get("is_local", True)):
                        continue
                    if not _compat(
                        str(rec.get("agent") or ""),
                        bool(rec.get("readonly", False)),
                        rec.get("toolsets") or (),
                        str(rec.get("project") or ""),
                    ):
                        continue
                    sc_at = float(rec.get("soft_closed_at") or 0.0)
                    last_seen = float(rec.get("last_seen") or 0.0)
                    if sc_at > 0 and (now - sc_at) <= grace_sec:
                        disk_cands.append((sc_at, sid, rec))
                    elif sc_at == 0 and (now - last_seen) <= (ttl_sec + grace_sec):
                        disk_cands.append((last_seen, sid, rec))
                if disk_cands:
                    _, best_sid, best_rec = max(disk_cands, key=lambda item: item[0])
                    sess = _build_session_from_record(
                        best_sid, best_rec, auth, board, now, session_cls=session_cls, default_proto=default_proto
                    )
                    evict_sessions_locked(
                        sessions, soft_closed, now, ttl_sec=ttl_sec, grace_sec=grace_sec, max_sessions=max_sessions
                    )
                    sessions[best_sid] = sess
                    if board is not None:
                        save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
                    return sess, True
    return None, False


def soft_close_or_delete_session_locked(
    sid: str,
    *,
    is_local: bool,
    auth: Any,
    board: Any,
    sessions: dict[str, Any],
    soft_closed: dict[str, Any],
    session_cls: Any,
    ttl_sec: float = SESSION_TTL_SEC,
    grace_sec: float = REMOTE_SESSION_IDLE_GRACE_SEC,
    max_sessions: int = 2048,
    default_proto: str = "2025-03-26",
) -> tuple[int, str]:
    sess = sessions.get(sid)
    if sess is None:
        sess, _ = restore_session_from_disk_locked(
            sid,
            board,
            auth,
            time.time(),
            session_cls=session_cls,
            sessions=sessions,
            soft_closed=soft_closed,
            ttl_sec=ttl_sec,
            grace_sec=grace_sec,
            max_sessions=max_sessions,
            default_proto=default_proto,
            allow_grace=False,
        )
    if sess is None:
        return 404, "Unknown Mcp-Session-Id"
    if sess.auth_fp != auth.fingerprint:
        return 403, "Session credential mismatch"
    sess.closed = True
    sessions.pop(sid, None)
    if not is_local and bool(auth.token_meta):
        sess.soft_closed_at = time.time()
        soft_closed[sid] = sess
    else:
        soft_closed.pop(sid, None)
        mark_sessions_deleted(board, [sid])
    save_sessions_locked(sessions, soft_closed, board, ttl_sec=ttl_sec, grace_sec=grace_sec)
    return 204, ""


def sync_soft_closed_for_token_locked(
    soft_closed: dict[str, Any],
    token_id: str,
    updated_rec: dict[str, Any],
    allow_remote: bool,
    allow_remote_write: bool,
    internal_headers_fn: Any,
    board: Any,
) -> None:
    new_role = str(updated_rec.get("role") or "viewer")
    sc_sids = [
        sid for sid, sess in soft_closed.items()
        if not sess.is_local and str((sess.token_meta or {}).get("id") or "") == token_id
    ]
    if not allow_remote:
        for sid in sc_sids:
            sc_sess = soft_closed.pop(sid, None)
            if sc_sess is not None:
                sc_sess.closed = True
        purge_disk_sessions_locked(board, token_id=token_id, remote_only=True)
        return
    eff_role = "operator" if (new_role == "operator" and allow_remote_write) else "viewer"
    for sid in sc_sids:
        sc_sess = soft_closed.get(sid)
        if sc_sess is None:
            continue
        sc_sess.token_meta = dict(updated_rec)
        sc_sess.role = eff_role
        if eff_role == "viewer":
            sc_sess.readonly = True
        sc_sess.internal_headers = internal_headers_fn(eff_role)
