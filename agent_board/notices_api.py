"""HTTP API dispatcher for time-limited gateway broadcast notices (/_board/api/notices*)."""
from __future__ import annotations

import json
import time
from typing import Any

from . import notices_store


def _json(status: int, obj: dict[str, Any]):
    encoded = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return (
        status,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
        },
        encoded,
    )


def _parse_json(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _notify_mcp(notice: dict[str, Any], action: str) -> int:
    try:
        from . import mcp_http
        return int(mcp_http.notify_notices_changed(notice, action=action))
    except Exception:
        return 0


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    role = str(auth.get("role") or "")
    if method in ("GET", "HEAD") and route == "/_board/api/notices":
        is_project = role == "project"
        project = str(auth.get("project") or "") if is_project else _q(query, "project", "")
        include_expired = False if is_project else _q(query, "includeExpired", "0").lower() in ("1", "true", "yes")
        try:
            limit = max(1, min(100, int(_q(query, "limit", "30") or "30")))
        except (TypeError, ValueError):
            limit = 30
        active = notices_store.list_active_notices(board.storage, project=project, limit=limit)
        items = active if not include_expired else notices_store.list_notices(
            board.storage, include_expired=True, project=project, limit=limit,
        )
        return _json(200, {
            "ok": True,
            "asOf": time.strftime("%Y-%m-%d %H:%M:%S"),
            "activeCount": len(active),
            "active": active,
            "items": items,
        })

    if method != "POST":
        return _json(405, {"ok": False, "error": "不支持的请求方法"})

    if not is_local or role != "operator":
        return _json(403, {"ok": False, "error": "发布或管理网关通告需要本机 operator 权限"})

    payload = _parse_json(body)
    actor = str(payload.get("author") or payload.get("actor") or payload.get("agent") or "operator").strip()[:80] or "operator"

    if route in ("/_board/api/notices", "/_board/api/notices/publish"):
        ttl_raw = payload.get("ttlMinutes")
        if ttl_raw in (None, ""):
            ttl_raw = payload.get("ttlMin")
        if ttl_raw in (None, ""):
            ttl_raw = payload.get("ttl")
        try:
            notice = notices_store.create_notice(
                board.storage,
                content=str(payload.get("content") or payload.get("text") or ""),
                ttl_minutes=ttl_raw if ttl_raw not in (None, "") else notices_store.DEFAULT_TTL_MIN,
                level=str(payload.get("level") or "warn"),
                title=str(payload.get("title") or ""),
                project=str(payload.get("project") or ""),
                author=actor,
            )
        except ValueError as exc:
            return _json(400, {"ok": False, "error": str(exc)})
        board.notify_change(
            event_type="notice_published",
            actor=notice["author"],
            payload={
                "noticeId": notice["id"],
                "level": notice["level"],
                "ttlMinutes": notice["ttlMinutes"],
                "scope": notice["scope"],
                "content": notice["content"][:160],
            },
        )
        mcp_notified = _notify_mcp(notice, "published")
        return _json(200, {
            "ok": True,
            "notice": notice,
            "active": notices_store.list_active_notices(board.storage),
            "mcpNotified": mcp_notified,
        })

    if route == "/_board/api/notices/revoke":
        nid = payload.get("id") or payload.get("noticeId")
        notice = notices_store.revoke_notice(board.storage, nid, actor=actor)
        if not notice:
            return _json(404, {"ok": False, "error": "未找到有效通告或已被撤销"})
        board.notify_change(
            event_type="notice_revoked",
            actor=actor,
            payload={"noticeId": notice["id"]},
        )
        mcp_notified = _notify_mcp(notice, "revoked")
        return _json(200, {
            "ok": True,
            "notice": notice,
            "active": notices_store.list_active_notices(board.storage),
            "mcpNotified": mcp_notified,
        })

    if route == "/_board/api/notices/extend":
        nid = payload.get("id") or payload.get("noticeId")
        add_min = payload.get("addMinutes") or payload.get("minutes") or 30
        notice = notices_store.extend_notice(board.storage, nid, add_minutes=add_min, actor=actor)
        if not notice:
            return _json(404, {"ok": False, "error": "未找到生效中的通告"})
        board.notify_change(
            event_type="notice_extended",
            actor=actor,
            payload={"noticeId": notice["id"], "expiresAtIso": notice["expiresAtIso"]},
        )
        mcp_notified = _notify_mcp(notice, "extended")
        return _json(200, {
            "ok": True,
            "notice": notice,
            "active": notices_store.list_active_notices(board.storage),
            "mcpNotified": mcp_notified,
        })

    return _json(404, {"ok": False, "error": "未知通告接口"})
