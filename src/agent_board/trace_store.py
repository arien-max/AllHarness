"""Universal multi-project Agent Trace store and adapter registry (SQLite WAL)."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

_SAFE_KEY = re.compile(r"[^a-zA-Z0-9_.-]+")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BATCH = 100
MAX_TRACES_RETAINED = 5000


def norm_project_key(value: str, default: str = "default") -> str:
    raw = str(value or "").strip().strip("@").strip("/")
    if not raw:
        return default
    cleaned = _SAFE_KEY.sub("-", raw).strip("-.")[:48]
    return cleaned or default


def _text(value: Any, limit: int = 0) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if limit > 0 and len(s) > limit:
        return s[:limit] + f"…<truncated:{len(s)}>"
    return s


def _int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _json_dumps(value: Any, default: str = "{}") -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return default


def _json_loads(raw: Any, fallback: Any) -> Any:
    if raw is None or raw == "":
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(str(raw))
        return parsed if parsed is not None else fallback
    except Exception:
        return fallback


def parse_epoch_ms(value: Any) -> int:
    """Convert epoch ms, epoch seconds, or ISO-8601 string into epoch milliseconds."""
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return 0
        # Values < 1e11 are seconds; >= 1e11 are milliseconds
        return int(num * 1000) if num < 100_000_000_000 else int(num)
    s = str(value).strip()
    if not s:
        return 0
    try:
        num = float(s)
        return int(num * 1000) if num < 100_000_000_000 else int(num)
    except ValueError:
        pass
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        return int(dt.timestamp() * 1000)
    except Exception:
        return 0


def validate_loopback_base_url(base_url: str) -> str:
    """Ensure adapter baseUrl only targets http/https loopback hosts (SSRF guard)."""
    raw = str(base_url or "").strip().rstrip("/")
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError("baseUrl 仅允许 http 或 https 协议")
    host = (parts.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(f"出于安全限制，拉取适配器仅允许本机回环地址（127.0.0.1 / localhost / ::1），收到: {host or 'empty'}")
    return raw


def ensure_schema(storage: Any) -> None:
    if getattr(storage, "_trace_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_trace_schema_ready", False):
            return
        with storage.conn:
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_traces (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT 'default',
                    run_id TEXT NOT NULL DEFAULT '',
                    conversation_id TEXT NOT NULL DEFAULT '',
                    actor_id TEXT NOT NULL DEFAULT '',
                    actor_username TEXT NOT NULL DEFAULT '',
                    actor_name TEXT NOT NULL DEFAULT '',
                    actor_role TEXT NOT NULL DEFAULT '',
                    operator TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'push',
                    adapter_kind TEXT NOT NULL DEFAULT 'generic',
                    scope TEXT NOT NULL DEFAULT 'general',
                    model TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    message TEXT NOT NULL DEFAULT '',
                    answer_preview TEXT NOT NULL DEFAULT '',
                    failure TEXT NOT NULL DEFAULT '',
                    started_at INTEGER NOT NULL DEFAULT 0,
                    ended_at INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    rounds INTEGER NOT NULL DEFAULT 0,
                    calls INTEGER NOT NULL DEFAULT 0,
                    failed_calls INTEGER NOT NULL DEFAULT 0,
                    repairs INTEGER NOT NULL DEFAULT 0,
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(project, trace_id)
                )
                """
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_traces_started ON agent_traces(started_at DESC, id DESC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_traces_proj_started ON agent_traces(project, started_at DESC, id DESC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_traces_actor ON agent_traces(actor_name, actor_id, started_at DESC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_traces_status ON agent_traces(status, started_at DESC)"
            )
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trace_adapters (
                    project TEXT PRIMARY KEY,
                    label TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'push',
                    adapter_kind TEXT NOT NULL DEFAULT 'generic',
                    base_url TEXT NOT NULL DEFAULT '',
                    runs_path TEXT NOT NULL DEFAULT '/api/engine-trace/runs',
                    detail_path TEXT NOT NULL DEFAULT '/api/engine-trace/runs/{traceId}',
                    auth_header TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_sync_at REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL
                )
                """
            )
        storage._trace_schema_ready = True


def _extract_actor(payload: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    raw_actor = payload.get("actor")
    actor_dict: dict[str, Any] = raw_actor if isinstance(raw_actor, dict) else {}
    actor_str = raw_actor.strip() if isinstance(raw_actor, str) else ""

    actor_id = _text(
        actor_dict.get("userId")
        or actor_dict.get("id")
        or actor_dict.get("actorId")
        or payload.get("userId")
        or payload.get("user_id")
        or payload.get("actorId")
        or payload.get("actor_id")
        or "",
        64,
    )
    actor_username = _text(
        actor_dict.get("username")
        or actor_dict.get("actorUsername")
        or payload.get("username")
        or payload.get("actorUsername")
        or payload.get("actor_username")
        or "",
        64,
    )
    actor_name = _text(
        actor_dict.get("displayName")
        or actor_dict.get("name")
        or actor_dict.get("label")
        or payload.get("userDisplayName")
        or payload.get("displayName")
        or payload.get("actorName")
        or payload.get("actor_name")
        or payload.get("actorLabel")
        or actor_str
        or "",
        96,
    )
    actor_role = _text(
        actor_dict.get("role")
        or payload.get("actorRole")
        or payload.get("actor_role")
        or payload.get("role")
        or "",
        32,
    )
    operator = _text(
        payload.get("operator")
        or actor_name
        or actor_username
        or (f"user:{actor_id}" if actor_id else "")
        or "system",
        64,
    )
    label = actor_name or actor_username or (f"#{actor_id}" if actor_id else "") or operator or "system"
    return actor_id, actor_username, actor_name, actor_role, operator, label


def normalize_trace(project: str, payload: dict[str, Any], *, default_source: str = "push") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("trace payload must be a JSON object")
    proj = norm_project_key(str(payload.get("project") or project or "default"))
    trace_id = _text(
        payload.get("traceId") or payload.get("trace_id") or payload.get("id") or f"tr_{uuid.uuid4().hex[:20]}",
        64,
    )
    run_id = _text(payload.get("runId") or payload.get("run_id") or "", 64)
    conv_id = _text(payload.get("conversationId") or payload.get("conversation_id") or "", 64)

    actor_id, actor_username, actor_name, actor_role, operator, actor_label = _extract_actor(payload)

    source = _text(payload.get("source") or default_source or "push", 24) or "push"
    adapter_kind = _text(payload.get("adapterKind") or payload.get("adapter_kind") or "generic", 32) or "generic"
    scope = _text(payload.get("scope") or "general", 48) or "general"
    model = _text(payload.get("model") or "", 128)
    status = _text(payload.get("status") or "completed", 24).lower() or "completed"

    message = _text(payload.get("message") or payload.get("userMessage") or payload.get("promptText") or payload.get("input") or "", 4000)
    answer_raw = payload.get("answer") if payload.get("answer") is not None else payload.get("output")
    answer_preview = _text(payload.get("answerPreview") or answer_raw or "", 1200)
    failure = _text(payload.get("failure") or payload.get("error") or "", 1000)

    now_ms = int(time.time() * 1000)
    started_at = parse_epoch_ms(payload.get("startedAt") or payload.get("started_at")) or now_ms
    ended_at = parse_epoch_ms(payload.get("endedAt") or payload.get("ended_at"))
    duration_ms = max(0, _int(payload.get("durationMs") or payload.get("duration_ms"), 0))
    if duration_ms == 0 and ended_at > started_at:
        duration_ms = ended_at - started_at

    raw_metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    rounds_list = payload.get("rounds") if isinstance(payload.get("rounds"), list) else []
    calls_list = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    repairs_list = payload.get("repairs") if isinstance(payload.get("repairs"), list) else []

    rounds_count = _int(raw_metrics.get("rounds"), len(rounds_list))
    calls_count = _int(raw_metrics.get("calls"), len(calls_list))
    failed_count = _int(
        raw_metrics.get("failed"),
        sum(1 for c in calls_list if isinstance(c, dict) and c.get("ok") is False),
    )
    repairs_count = _int(raw_metrics.get("coercions") or raw_metrics.get("repairs"), len(repairs_list))

    metrics = dict(raw_metrics)
    metrics["rounds"] = rounds_count
    metrics["calls"] = calls_count
    metrics["failed"] = failed_count
    metrics["coercions"] = repairs_count
    metrics["actor"] = {
        "userId": actor_id,
        "username": actor_username,
        "displayName": actor_name,
        "label": actor_label,
        "role": actor_role,
    }

    detail: dict[str, Any] = {}
    for k in ("prompt", "rounds", "calls", "repairs", "graph", "extra"):
        if payload.get(k) is not None:
            detail[k] = payload.get(k)
    if answer_raw is not None:
        detail["answer"] = _text(answer_raw, 24000)
    if message:
        detail["message"] = message
    if failure:
        detail["failure"] = failure

    return {
        "trace_id": trace_id,
        "project": proj,
        "run_id": run_id,
        "conversation_id": conv_id,
        "actor_id": actor_id,
        "actor_username": actor_username,
        "actor_name": actor_name,
        "actor_role": actor_role,
        "operator": operator,
        "actor_label": actor_label,
        "source": source,
        "adapter_kind": adapter_kind,
        "scope": scope,
        "model": model,
        "status": status,
        "message": message,
        "answer_preview": answer_preview,
        "failure": failure,
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_ms": duration_ms,
        "rounds": rounds_count,
        "calls": calls_count,
        "failed_calls": failed_count,
        "repairs": repairs_count,
        "metrics_json": _json_dumps(metrics, "{}"),
        "detail_json": _json_dumps(detail, "{}"),
    }


def _row_to_item(row: Any, *, include_detail: bool = False) -> dict[str, Any]:
    metrics = _json_loads(row["metrics_json"], {})
    actor_id = row["actor_id"] or ""
    actor_username = row["actor_username"] or ""
    actor_name = row["actor_name"] or ""
    actor_role = row["actor_role"] or ""
    operator = row["operator"] or ""
    actor_label = actor_name or actor_username or (f"#{actor_id}" if actor_id else "") or operator or "system"
    detail = _json_loads(row["detail_json"], {}) if include_detail else None
    has_detail = bool(row["detail_json"] and row["detail_json"] != "{}")
    item: dict[str, Any] = {
        "traceId": row["trace_id"],
        "project": row["project"],
        "runId": row["run_id"],
        "conversationId": row["conversation_id"],
        "userId": actor_id,
        "username": actor_username,
        "userDisplayName": actor_name,
        "actorLabel": actor_label,
        "actorRole": actor_role,
        "operator": operator,
        "actor": {
            "id": actor_id,
            "userId": actor_id,
            "username": actor_username,
            "displayName": actor_name,
            "label": actor_label,
            "role": actor_role,
        },
        "source": row["source"],
        "adapterKind": row["adapter_kind"],
        "scope": row["scope"],
        "model": row["model"],
        "status": row["status"],
        "message": row["message"],
        "answerPreview": row["answer_preview"],
        "failure": row["failure"],
        "startedAt": row["started_at"],
        "endedAt": row["ended_at"],
        "durationMs": row["duration_ms"],
        "metrics": metrics if isinstance(metrics, dict) else {},
        "hasDetail": has_detail,
    }
    if include_detail and isinstance(detail, dict):
        item["answer"] = detail.get("answer") if detail.get("answer") is not None else row["answer_preview"]
        item["prompt"] = detail.get("prompt") if isinstance(detail.get("prompt"), list) else []
        item["rounds"] = detail.get("rounds") if isinstance(detail.get("rounds"), list) else []
        item["calls"] = detail.get("calls") if isinstance(detail.get("calls"), list) else []
        item["repairs"] = detail.get("repairs") if isinstance(detail.get("repairs"), list) else []
        if detail.get("graph") is not None:
            item["graph"] = detail.get("graph")
        if detail.get("extra") is not None:
            item["extra"] = detail.get("extra")
    return item


def _prune_excess_locked(conn: Any) -> None:
    cnt = int(conn.execute("SELECT COUNT(*) FROM agent_traces").fetchone()[0])
    if cnt > MAX_TRACES_RETAINED:
        excess = cnt - MAX_TRACES_RETAINED
        conn.execute(
            "DELETE FROM agent_traces WHERE id IN (SELECT id FROM agent_traces ORDER BY started_at ASC, id ASC LIMIT ?)",
            (excess,),
        )


def upsert_trace(storage: Any, project: str, payload: dict[str, Any], *, default_source: str = "push") -> dict[str, Any]:
    ensure_schema(storage)
    rec = normalize_trace(project, payload, default_source=default_source)
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """
                INSERT INTO agent_traces (
                    trace_id, project, run_id, conversation_id,
                    actor_id, actor_username, actor_name, actor_role, operator,
                    source, adapter_kind, scope, model, status,
                    message, answer_preview, failure,
                    started_at, ended_at, duration_ms,
                    rounds, calls, failed_calls, repairs,
                    metrics_json, detail_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(project, trace_id) DO UPDATE SET
                    run_id=CASE WHEN excluded.run_id != '' THEN excluded.run_id ELSE agent_traces.run_id END,
                    conversation_id=CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id ELSE agent_traces.conversation_id END,
                    actor_id=CASE WHEN excluded.actor_id != '' THEN excluded.actor_id ELSE agent_traces.actor_id END,
                    actor_username=CASE WHEN excluded.actor_username != '' THEN excluded.actor_username ELSE agent_traces.actor_username END,
                    actor_name=CASE WHEN excluded.actor_name != '' THEN excluded.actor_name ELSE agent_traces.actor_name END,
                    actor_role=CASE WHEN excluded.actor_role != '' THEN excluded.actor_role ELSE agent_traces.actor_role END,
                    operator=CASE WHEN excluded.operator != '' AND excluded.operator != 'system' THEN excluded.operator ELSE agent_traces.operator END,
                    source=excluded.source,
                    adapter_kind=excluded.adapter_kind,
                    scope=excluded.scope,
                    model=CASE WHEN excluded.model != '' THEN excluded.model ELSE agent_traces.model END,
                    status=excluded.status,
                    message=CASE WHEN excluded.message != '' THEN excluded.message ELSE agent_traces.message END,
                    answer_preview=CASE WHEN excluded.answer_preview != '' THEN excluded.answer_preview ELSE agent_traces.answer_preview END,
                    failure=excluded.failure,
                    started_at=CASE WHEN excluded.started_at > 0 THEN excluded.started_at ELSE agent_traces.started_at END,
                    ended_at=CASE WHEN excluded.ended_at > 0 THEN excluded.ended_at ELSE agent_traces.ended_at END,
                    duration_ms=CASE WHEN excluded.duration_ms > 0 THEN excluded.duration_ms ELSE agent_traces.duration_ms END,
                    rounds=excluded.rounds,
                    calls=excluded.calls,
                    failed_calls=excluded.failed_calls,
                    repairs=excluded.repairs,
                    metrics_json=excluded.metrics_json,
                    detail_json=CASE WHEN excluded.detail_json != '{}' THEN excluded.detail_json ELSE agent_traces.detail_json END,
                    updated_at=excluded.updated_at
                """,
                (
                    rec["trace_id"], rec["project"], rec["run_id"], rec["conversation_id"],
                    rec["actor_id"], rec["actor_username"], rec["actor_name"], rec["actor_role"], rec["operator"],
                    rec["source"], rec["adapter_kind"], rec["scope"], rec["model"], rec["status"],
                    rec["message"], rec["answer_preview"], rec["failure"],
                    rec["started_at"], rec["ended_at"], rec["duration_ms"],
                    rec["rounds"], rec["calls"], rec["failed_calls"], rec["repairs"],
                    rec["metrics_json"], rec["detail_json"], now, now,
                ),
            )
            _prune_excess_locked(storage.conn)
        row = storage.conn.execute(
            "SELECT * FROM agent_traces WHERE project = ? AND trace_id = ?",
            (rec["project"], rec["trace_id"]),
        ).fetchone()
    return _row_to_item(row)


def ingest_batch(storage: Any, project: str, items: list[dict[str, Any]], *, default_source: str = "push") -> dict[str, Any]:
    ensure_schema(storage)
    if not isinstance(items, list):
        raise ValueError("items must be a list")
    if len(items) > MAX_BATCH:
        raise ValueError(f"单次最多上报 {MAX_BATCH} 条链路")
    saved = [upsert_trace(storage, project, item, default_source=default_source) for item in items if isinstance(item, dict)]
    return {"ok": True, "ingested": len(saved), "items": saved}


def query_traces(
    storage: Any,
    *,
    project: str = "",
    status: str = "",
    actor: str = "",
    q: str = "",
    scope: str = "",
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    ensure_schema(storage)
    t0 = time.perf_counter()
    page = max(1, _int(page, 1))
    page_size = max(1, min(100, _int(page_size, 10)))

    clauses: list[str] = []
    args: list[Any] = []
    proj_norm = str(project or "").strip()
    if proj_norm and proj_norm.lower() != "all":
        clauses.append("project = ?")
        args.append(norm_project_key(proj_norm))
    st_norm = str(status or "").strip().lower()
    if st_norm and st_norm != "all":
        clauses.append("LOWER(status) = ?")
        args.append(st_norm)
    sc_norm = str(scope or "").strip()
    if sc_norm and sc_norm.lower() != "all":
        clauses.append("scope = ?")
        args.append(sc_norm)
    actor_norm = str(actor or "").strip().lower()
    if actor_norm and actor_norm != "all":
        clauses.append(
            "(LOWER(actor_id) = ? OR LOWER(actor_username) = ? OR LOWER(actor_name) = ? OR LOWER(operator) = ?)"
        )
        args.extend([actor_norm, actor_norm, actor_norm, actor_norm])
    q_norm = str(q or "").strip().lower()
    if q_norm:
        like = f"%{q_norm}%"
        clauses.append(
            "(LOWER(message) LIKE ? OR LOWER(model) LIKE ? OR LOWER(trace_id) LIKE ? "
            "OR LOWER(scope) LIKE ? OR LOWER(actor_name) LIKE ? OR LOWER(actor_username) LIKE ? "
            "OR LOWER(operator) LIKE ? OR LOWER(project) LIKE ?)"
        )
        args.extend([like] * 8)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with storage._db_lock:
        total = int(storage.conn.execute(f"SELECT COUNT(*) FROM agent_traces {where}", args).fetchone()[0])
        pages = max(1, (total + page_size - 1) // page_size)
        if page > pages:
            page = pages
        offset = (page - 1) * page_size
        rows = storage.conn.execute(
            f"SELECT * FROM agent_traces {where} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
            [*args, page_size, offset],
        ).fetchall()

        proj_facet_rows = storage.conn.execute(
            "SELECT project, COUNT(*) AS cnt FROM agent_traces GROUP BY project ORDER BY cnt DESC, project ASC LIMIT 40"
        ).fetchall()
        actor_facet_rows = storage.conn.execute(
            """
            SELECT actor_id, actor_username, actor_name, operator, COUNT(*) AS cnt
            FROM agent_traces
            GROUP BY actor_id, actor_username, actor_name, operator
            ORDER BY cnt DESC
            LIMIT 40
            """
        ).fetchall()
        status_facet_rows = storage.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM agent_traces GROUP BY status ORDER BY cnt DESC"
        ).fetchall()

    actors_facet: list[dict[str, Any]] = []
    seen_actor_keys: set[str] = set()
    for r in actor_facet_rows:
        aid = r["actor_id"] or ""
        auser = r["actor_username"] or ""
        aname = r["actor_name"] or ""
        op = r["operator"] or ""
        label = aname or auser or (f"#{aid}" if aid else "") or op or "system"
        key = (auser or aid or op or label).lower()
        if key in seen_actor_keys:
            continue
        seen_actor_keys.add(key)
        actors_facet.append({"key": auser or aid or op or label, "label": label, "userId": aid, "username": auser, "count": int(r["cnt"])})

    return {
        "ok": True,
        "items": [_row_to_item(r, include_detail=False) for r in rows],
        "total": total,
        "page": page,
        "pageSize": page_size,
        "pages": pages,
        "facets": {
            "projects": [{"key": r["project"], "count": int(r["cnt"])} for r in proj_facet_rows],
            "actors": actors_facet,
            "statuses": [{"key": r["status"], "count": int(r["cnt"])} for r in status_facet_rows],
        },
        "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def get_trace(storage: Any, trace_id: str, project: str = "") -> dict[str, Any] | None:
    ensure_schema(storage)
    tid = str(trace_id or "").strip()
    if not tid:
        return None
    with storage._db_lock:
        if project:
            row = storage.conn.execute(
                "SELECT * FROM agent_traces WHERE trace_id = ? AND project = ? LIMIT 1",
                (tid, norm_project_key(project)),
            ).fetchone()
        else:
            row = storage.conn.execute(
                "SELECT * FROM agent_traces WHERE trace_id = ? ORDER BY updated_at DESC LIMIT 1",
                (tid,),
            ).fetchone()
    if not row:
        return None
    return _row_to_item(row, include_detail=True)


def list_adapters(storage: Any) -> dict[str, Any]:
    ensure_schema(storage)
    with storage._db_lock:
        adapter_rows = storage.conn.execute("SELECT * FROM trace_adapters ORDER BY updated_at DESC, project ASC").fetchall()
        count_rows = storage.conn.execute(
            "SELECT project, COUNT(*) AS cnt, MAX(started_at) AS last_at FROM agent_traces GROUP BY project"
        ).fetchall()
    counts = {r["project"]: {"count": int(r["cnt"]), "lastTraceAt": r["last_at"] or 0} for r in count_rows}
    by_proj: dict[str, dict[str, Any]] = {}

    for p in storage.list_projects():
        key = str(p.get("key") or "")
        if not key:
            continue
        by_proj[key] = {
            "project": key,
            "label": str(p.get("label") or key),
            "enrolled": True,
            "mode": "push",
            "adapterKind": "generic",
            "baseUrl": "",
            "runsPath": "/api/engine-trace/runs",
            "detailPath": "/api/engine-trace/runs/{traceId}",
            "enabled": True,
            "lastSyncAt": 0,
            "lastError": "",
            "traceCount": counts.get(key, {}).get("count", 0),
            "lastTraceAt": counts.get(key, {}).get("lastTraceAt", 0),
        }

    for r in adapter_rows:
        key = str(r["project"])
        base = by_proj.get(key, {"project": key, "label": r["label"] or key, "enrolled": False, "traceCount": counts.get(key, {}).get("count", 0), "lastTraceAt": counts.get(key, {}).get("lastTraceAt", 0)})
        base.update({
            "label": r["label"] or base.get("label") or key,
            "mode": r["mode"] or "push",
            "adapterKind": r["adapter_kind"] or "generic",
            "baseUrl": r["base_url"] or "",
            "runsPath": r["runs_path"] or "/api/engine-trace/runs",
            "detailPath": r["detail_path"] or "/api/engine-trace/runs/{traceId}",
            "enabled": bool(r["enabled"]),
            "lastSyncAt": r["last_sync_at"] or 0,
            "lastError": r["last_error"] or "",
            "configured": True,
        })
        by_proj[key] = base

    for key, info in counts.items():
        if key not in by_proj:
            by_proj[key] = {
                "project": key,
                "label": key,
                "enrolled": False,
                "mode": "push",
                "adapterKind": "generic",
                "baseUrl": "",
                "runsPath": "/api/engine-trace/runs",
                "detailPath": "/api/engine-trace/runs/{traceId}",
                "enabled": True,
                "lastSyncAt": 0,
                "lastError": "",
                "traceCount": info["count"],
                "lastTraceAt": info["lastTraceAt"],
            }

    items = sorted(by_proj.values(), key=lambda x: (-int(x.get("traceCount") or 0), str(x.get("project") or "")))
    return {"ok": True, "items": items}


def upsert_adapter(storage: Any, payload: dict[str, Any]) -> dict[str, Any]:
    ensure_schema(storage)
    project = norm_project_key(str(payload.get("project") or ""), default="")
    if not project:
        raise ValueError("缺少 project 标识")
    mode = str(payload.get("mode") or "push").strip().lower()
    if mode not in ("push", "pull", "hybrid"):
        raise ValueError("mode 仅支持 push / pull / hybrid")
    base_url = validate_loopback_base_url(str(payload.get("baseUrl") or ""))
    if mode in ("pull", "hybrid") and not base_url:
        raise ValueError("pull / hybrid 模式必须填写本机回环 baseUrl")
    runs_path = "/" + str(payload.get("runsPath") or "/api/engine-trace/runs").strip().lstrip("/")
    detail_path = "/" + str(payload.get("detailPath") or "/api/engine-trace/runs/{traceId}").strip().lstrip("/")
    label = _text(payload.get("label") or project, 96)
    adapter_kind = _text(payload.get("adapterKind") or "generic", 32) or "generic"
    enabled = 1 if payload.get("enabled", True) else 0
    now = time.time()

    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """
                INSERT INTO trace_adapters (
                    project, label, mode, adapter_kind, base_url, runs_path, detail_path,
                    auth_header, enabled, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(project) DO UPDATE SET
                    label=excluded.label,
                    mode=excluded.mode,
                    adapter_kind=excluded.adapter_kind,
                    base_url=excluded.base_url,
                    runs_path=excluded.runs_path,
                    detail_path=excluded.detail_path,
                    enabled=excluded.enabled,
                    updated_at=excluded.updated_at
                """,
                (project, label, mode, adapter_kind, base_url, runs_path, detail_path, "", enabled, now),
            )
    return {"ok": True, "project": project}


def delete_adapter(storage: Any, project: str) -> dict[str, Any]:
    ensure_schema(storage)
    proj = norm_project_key(project, default="")
    if not proj:
        raise ValueError("缺少 project 标识")
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute("DELETE FROM trace_adapters WHERE project = ?", (proj,))
    return {"ok": True, "project": proj}


def sync_pull_adapter(
    storage: Any,
    project: str,
    *,
    forward_headers: dict[str, str] | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    ensure_schema(storage)
    proj = norm_project_key(project, default="")
    if not proj:
        raise ValueError("缺少 project 标识")
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM trace_adapters WHERE project = ?", (proj,)).fetchone()
    if not row:
        raise ValueError(f"未找到项目 {proj} 的适配器配置")
    base_url = validate_loopback_base_url(str(row["base_url"] or ""))
    if not base_url:
        raise ValueError(f"项目 {proj} 未配置回环 baseUrl，无法拉取")
    runs_path = str(row["runs_path"] or "/api/engine-trace/runs")
    sep = "&" if "?" in runs_path else "?"
    url = f"{base_url}{runs_path}{sep}limit={max(1, min(100, int(limit or 50)))}"

    req = urllib.request.Request(url, method="GET")
    req.add_header("Accept", "application/json")
    for k, v in (forward_headers or {}).items():
        if v:
            req.add_header(k, v)

    now = time.time()
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        body = json.loads(raw)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        with storage._db_lock:
            with storage.conn:
                storage.conn.execute(
                    "UPDATE trace_adapters SET last_error = ?, updated_at = ? WHERE project = ?",
                    (err[:300], now, proj),
                )
        return {"ok": False, "project": proj, "error": err}

    if isinstance(body, dict) and "data" in body:
        data = body["data"]
    else:
        data = body
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        items = data["items"]
    elif isinstance(data, list):
        items = data
    else:
        items = []

    res = ingest_batch(
        storage,
        proj,
        [x for x in items[:MAX_BATCH] if isinstance(x, dict)],
        default_source="adapter",
    )
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                "UPDATE trace_adapters SET last_sync_at = ?, last_error = '', updated_at = ? WHERE project = ?",
                (now, now, proj),
            )
    return {"ok": True, "project": proj, "ingested": res["ingested"]}
