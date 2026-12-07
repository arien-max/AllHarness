"""SQLite WAL persistence for Durable Conversational Chain & Wait-State Orchestrator."""
from __future__ import annotations

import json
import time
from typing import Any

VALID_RUN_STATUSES = (
    "draft",
    "running",
    "waiting_turn",
    "waiting_command",
    "waiting_project",
    "waiting_probe",
    "waiting_agent",
    "waiting_gate",
    "waiting_timer",
    "paused",
    "completed",
    "failed",
    "cancelled",
)
ACTIVE_RUN_STATUSES = frozenset({
    "running",
    "waiting_turn",
    "waiting_command",
    "waiting_project",
    "waiting_probe",
    "waiting_agent",
    "waiting_gate",
    "waiting_timer",
    "paused",
})
TERMINAL_RUN_STATUSES = frozenset({"completed", "failed", "cancelled"})

VALID_STEP_KINDS = frozenset({
    "ai_turn",
    "shell_exec",
    "wait_project",
    "wait_http",
    "wait_port",
    "wait_file",
    "wait_timer",
    "wait_agent",
    "dispatch_agent",
    "human_gate",
})
VALID_STEP_STATUSES = frozenset({
    "pending",
    "running",
    "waiting",
    "awaiting_gate",
    "succeeded",
    "failed",
    "skipped",
    "cancelled",
})
EDITABLE_STEP_STATUSES = frozenset({"pending", "failed", "awaiting_gate"})


def redact_text(text: Any) -> str:
    """Redact credentials/tokens from command output and probe logs."""
    raw = str(text or "")
    if not raw:
        return ""
    try:
        from .session_discovery import _redact_secrets
        return _redact_secrets(raw)
    except Exception:
        return raw


def _json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw:
        return default() if callable(default) else default
    try:
        val = json.loads(str(raw))
        return val if isinstance(val, type(default() if callable(default) else default)) else (default() if callable(default) else default)
    except Exception:
        return default() if callable(default) else default


def _json_dumps(val: Any) -> str:
    try:
        return json.dumps(val, ensure_ascii=False)
    except Exception:
        return "{}"


def _iso(ts: float | None) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return ""


def ensure_schema(storage: Any) -> None:
    if getattr(storage, "_chat_chain_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_chat_chain_schema_ready", False):
            return
        with storage.conn:
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_chain_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'draft',
                    current_step_index INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL DEFAULT 'operator',
                    error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    updated_at REAL NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_chain_steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    step_index INTEGER NOT NULL,
                    step_key TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempt INTEGER NOT NULL DEFAULT 0,
                    repair_round INTEGER NOT NULL DEFAULT 0,
                    wait_state_json TEXT NOT NULL DEFAULT '{}',
                    output_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    started_at REAL,
                    finished_at REAL,
                    updated_at REAL NOT NULL
                )
                """
            )
            storage.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_chain_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    step_id INTEGER NOT NULL DEFAULT 0,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                )
                """
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_chain_runs_chat ON chat_chain_runs(chat_id, updated_at DESC, id DESC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_chain_runs_status ON chat_chain_runs(status, updated_at DESC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_chain_steps_run ON chat_chain_steps(run_id, step_index ASC, id ASC)"
            )
            storage.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_chain_events_run ON chat_chain_events(run_id, id DESC)"
            )
        storage._chat_chain_schema_ready = True


