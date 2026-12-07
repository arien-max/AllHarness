"""Per-attempt execution IDs, idempotency, fencing, restart recovery, and SSE replay."""
from __future__ import annotations

import json
import secrets
import time
from typing import Any, Callable

from .storage_utils import _iso, _json_dumps, _json_loads

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS execution_attempts (
    execution_id TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL,
    run_id INTEGER,
    chat_id INTEGER,
    action TEXT NOT NULL DEFAULT 'exec',
    harness TEXT NOT NULL DEFAULT '',
    agent TEXT NOT NULL DEFAULT '',
    attempt_no INTEGER NOT NULL DEFAULT 1,
    fence_token INTEGER NOT NULL DEFAULT 1,
    idempotency_key TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    native_session_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'running',
    recovery_class TEXT NOT NULL DEFAULT 'still_running',
    recovery_reason TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_exec_attempts_task_fence
    ON execution_attempts(task_id, fence_token DESC);
CREATE INDEX IF NOT EXISTS idx_exec_attempts_idem
    ON execution_attempts(task_id, action, idempotency_key);
"""


def ensure_schema(storage: Any) -> None:
    if storage is None or getattr(storage, "_exec_recovery_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_exec_recovery_schema_ready", False):
            return
        with storage.conn:
            storage.conn.executescript(_SCHEMA_SQL)
        storage._exec_recovery_schema_ready = True


def _row_to_attempt(row) -> dict[str, Any]:
    return {
        "executionId": row["execution_id"],
        "taskId": int(row["task_id"]),
        "runId": row["run_id"],
        "chatId": row["chat_id"],
        "action": row["action"],
        "harness": row["harness"],
        "agent": row["agent"],
        "attemptNo": int(row["attempt_no"] or 1),
        "fenceToken": int(row["fence_token"] or 1),
        "idempotencyKey": row["idempotency_key"],
        "pid": row["pid"],
        "nativeSessionId": row["native_session_id"],
        "state": row["state"],
        "recoveryClass": row["recovery_class"],
        "recoveryReason": row["recovery_reason"],
        "result": _json_loads(row["result_json"], {}),
        "createdAt": _iso(row["created_at"]),
        "updatedAt": _iso(row["updated_at"]),
        "finishedAt": _iso(row["finished_at"]),
    }


def begin_attempt(
    storage: Any,
    *,
    task_id: int,
    action: str = "exec",
    harness: str = "",
    agent: str = "",
    run_id: int | None = None,
    chat_id: int | None = None,
    pid: int | None = None,
    native_session_id: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    ensure_schema(storage)
    tid = int(task_id)
    act = str(action or "exec").strip()[:40] or "exec"
    idem = str(idempotency_key or "").strip()[:120]
    now = time.time()
    with storage._db_lock:
        if idem:
            existing = storage.conn.execute(
                "SELECT * FROM execution_attempts WHERE task_id = ? AND action = ? AND idempotency_key = ? "
                "ORDER BY fence_token DESC LIMIT 1",
                (tid, act, idem),
            ).fetchone()
            if existing is not None:
                return {"ok": True, "deduplicated": True, "attempt": _row_to_attempt(existing)}

        agg = storage.conn.execute(
            "SELECT COALESCE(MAX(attempt_no), 0) AS max_att, COALESCE(MAX(fence_token), 0) AS max_fence "
            "FROM execution_attempts WHERE task_id = ?",
            (tid,),
        ).fetchone()
        attempt_no = int(agg["max_att"] or 0) + 1
        fence_token = int(agg["max_fence"] or 0) + 1
        execution_id = f"exec-{secrets.token_hex(8)}"
        with storage.conn:
            storage.conn.execute(
                "UPDATE execution_attempts SET state = 'superseded', recovery_class = 'terminal', "
                "recovery_reason = ?, updated_at = ?, finished_at = COALESCE(finished_at, ?) "
                "WHERE task_id = ? AND action = ? AND state = 'running'",
                (f"superseded by {execution_id} (fence {fence_token})", now, now, tid, act),
            )
            storage.conn.execute(
                """
                INSERT INTO execution_attempts(
                    execution_id, task_id, run_id, chat_id, action, harness, agent,
                    attempt_no, fence_token, idempotency_key, pid, native_session_id,
                    state, recovery_class, recovery_reason, result_json, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', 'still_running', '', '{}', ?, ?)
                """,
                (
                    execution_id, tid, run_id, chat_id, act, str(harness or "")[:64],
                    str(agent or "")[:64], attempt_no, fence_token, idem, pid,
                    str(native_session_id or "")[:160], now, now,
                ),
            )
        row = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE execution_id = ?", (execution_id,)
        ).fetchone()
    return {"ok": True, "deduplicated": False, "attempt": _row_to_attempt(row)}


def heartbeat_attempt(
    storage: Any,
    execution_id: str,
    *,
    pid: int | None = None,
    native_session_id: str = "",
) -> dict[str, Any]:
    ensure_schema(storage)
    eid = str(execution_id or "").strip()
    if not eid:
        return {"ok": False, "error": "executionId is required"}
    now = time.time()
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE execution_id = ?", (eid,)
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"execution {eid} not found"}
        if row["state"] in ("superseded", "stale_fenced"):
            return {
                "ok": False,
                "fenced": True,
                "code": "STALE_EXECUTION",
                "error": "execution has been superseded by a newer attempt",
            }
        sets = ["updated_at = ?"]
        vals: list[Any] = [now]
        if pid is not None:
            sets.append("pid = ?")
            vals.append(int(pid))
        if native_session_id:
            sets.append("native_session_id = ?")
            vals.append(str(native_session_id)[:160])
        vals.append(eid)
        with storage.conn:
            storage.conn.execute(f"UPDATE execution_attempts SET {', '.join(sets)} WHERE execution_id = ?", vals)
        updated = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE execution_id = ?", (eid,)
        ).fetchone()
    return {"ok": True, "attempt": _row_to_attempt(updated)}


def commit_attempt(
    storage: Any,
    execution_id: str,
    *,
    status: str = "completed",
    result: dict | None = None,
    expected_fence: int | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    eid = str(execution_id or "").strip()
    if not eid:
        return {"ok": False, "error": "executionId is required"}
    now = time.time()
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE execution_id = ?", (eid,)
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"execution {eid} not found"}
        tid = int(row["task_id"])
        latest = storage.conn.execute(
            "SELECT execution_id, fence_token FROM execution_attempts WHERE task_id = ? ORDER BY fence_token DESC LIMIT 1",
            (tid,),
        ).fetchone()
        latest_fence = int(latest["fence_token"] or 0) if latest else int(row["fence_token"] or 0)
        latest_eid = str(latest["execution_id"]) if latest else eid
        attempt_fence = int(row["fence_token"] or 0)
        fenced = (
            attempt_fence < latest_fence
            or row["state"] in ("superseded", "stale_fenced")
            or (expected_fence is not None and int(expected_fence) != attempt_fence)
        )
        if fenced:
            reason = f"superseded by fence {latest_fence} ({latest_eid})"
            with storage.conn:
                storage.conn.execute(
                    "UPDATE execution_attempts SET state = 'stale_fenced', recovery_class = 'terminal', "
                    "recovery_reason = ?, updated_at = ?, finished_at = COALESCE(finished_at, ?) "
                    "WHERE execution_id = ?",
                    (reason, now, now, eid),
                )
            return {
                "ok": False,
                "fenced": True,
                "code": "STALE_EXECUTION",
                "executionId": eid,
                "attemptFence": attempt_fence,
                "latestFenceToken": latest_fence,
                "latestExecutionId": latest_eid,
                "error": f"stale execution fenced: {reason}",
            }
        final_state = str(status or "completed").strip()[:32] or "completed"
        with storage.conn:
            storage.conn.execute(
                "UPDATE execution_attempts SET state = ?, recovery_class = 'terminal', "
                "result_json = ?, updated_at = ?, finished_at = ? WHERE execution_id = ?",
                (final_state, _json_dumps(result or {}), now, now, eid),
            )
        updated = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE execution_id = ?", (eid,)
        ).fetchone()
    return {"ok": True, "fenced": False, "attempt": _row_to_attempt(updated)}


def _resume_hint(harness: str, native_sid: str) -> str:
    hid = str(harness or "").strip().lower()
    sid = str(native_sid or "").strip()
    if not sid:
        return ""
    if hid == "codex":
        return f"codex exec resume {sid}"
    if hid in ("claude-code", "codebuddy"):
        return f"{'claude' if hid == 'claude-code' else 'codebuddy'} --resume {sid}"
    if hid == "opencode":
        return f"opencode run --session {sid}"
    return f"resume {hid} session {sid}"


def build_recovery_report(storage: Any, pid_alive_fn: Callable[[Any], bool]) -> dict[str, Any]:
    """Classify active & interrupted runs/chats/attempts after restart."""
    ensure_schema(storage)
    still_running: list[dict[str, Any]] = []
    resumable: list[dict[str, Any]] = []
    needs_requeue: list[dict[str, Any]] = []

    with storage._db_lock:
        run_rows = storage.conn.execute(
            "SELECT * FROM task_runs WHERE status IN ('queued', 'running', 'interrupted') "
            "ORDER BY id DESC LIMIT 100"
        ).fetchall()
        chat_rows = storage.conn.execute(
            "SELECT * FROM chat_sessions WHERE status IN ('starting', 'ready', 'running', 'interrupted') "
            "ORDER BY id DESC LIMIT 100"
        ).fetchall()
        perm_rows = storage.conn.execute(
            "SELECT chat_id, COUNT(*) AS cnt FROM chat_permissions "
            "WHERE status = 'cancelled' AND resolver = 'gateway-restart' GROUP BY chat_id"
        ).fetchall()
        cancelled_perms = {int(r["chat_id"]): int(r["cnt"]) for r in perm_rows}
        msg_counts_rows = storage.conn.execute(
            "SELECT chat_id, COUNT(*) AS cnt FROM chat_messages GROUP BY chat_id"
        ).fetchall()
        chat_msg_counts = {int(r["chat_id"]): int(r["cnt"]) for r in msg_counts_rows}
        attempt_rows = storage.conn.execute(
            "SELECT * FROM execution_attempts ORDER BY fence_token DESC, created_at DESC LIMIT 100"
        ).fetchall()
        mesh_rows = []
        try:
            has_mesh = storage.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mesh_dispatches' LIMIT 1"
            ).fetchone()
            if has_mesh is not None:
                mesh_rows = storage.conn.execute(
                    "SELECT * FROM mesh_dispatches WHERE status = 'interrupted' ORDER BY updated_at DESC LIMIT 100"
                ).fetchall()
        except Exception:
            mesh_rows = []

    for r in run_rows:
        pid = r["pid"]
        alive = bool(pid and pid_alive_fn(pid))
        item = {
            "kind": "run",
            "runId": int(r["id"]),
            "taskId": int(r["task_id"]),
            "harness": r["harness"],
            "agent": r["agent_name"],
            "status": r["status"],
            "pid": pid,
            "startedAt": _iso(r["started_at"]),
        }
        if r["status"] in ("queued", "running") and alive:
            still_running.append({**item, "recoveryClass": "still_running"})
        else:
            needs_requeue.append({
                **item,
                "recoveryClass": "needs_requeue",
                "reason": r["error_text"] or "non-interactive run interrupted without resumable session",
            })

    for c in chat_rows:
        cid = int(c["id"])
        pid = c["process_pid"]
        alive = bool(pid and pid_alive_fn(pid))
        meta = _json_loads(c["meta_json"], {})
        native_sid = str(c["acp_session_id"] or meta.get("nativeSessionId") or "").strip()
        pending_seed = isinstance(meta.get("pendingSeed"), dict) and meta["pendingSeed"].get("status") in ("pending", "sending")
        cancelled_perm_cnt = cancelled_perms.get(cid, 0)
        msg_cnt = chat_msg_counts.get(cid, 0)
        item = {
            "kind": "chat",
            "chatId": cid,
            "taskId": int(c["task_id"]),
            "harness": c["harness"],
            "status": c["status"],
            "pid": pid,
            "nativeSessionId": native_sid,
            "cancelledPermissionCount": cancelled_perm_cnt,
            "updatedAt": _iso(c["updated_at"]),
        }
        if c["status"] in ("starting", "ready", "running") and alive:
            still_running.append({**item, "recoveryClass": "still_running"})
        elif cancelled_perm_cnt > 0:
            needs_requeue.append({
                **item,
                "recoveryClass": "needs_requeue",
                "reason": f"{cancelled_perm_cnt} pending permission(s) cancelled on gateway restart",
            })
        elif native_sid or pending_seed or msg_cnt > 0:
            resumable.append({
                **item,
                "recoveryClass": "resumable",
                "resumeHint": _resume_hint(c["harness"], native_sid) or "reopen chat via /_board/api/chat/open",
            })
        else:
            needs_requeue.append({
                **item,
                "recoveryClass": "needs_requeue",
                "reason": "no native session or transcript persisted before interruption",
            })

    for m in mesh_rows:
        did = str(m["id"])
        resumable.append({
            "kind": "mesh_dispatch",
            "dispatchId": did,
            "operationId": m["operation_id"],
            "taskId": int(m["task_id"] or 0),
            "chatId": int(m["chat_id"] or 0),
            "harness": m["harness"],
            "agent": m["agent_name"],
            "status": m["status"],
            "isolation": m["isolation"],
            "worktreePath": m["worktree_path"],
            "recoveryClass": "resumable",
            "resumeHint": f"requeue mesh dispatch {did}",
            "updatedAt": _iso(m["updated_at"]),
        })

    attempts = []
    for a in attempt_rows:
        row = _row_to_attempt(a)
        if row["state"] == "running":
            alive = bool(row["pid"] and pid_alive_fn(row["pid"]))
            if alive:
                row["recoveryClass"] = "still_running"
            elif row["nativeSessionId"]:
                row["recoveryClass"] = "resumable"
                row["recoveryReason"] = _resume_hint(row["harness"], row["nativeSessionId"])
            else:
                row["recoveryClass"] = "needs_requeue"
                row["recoveryReason"] = "attempt process no longer alive"
        attempts.append(row)

    mcp_recovery: dict[str, Any] = {}
    try:
        db_p = getattr(storage, "db_path", None)
        if db_p:
            from pathlib import Path
            from . import mcp_runtime
            mcp_recovery = mcp_runtime.get_recovery_summary(Path(db_p).parent)
    except Exception:
        mcp_recovery = {}

    return {
        "ok": True,
        "counts": {
            "stillRunning": len(still_running),
            "resumable": len(resumable),
            "needsRequeue": len(needs_requeue),
            "attempts": len(attempts),
        },
        "stillRunning": still_running,
        "resumable": resumable,
        "needsRequeue": needs_requeue,
        "attempts": attempts,
        "mcpRecovery": mcp_recovery,
    }


def auto_reconcile_on_boot(board: Any, pid_alive_fn: Callable[[Any], bool]) -> dict[str, Any]:
    """Reconcile orphaned running execution_attempts on boot and emit `recovery:boot_reconciled`."""
    storage = getattr(board, "storage", None) if board is not None else None
    if storage is None and hasattr(board, "conn"):
        storage = board
    if storage is None:
        return {"ok": False, "error": "storage unavailable"}

    ensure_schema(storage)
    now = time.time()
    reconciled_attempts: list[dict[str, Any]] = []
    resumable_attempts = 0
    needs_requeue_attempts = 0
    still_running_attempts = 0
    cancelled_permissions = 0
    cancelled_permission_chats: dict[int, int] = {}

    with storage._db_lock:
        running_rows = storage.conn.execute(
            "SELECT * FROM execution_attempts WHERE state = 'running' ORDER BY fence_token DESC LIMIT 500"
        ).fetchall()
        with storage.conn:
            for r in running_rows:
                pid = r["pid"]
                alive = bool(pid and pid_alive_fn(pid))
                if alive:
                    still_running_attempts += 1
                    continue
                native_sid = str(r["native_session_id"] or "").strip()
                harness = str(r["harness"] or "").strip()
                if native_sid:
                    rec_class = "resumable"
                    reason = _resume_hint(harness, native_sid) or f"resumable session {native_sid}"
                    resumable_attempts += 1
                else:
                    rec_class = "needs_requeue"
                    reason = "gateway restarted; attempt process no longer alive"
                    needs_requeue_attempts += 1
                storage.conn.execute(
                    "UPDATE execution_attempts SET state = 'interrupted', recovery_class = ?, "
                    "recovery_reason = ?, updated_at = ?, finished_at = COALESCE(finished_at, ?) "
                    "WHERE execution_id = ?",
                    (rec_class, reason, now, now, r["execution_id"]),
                )
                item = _row_to_attempt(r)
                item["state"] = "interrupted"
                item["recoveryClass"] = rec_class
                item["recoveryReason"] = reason
                reconciled_attempts.append(item)

        try:
            has_perm = storage.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_permissions' LIMIT 1"
            ).fetchone()
            if has_perm is not None:
                perm_rows = storage.conn.execute(
                    "SELECT chat_id, COUNT(*) AS cnt FROM chat_permissions "
                    "WHERE status = 'cancelled' AND resolver = 'gateway-restart' GROUP BY chat_id"
                ).fetchall()
                cancelled_permission_chats = {int(pr["chat_id"]): int(pr["cnt"]) for pr in perm_rows}
                cancelled_permissions = sum(cancelled_permission_chats.values())
        except Exception:
            pass

    report = build_recovery_report(storage, pid_alive_fn)
    interrupted_mesh = sum(1 for x in report["resumable"] if x.get("kind") == "mesh_dispatch")
    summary: dict[str, Any] = {
        "ok": True,
        "reconciledCount": len(reconciled_attempts),
        "resumableAttempts": resumable_attempts,
        "needsRequeueAttempts": needs_requeue_attempts,
        "stillRunningAttempts": still_running_attempts,
        "cancelledPermissions": cancelled_permissions,
        "cancelledPermissionChats": cancelled_permission_chats,
        "interruptedMeshDispatches": interrupted_mesh,
        "counts": report["counts"],
        "reconciledAttempts": reconciled_attempts,
    }
    bus = getattr(board, "stream_bus", None) if board is not None else None
    if bus is not None and callable(getattr(bus, "publish", None)):
        try:
            bus.publish(
                "recovery:boot_reconciled",
                "recovery:boot_reconciled",
                {
                    "kind": "boot_reconciled",
                    "reconciledCount": len(reconciled_attempts),
                    "resumableAttempts": resumable_attempts,
                    "needsRequeueAttempts": needs_requeue_attempts,
                    "cancelledPermissions": cancelled_permissions,
                    "interruptedMeshDispatches": interrupted_mesh,
                    "counts": report["counts"],
                },
            )
        except Exception:
            pass
    return summary


def replay_events_since(storage: Any, since_rev: int, *, limit: int = 200) -> tuple[list[dict[str, Any]], bool]:
    """Return ordered events with revision > since_rev for SSE Last-Event-ID replay."""
    if storage is None or since_rev <= 0:
        return [], False
    cap = max(1, min(500, int(limit)))
    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT id, revision, event_type, task_id, run_id, actor, payload_json, created_at "
            "FROM events WHERE revision > ? ORDER BY revision ASC, id ASC LIMIT ?",
            (int(since_rev), cap + 1),
        ).fetchall()
    truncated = len(rows) > cap
    items = []
    for r in rows[:cap]:
        items.append({
            "id": int(r["id"]),
            "revision": int(r["revision"]),
            "eventType": r["event_type"],
            "taskId": r["task_id"],
            "runId": r["run_id"],
            "actor": r["actor"],
            "payload": _json_loads(r["payload_json"], {}),
            "createdAt": _iso(r["created_at"]),
        })
    return items, truncated
