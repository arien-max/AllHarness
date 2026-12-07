"""HTTP API dispatcher for AllHarness Self-Evolution Usage Telemetry (/_board/api/usage*)."""
from __future__ import annotations

import json
from typing import Any

from . import usage_telemetry


def _json_resp(status: int, data: dict[str, Any], extra_headers: dict[str, str] | None = None):
    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    hdrs = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "Content-Length": str(len(encoded)),
    }
    if extra_headers:
        hdrs.update(extra_headers)
    return status, hdrs, encoded


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _q_int(query: dict[str, list[str]], key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(_q(query, key, str(default)))))
    except (TypeError, ValueError):
        return default


def _q_bool(query: dict[str, list[str]], key: str) -> bool:
    return _q(query, key, "").strip().lower() in ("1", "true", "yes", "on")


def _parse_body(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    headers: Any,
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    if route != "/_board/api/usage" and not route.startswith("/_board/api/usage/"):
        return None

    role = str(auth.get("role") or "")
    token_project = usage_telemetry._norm_project(auth.get("project") or "")
    is_project = role == "project"
    is_operator = role == "operator" and bool(is_local)
    can_read = is_project or role in ("operator", "viewer")
    store = usage_telemetry.get_store(board)

    try:
        if method in ("GET", "HEAD"):
            if not can_read:
                return _json_resp(403, {"ok": False, "error": "需要有效会话才能读取自进化使用日志"})

            if route == "/_board/api/usage":
                req_proj = _q(query, "project", "").strip()
                if is_project:
                    if req_proj and req_proj.lower() != "all" and usage_telemetry._norm_project(req_proj) != token_project:
                        return _json_resp(403, {"ok": False, "error": f"项目令牌只能读取 {token_project} 的日志"})
                    proj = token_project
                else:
                    proj = req_proj
                res = store.query(
                    project=proj,
                    source=_q(query, "source", ""),
                    category=_q(query, "category", ""),
                    outcome=_q(query, "outcome", ""),
                    signal=_q(query, "signal", ""),
                    evolution_status=_q(query, "evolutionStatus", _q(query, "evolution_status", "")),
                    tag=_q(query, "tag", ""),
                    pinned_only=_q_bool(query, "pinnedOnly"),
                    actor=_q(query, "actor", ""),
                    model=_q(query, "model", ""),
                    q=_q(query, "q", ""),
                    days=_q_int(query, "days", 0, 0, 365),
                    page=_q_int(query, "page", 1, 1, 10000),
                    page_size=_q_int(query, "pageSize", 20, 1, 100),
                    before_id=_q_int(query, "beforeId", 0, 0, 10_000_000),
                )
                return _json_resp(200, res)

            if route == "/_board/api/usage/detail":
                lid = _q_int(query, "id", 0, 0, 10_000_000)
                item = store.get_detail(lid)
                if not item:
                    return _json_resp(404, {"ok": False, "error": f"未找到使用日志 #{lid}"})
                if is_project and item.get("project") and item.get("project") != token_project:
                    return _json_resp(403, {"ok": False, "error": "项目令牌无权查看其他项目日志详情"})
                return _json_resp(200, {"ok": True, "item": item})

            if route == "/_board/api/usage/analytics":
                req_proj = _q(query, "project", "").strip()
                proj = token_project if is_project else req_proj
                days = _q_int(query, "days", 14, 1, 90)
                return _json_resp(200, store.analytics(days=days, project=proj))

            if route == "/_board/api/usage/health":
                return _json_resp(200, {"ok": True, "health": store.health()})

            if route == "/_board/api/usage/export":
                req_proj = _q(query, "project", "").strip()
                proj = token_project if is_project else req_proj
                fmt = _q(query, "format", "jsonl")
                res = store.export_dataset(
                    fmt=fmt,
                    project=proj,
                    source=_q(query, "source", ""),
                    outcome=_q(query, "outcome", ""),
                    signal=_q(query, "signal", ""),
                    evolution_status=_q(query, "evolutionStatus", ""),
                    tag=_q(query, "tag", ""),
                    pinned_only=_q_bool(query, "pinnedOnly"),
                    days=_q_int(query, "days", 30, 1, 365),
                    limit=_q_int(query, "limit", 1000, 1, 5000),
                )
                if _q_bool(query, "raw"):
                    raw_bytes = str(res.get("content") or "").encode("utf-8")
                    return (
                        200,
                        {
                            "Content-Type": str(res.get("mime") or "text/plain; charset=utf-8"),
                            "Content-Disposition": f'attachment; filename="{res.get("filename", "usage-export.txt")}"',
                            "Cache-Control": "no-store",
                            "Content-Length": str(len(raw_bytes)),
                        },
                        raw_bytes,
                    )
                return _json_resp(200, res)

            return _json_resp(404, {"ok": False, "error": "unknown usage telemetry endpoint"})

        if method == "POST":
            payload = _parse_body(body)

            if route == "/_board/api/usage/ingest":
                if not (is_operator or is_project):
                    return _json_resp(403, {"ok": False, "error": "需要本机 operator 会话或有效项目令牌才能上报使用日志"})
                raw_items = payload.get("items") if isinstance(payload.get("items"), list) else [payload]
                accepted = 0
                dropped = 0
                for item in raw_items[:256]:
                    if not isinstance(item, dict) or not item:
                        continue
                    ev = dict(item)
                    if is_project:
                        supplied = usage_telemetry._norm_project(ev.get("project") or "")
                        if supplied and supplied != token_project:
                            return _json_resp(403, {"ok": False, "error": f"项目令牌只能为 {token_project} 上报日志"})
                        ev["project"] = token_project
                    elif not ev.get("project"):
                        ev["project"] = str(getattr(board, "default_project", "") or "")
                    if store.enqueue(ev):
                        accepted += 1
                    else:
                        dropped += 1
                return _json_resp(200, {"ok": True, "accepted": accepted, "dropped": dropped})

            if route == "/_board/api/usage/beacon":
                if not can_read:
                    return _json_resp(403, {"ok": False, "error": "需要有效会话才能发送页面使用埋点"})
                raw_items = payload.get("items") if isinstance(payload.get("items"), list) else [payload]
                accepted = 0
                for item in raw_items[:64]:
                    if not isinstance(item, dict):
                        continue
                    ev = dict(item)
                    ev.setdefault("source", "gateway_ui")
                    ev.setdefault("category", "ui")
                    if is_project:
                        ev["project"] = token_project
                    elif not ev.get("project"):
                        ev["project"] = str(getattr(board, "default_project", "") or "")
                    ev.setdefault("actor", role or "viewer")
                    if store.enqueue(ev):
                        accepted += 1
                return _json_resp(200, {"ok": True, "accepted": accepted})

            if not is_operator:
                return _json_resp(403, {"ok": False, "error": "需要本机 operator 会话才能标记或清理自进化日志"})

            if route == "/_board/api/usage/tag":
                lid = usage_telemetry._safe_int(payload.get("id"), 0)
                res = store.curate(
                    lid,
                    manual_tags=payload.get("manualTags"),
                    add_tags=payload.get("addTags"),
                    remove_tags=payload.get("removeTags"),
                    evolution_status=payload.get("evolutionStatus"),
                    feedback=payload.get("feedback"),
                    pinned=payload.get("pinned") if "pinned" in payload else None,
                    curator_note=payload.get("curatorNote"),
                    curated_by=str(payload.get("curatedBy") or "operator"),
                )
                return _json_resp(200 if res.get("ok") else 404, res)

            if route == "/_board/api/usage/batch-tag":
                ids = payload.get("ids") if isinstance(payload.get("ids"), list) else []
                if not ids:
                    return _json_resp(400, {"ok": False, "error": "缺少 ids 列表"})
                res = store.batch_curate(
                    ids,
                    add_tags=payload.get("addTags"),
                    remove_tags=payload.get("removeTags"),
                    evolution_status=payload.get("evolutionStatus"),
                    feedback=payload.get("feedback"),
                    pinned=payload.get("pinned") if "pinned" in payload else None,
                    curator_note=payload.get("curatorNote"),
                    curated_by=str(payload.get("curatedBy") or "operator"),
                )
                return _json_resp(200, res)

            if route == "/_board/api/usage/prune":
                days = usage_telemetry._safe_int(payload.get("retentionDays", 30), 30)
                max_rows = usage_telemetry._safe_int(payload.get("maxRows", 100_000), 100_000)
                dry_run = bool(payload.get("dryRun", False))
                return _json_resp(200, store.prune(retention_days=days, max_rows=max_rows, dry_run=dry_run))

            return _json_resp(404, {"ok": False, "error": "unknown usage telemetry endpoint"})

        return _json_resp(405, {"ok": False, "error": "method not allowed"})
    except Exception as exc:
        return _json_resp(500, {"ok": False, "error": f"使用日志接口异常: {type(exc).__name__}"})