def _row_to_step(row: Any) -> dict[str, Any]:
    r = dict(row)
    return {
        "id": int(r["id"]),
        "runId": int(r["run_id"]),
        "stepIndex": int(r["step_index"]),
        "stepKey": str(r.get("step_key") or f"step_{int(r['step_index']) + 1}"),
        "kind": str(r["kind"]),
        "title": str(r.get("title") or ""),
        "config": _json_loads(r.get("config_json"), dict),
        "status": str(r.get("status") or "pending"),
        "attempt": int(r.get("attempt") or 0),
        "repairRound": int(r.get("repair_round") or 0),
        "waitState": _json_loads(r.get("wait_state_json"), dict),
        "output": _json_loads(r.get("output_json"), dict),
        "error": str(r.get("error") or ""),
        "startedAt": float(r["started_at"]) if r.get("started_at") else None,
        "startedAtIso": _iso(r.get("started_at")),
        "finishedAt": float(r["finished_at"]) if r.get("finished_at") else None,
        "finishedAtIso": _iso(r.get("finished_at")),
        "updatedAt": float(r.get("updated_at") or 0),
    }


def _row_to_event(row: Any) -> dict[str, Any]:
    r = dict(row)
    return {
        "id": int(r["id"]),
        "runId": int(r["run_id"]),
        "stepId": int(r.get("step_id") or 0),
        "eventType": str(r.get("event_type") or ""),
        "message": str(r.get("message") or ""),
        "payload": _json_loads(r.get("payload_json"), dict),
        "createdAt": float(r.get("created_at") or 0),
        "createdAtIso": _iso(r.get("created_at")),
    }


def _row_to_run(row: Any, steps: list[dict[str, Any]], events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    r = dict(row)
    done_cnt = sum(1 for s in steps if s.get("status") in ("succeeded", "skipped"))
    cur_idx = int(r.get("current_step_index") or 0)
    cur_step = steps[cur_idx] if 0 <= cur_idx < len(steps) else None
    out = {
        "id": int(r["id"]),
        "chatId": int(r["chat_id"]),
        "title": str(r.get("title") or ""),
        "status": str(r.get("status") or "draft"),
        "active": str(r.get("status") or "") in ACTIVE_RUN_STATUSES,
        "currentStepIndex": cur_idx,
        "currentStep": cur_step,
        "createdBy": str(r.get("created_by") or "operator"),
        "error": str(r.get("error") or ""),
        "createdAt": float(r.get("created_at") or 0),
        "createdAtIso": _iso(r.get("created_at")),
        "startedAt": float(r["started_at"]) if r.get("started_at") else None,
        "startedAtIso": _iso(r.get("started_at")),
        "finishedAt": float(r["finished_at"]) if r.get("finished_at") else None,
        "finishedAtIso": _iso(r.get("finished_at")),
        "updatedAt": float(r.get("updated_at") or 0),
        "updatedAtIso": _iso(r.get("updated_at")),
        "meta": _json_loads(r.get("meta_json"), dict),
        "steps": steps,
        "progress": {
            "done": done_cnt,
            "total": len(steps),
            "currentIndex": cur_idx,
        },
    }
    if events is not None:
        out["events"] = events
    return out


def _normalize_step_spec(spec: dict[str, Any], idx: int) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError(f"第 {idx + 1} 步格式无效")
    kind = str(spec.get("kind") or "").strip().lower()
    if kind not in VALID_STEP_KINDS:
        raise ValueError(f"不支持的步骤类型: {kind or '(empty)'}")
    title = str(spec.get("title") or "").strip()[:160]
    step_key = str(spec.get("stepKey") or spec.get("step_key") or f"step_{idx + 1}").strip()[:64]
    cfg = spec.get("config") if isinstance(spec.get("config"), dict) else {}
    return {
        "step_index": idx,
        "step_key": step_key or f"step_{idx + 1}",
        "kind": kind,
        "title": title,
        "config": dict(cfg),
    }


def create_run(
    storage: Any,
    chat_id: int,
    *,
    title: str,
    steps: list[dict[str, Any]],
    created_by: str = "operator",
    status: str = "draft",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    cid = int(chat_id or 0)
    if cid <= 0:
        raise ValueError("chatId 无效")
    if not isinstance(steps, list) or not steps:
        raise ValueError("任务链路至少需要 1 个步骤")
    if len(steps) > 40:
        raise ValueError("单条链路最多支持 40 个步骤")
    norm_status = str(status or "draft").strip().lower()
    if norm_status not in VALID_RUN_STATUSES:
        norm_status = "draft"
    norm_steps = [_normalize_step_spec(s, idx) for idx, s in enumerate(steps)]
    now = time.time()
    clean_title = str(title or "").strip()[:180] or f"链路任务 ({len(norm_steps)} 步)"
    actor = str(created_by or "operator").strip()[:80] or "operator"
    started_at = now if norm_status != "draft" else None
    with storage._db_lock, storage.conn:
        cur = storage.conn.execute(
            """
            INSERT INTO chat_chain_runs (
                chat_id, title, status, current_step_index, created_by, error,
                created_at, started_at, finished_at, updated_at, meta_json
            ) VALUES (?, ?, ?, 0, ?, '', ?, ?, NULL, ?, ?)
            """,
            (cid, clean_title, norm_status, actor, now, started_at, now, _json_dumps(meta or {})),
        )
        run_id = int(cur.lastrowid)
        for st in norm_steps:
            storage.conn.execute(
                """
                INSERT INTO chat_chain_steps (
                    run_id, step_index, step_key, kind, title, config_json,
                    status, attempt, repair_round, wait_state_json, output_json,
                    error, started_at, finished_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0, '{}', '{}', '', NULL, NULL, ?)
                """,
                (run_id, st["step_index"], st["step_key"], st["kind"], st["title"], _json_dumps(st["config"]), now),
            )
        storage.conn.execute(
            """
            INSERT INTO chat_chain_events (run_id, step_id, event_type, message, payload_json, created_at)
            VALUES (?, 0, 'created', ?, ?, ?)
            """,
            (run_id, f"创建链路「{clean_title}」（{len(norm_steps)} 步）", _json_dumps({"steps": len(norm_steps)}), now),
        )
    return get_run(storage, run_id) or {}


def get_run(storage: Any, run_id: int, *, include_events: bool = True, event_limit: int = 40) -> dict[str, Any] | None:
    ensure_schema(storage)
    rid = int(run_id or 0)
    if rid <= 0:
        return None
    with storage._db_lock:
        r_row = storage.conn.execute("SELECT * FROM chat_chain_runs WHERE id = ?", (rid,)).fetchone()
        if not r_row:
            return None
        s_rows = storage.conn.execute(
            "SELECT * FROM chat_chain_steps WHERE run_id = ? ORDER BY step_index ASC, id ASC LIMIT 200",
            (rid,),
        ).fetchall()
        events: list[dict[str, Any]] | None = None
        if include_events:
            e_rows = storage.conn.execute(
                "SELECT * FROM chat_chain_events WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                (rid, max(1, min(200, int(event_limit or 40)))),
            ).fetchall()
            events = [_row_to_event(x) for x in reversed(e_rows)]
    return _row_to_run(r_row, [_row_to_step(x) for x in s_rows], events=events)


def list_runs(
    storage: Any,
    *,
    chat_id: int = 0,
    active_only: bool = False,
    limit: int = 30,
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    clauses: list[str] = []
    params: list[Any] = []
    if int(chat_id or 0) > 0:
        clauses.append("chat_id = ?")
        params.append(int(chat_id))
    if active_only:
        placeholders = ",".join("?" for _ in ACTIVE_RUN_STATUSES)
        clauses.append(f"status IN ({placeholders})")
        params.extend(sorted(ACTIVE_RUN_STATUSES))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    lim = max(1, min(100, int(limit or 30)))
    with storage._db_lock:
        r_rows = storage.conn.execute(
            f"SELECT * FROM chat_chain_runs {where} ORDER BY updated_at DESC, id DESC LIMIT ?",
            (*params, lim),
        ).fetchall()
        if not r_rows:
            return []
        run_ids = [int(r["id"]) for r in r_rows]
        ph = ",".join("?" for _ in run_ids)
        s_rows = storage.conn.execute(
            f"SELECT * FROM chat_chain_steps WHERE run_id IN ({ph}) ORDER BY step_index ASC, id ASC LIMIT 2000",
            run_ids,
        ).fetchall()
    steps_by_run: dict[int, list[dict[str, Any]]] = {rid: [] for rid in run_ids}
    for sr in s_rows:
        steps_by_run.setdefault(int(sr["run_id"]), []).append(_row_to_step(sr))
    return [_row_to_run(rr, steps_by_run.get(int(rr["id"]), []), events=None) for rr in r_rows]


def get_active_run_for_chat(storage: Any, chat_id: int) -> dict[str, Any] | None:
    runs = list_runs(storage, chat_id=int(chat_id or 0), active_only=True, limit=1)
    if not runs:
        return None
    return get_run(storage, int(runs[0]["id"]), include_events=True, event_limit=30)


def update_run(storage: Any, run_id: int, **fields: Any) -> dict[str, Any] | None:
    ensure_schema(storage)
    rid = int(run_id or 0)
    if rid <= 0:
        return None
    col_map = {
        "title": ("title", str),
        "status": ("status", str),
        "current_step_index": ("current_step_index", int),
        "currentStepIndex": ("current_step_index", int),
        "error": ("error", lambda v: redact_text(v)[:2000]),
        "started_at": ("started_at", lambda v: v),
        "finished_at": ("finished_at", lambda v: v),
    }
    sets: list[str] = ["updated_at = ?"]
    params: list[Any] = [time.time()]
    for key, val in fields.items():
        if key == "meta" and isinstance(val, dict):
            sets.append("meta_json = ?")
            params.append(_json_dumps(val))
            continue
        if key in col_map:
            col, conv = col_map[key]
            if col == "status" and str(val) not in VALID_RUN_STATUSES:
                raise ValueError(f"无效链路状态: {val}")
            sets.append(f"{col} = ?")
            params.append(conv(val))
    params.append(rid)
    with storage._db_lock, storage.conn:
        storage.conn.execute(f"UPDATE chat_chain_runs SET {', '.join(sets)} WHERE id = ?", params)
    return get_run(storage, rid)


def update_step(storage: Any, step_id: int, **fields: Any) -> dict[str, Any] | None:
    ensure_schema(storage)
    sid = int(step_id or 0)
    if sid <= 0:
        return None
    sets: list[str] = ["updated_at = ?"]
    params: list[Any] = [time.time()]
    for key, val in fields.items():
        if key == "status":
            s = str(val)
            if s not in VALID_STEP_STATUSES:
                raise ValueError(f"无效步骤状态: {s}")
            sets.append("status = ?")
            params.append(s)
        elif key == "title":
            sets.append("title = ?")
            params.append(str(val or "")[:160])
        elif key == "config" and isinstance(val, dict):
            sets.append("config_json = ?")
            params.append(_json_dumps(val))
        elif key in ("wait_state", "waitState") and isinstance(val, dict):
            sets.append("wait_state_json = ?")
            params.append(_json_dumps(val))
        elif key == "output" and isinstance(val, dict):
            sets.append("output_json = ?")
            params.append(_json_dumps(val))
        elif key == "attempt":
            sets.append("attempt = ?")
            params.append(int(val or 0))
        elif key in ("repair_round", "repairRound"):
            sets.append("repair_round = ?")
            params.append(int(val or 0))
        elif key == "error":
            sets.append("error = ?")
            params.append(redact_text(val)[:2000])
        elif key == "started_at":
            sets.append("started_at = ?")
            params.append(val)
        elif key == "finished_at":
            sets.append("finished_at = ?")
            params.append(val)
        elif key == "step_index":
            sets.append("step_index = ?")
            params.append(int(val))
    params.append(sid)
    with storage._db_lock, storage.conn:
        storage.conn.execute(f"UPDATE chat_chain_steps SET {', '.join(sets)} WHERE id = ?", params)
        row = storage.conn.execute("SELECT * FROM chat_chain_steps WHERE id = ?", (sid,)).fetchone()
    return _row_to_step(row) if row else None


def append_step(storage: Any, run_id: int, step_spec: dict[str, Any]) -> dict[str, Any]:
    ensure_schema(storage)
    rid = int(run_id or 0)
    run = get_run(storage, rid, include_events=False)
    if not run:
        raise ValueError(f"链路 #{rid} 不存在")
    if run["status"] in TERMINAL_RUN_STATUSES:
        raise ValueError("已结束的链路不能追加步骤")
    steps = run["steps"]
    if len(steps) >= 40:
        raise ValueError("单条链路最多支持 40 个步骤")
    norm = _normalize_step_spec(step_spec, len(steps))
    now = time.time()
    with storage._db_lock, storage.conn:
        storage.conn.execute(
            """
            INSERT INTO chat_chain_steps (
                run_id, step_index, step_key, kind, title, config_json,
                status, attempt, repair_round, wait_state_json, output_json,
                error, started_at, finished_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0, '{}', '{}', '', NULL, NULL, ?)
            """,
            (rid, norm["step_index"], norm["step_key"], norm["kind"], norm["title"], _json_dumps(norm["config"]), now),
        )
        storage.conn.execute("UPDATE chat_chain_runs SET updated_at = ? WHERE id = ?", (now, rid))
    record_event(storage, rid, "step_added", f"追加步骤「{norm['title'] or norm['kind']}」")
    return get_run(storage, rid) or {}


def update_pending_step(storage: Any, run_id: int, step_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    ensure_schema(storage)
    rid = int(run_id or 0)
    sid = int(step_id or 0)
    run = get_run(storage, rid, include_events=False)
    if not run:
        raise ValueError(f"链路 #{rid} 不存在")
    target = next((s for s in run["steps"] if s["id"] == sid), None)
    if not target:
        raise ValueError(f"步骤 #{sid} 不存在")
    if target["status"] not in EDITABLE_STEP_STATUSES:
        raise ValueError(f"步骤当前状态为 {target['status']}，仅 pending/failed/awaiting_gate 步骤可编辑")
    upd: dict[str, Any] = {}
    if "title" in patch:
        upd["title"] = str(patch.get("title") or "")[:160]
    if "config" in patch and isinstance(patch["config"], dict):
        merged = dict(target.get("config") or {})
        merged.update(patch["config"])
        upd["config"] = merged
    if "kind" in patch:
        k = str(patch.get("kind") or "").strip().lower()
        if k not in VALID_STEP_KINDS:
            raise ValueError(f"不支持的步骤类型: {k}")
        with storage._db_lock, storage.conn:
            storage.conn.execute("UPDATE chat_chain_steps SET kind = ?, updated_at = ? WHERE id = ?", (k, time.time(), sid))
    if upd:
        update_step(storage, sid, **upd)
    update_run(storage, rid)
    record_event(storage, rid, "step_updated", f"更新步骤 #{target['stepIndex'] + 1}", step_id=sid)
    return get_run(storage, rid) or {}


def delete_pending_step(storage: Any, run_id: int, step_id: int) -> dict[str, Any]:
    ensure_schema(storage)
    rid = int(run_id or 0)
    sid = int(step_id or 0)
    run = get_run(storage, rid, include_events=False)
    if not run:
        raise ValueError(f"链路 #{rid} 不存在")
    steps = run["steps"]
    if len(steps) <= 1:
        raise ValueError("链路至少需要保留 1 个步骤")
    target = next((s for s in steps if s["id"] == sid), None)
    if not target:
        raise ValueError(f"步骤 #{sid} 不存在")
    if target["status"] != "pending":
        raise ValueError("仅未执行的 pending 步骤可删除")
    now = time.time()
    with storage._db_lock, storage.conn:
        storage.conn.execute("DELETE FROM chat_chain_steps WHERE id = ? AND run_id = ?", (sid, rid))
        rem = storage.conn.execute(
            "SELECT id FROM chat_chain_steps WHERE run_id = ? ORDER BY step_index ASC, id ASC",
            (rid,),
        ).fetchall()
        for new_idx, row in enumerate(rem):
            storage.conn.execute("UPDATE chat_chain_steps SET step_index = ?, updated_at = ? WHERE id = ?", (new_idx, now, int(row["id"])))
        cur_idx = min(int(run.get("currentStepIndex") or 0), max(0, len(rem) - 1))
        storage.conn.execute("UPDATE chat_chain_runs SET current_step_index = ?, updated_at = ? WHERE id = ?", (cur_idx, now, rid))
    record_event(storage, rid, "step_deleted", f"移除步骤「{target['title'] or target['kind']}」", step_id=sid)
    return get_run(storage, rid) or {}


def reorder_pending_steps(storage: Any, run_id: int, ordered_step_ids: list[int]) -> dict[str, Any]:
    ensure_schema(storage)
    rid = int(run_id or 0)
    run = get_run(storage, rid, include_events=False)
    if not run:
        raise ValueError(f"链路 #{rid} 不存在")
    steps = run["steps"]
    pending = [s for s in steps if s["status"] == "pending"]
    if not pending:
        return get_run(storage, rid) or {}
    pending_ids = [s["id"] for s in pending]
    req_ids = [int(x) for x in (ordered_step_ids or []) if int(x) in pending_ids]
    for pid in pending_ids:
        if pid not in req_ids:
            req_ids.append(pid)
    if len(req_ids) != len(pending_ids):
        raise ValueError("重排步骤 ID 不匹配")
    pending_slots = sorted(s["stepIndex"] for s in pending)
    now = time.time()
    with storage._db_lock, storage.conn:
        for slot_idx, sid in zip(pending_slots, req_ids):
            storage.conn.execute(
                "UPDATE chat_chain_steps SET step_index = ?, updated_at = ? WHERE id = ? AND run_id = ?",
                (slot_idx, now, sid, rid),
            )
        storage.conn.execute("UPDATE chat_chain_runs SET updated_at = ? WHERE id = ?", (now, rid))
    record_event(storage, rid, "steps_reordered", "调整待执行步骤顺序")
    return get_run(storage, rid) or {}


def record_event(
    storage: Any,
    run_id: int,
    event_type: str,
    message: str = "",
    *,
    step_id: int = 0,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    now = time.time()
    clean_msg = redact_text(message)[:600]
    with storage._db_lock, storage.conn:
        cur = storage.conn.execute(
            """
            INSERT INTO chat_chain_events (run_id, step_id, event_type, message, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(run_id), int(step_id or 0), str(event_type or "info")[:60], clean_msg, _json_dumps(payload or {}), now),
        )
        eid = int(cur.lastrowid)
    return {
        "id": eid,
        "runId": int(run_id),
        "stepId": int(step_id or 0),
        "eventType": str(event_type or "info"),
        "message": clean_msg,
        "payload": dict(payload or {}),
        "createdAt": now,
        "createdAtIso": _iso(now),
    }


def list_recoverable_runs(storage: Any) -> list[dict[str, Any]]:
    ensure_schema(storage)
    statuses = ("running", "waiting_turn", "waiting_command", "waiting_project", "waiting_probe", "waiting_agent", "waiting_gate", "waiting_timer")
    ph = ",".join("?" for _ in statuses)
    with storage._db_lock:
        rows = storage.conn.execute(
            f"SELECT id FROM chat_chain_runs WHERE status IN ({ph}) ORDER BY id ASC LIMIT 200",
            statuses,
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        run = get_run(storage, int(r["id"]), include_events=False)
        if run:
            out.append(run)
    return out
