"""Lightweight persistent heterogeneous Agent Mesh (dispatch / send / reply / wait)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS mesh_dispatches (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL DEFAULT '',
    parent_id TEXT NOT NULL DEFAULT '',
    task_id INTEGER NOT NULL DEFAULT 0,
    chat_id INTEGER NOT NULL DEFAULT 0,
    agent_name TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    worktree_path TEXT NOT NULL DEFAULT '',
    isolation TEXT NOT NULL DEFAULT 'shared',
    status TEXT NOT NULL DEFAULT 'queued',
    spec TEXT NOT NULL DEFAULT '',
    result_summary TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    quant_audit_json TEXT NOT NULL DEFAULT '{}',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mesh_disp_op ON mesh_dispatches(operation_id);
CREATE INDEX IF NOT EXISTS idx_mesh_disp_status ON mesh_dispatches(status, updated_at);

CREATE TABLE IF NOT EXISTS mesh_mailbox (
    id TEXT PRIMARY KEY,
    to_addr TEXT NOT NULL,
    from_addr TEXT NOT NULL DEFAULT '',
    msg_type TEXT NOT NULL DEFAULT 'status',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    reply_to_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unread',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    read_at REAL
);
CREATE INDEX IF NOT EXISTS idx_mesh_mail_to ON mesh_mailbox(to_addr, status, created_at);
"""

_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted", "circuit_broken"})
NESTED_WORKER_MAX_DEPTH = 4
CIRCUIT_BREAK_THRESHOLD = 3

LEGAL_DISPATCH_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"queued", "running", "completed", "failed", "cancelled", "interrupted", "circuit_broken"}),
    "running": frozenset({"running", "completed", "failed", "cancelled", "interrupted", "circuit_broken"}),
    "interrupted": frozenset({"interrupted", "queued", "running", "failed", "cancelled", "circuit_broken"}),
    "completed": frozenset({"completed"}),
    "failed": frozenset({"failed", "queued", "circuit_broken"}),
    "cancelled": frozenset({"cancelled"}),
    "circuit_broken": frozenset({"circuit_broken", "queued"}),
}


def _jload(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _jdump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


_SHARED_LIVE_LOCK = threading.Lock()
_SHARED_LIVE_CHAT_IDS: dict[tuple[str, str], int] = {}
_SHARED_OPENING_CHATS: set[tuple[str, str]] = set()
_SHARED_UNCONFIRMED_STOPS: set[tuple[str, str]] = set()


def _mesh_wt_name(task_id: int | str, agent_name: str) -> str:
    """按 taskId + agent 名生成无碰撞 worktree 目录名，防止同名 agent 跨任务串目录。"""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(agent_name or "").strip()).strip("-.")[:48] or "worker"
    return f"t{task_id}-{slug}"[:64]


class AgentMesh:
    """Zero-polling SQLite-backed heterogeneous Agent Mesh."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.storage = board.storage
        self._cond = threading.Condition()
        self._op_lock = threading.Lock()
        self._opening_lock = threading.Lock()
        self._schema_ready = False
        self._ensure_schema()
        self._recover_orphaned_dispatches()

    def _storage_key(self) -> str:
        p = str(getattr(self.storage, "db_path", "") or "").strip()
        if p and p != ":memory:":
            return p
        return f"conn:{id(getattr(self.storage, 'conn', self.storage))}"

    def _set_live_chat_id(self, did: str, cid: int) -> None:
        if cid > 0:
            with _SHARED_LIVE_LOCK:
                _SHARED_LIVE_CHAT_IDS[(self._storage_key(), str(did))] = int(cid)

    def _get_live_chat_id(self, did: str) -> int:
        with _SHARED_LIVE_LOCK:
            return int(_SHARED_LIVE_CHAT_IDS.get((self._storage_key(), str(did)), 0))

    def _pop_live_chat_id(self, did: str) -> None:
        with _SHARED_LIVE_LOCK:
            _SHARED_LIVE_CHAT_IDS.pop((self._storage_key(), str(did)), None)

    def _add_opening_chat(self, did: str) -> None:
        with _SHARED_LIVE_LOCK:
            _SHARED_OPENING_CHATS.add((self._storage_key(), str(did)))

    def _discard_opening_chat(self, did: str) -> None:
        with _SHARED_LIVE_LOCK:
            _SHARED_OPENING_CHATS.discard((self._storage_key(), str(did)))

    def _is_opening_chat(self, did: str) -> bool:
        with _SHARED_LIVE_LOCK:
            return (self._storage_key(), str(did)) in _SHARED_OPENING_CHATS

    def _mark_unconfirmed_stop(self, did: str) -> None:
        with _SHARED_LIVE_LOCK:
            _SHARED_UNCONFIRMED_STOPS.add((self._storage_key(), str(did)))

    def _clear_unconfirmed_stop(self, did: str) -> None:
        with _SHARED_LIVE_LOCK:
            _SHARED_UNCONFIRMED_STOPS.discard((self._storage_key(), str(did)))

    def _is_unconfirmed_stop(self, did: str) -> bool:
        with _SHARED_LIVE_LOCK:
            return (self._storage_key(), str(did)) in _SHARED_UNCONFIRMED_STOPS

    def _recover_orphaned_dispatches(self) -> None:
        now = time.time()
        try:
            with self.storage._db_lock:
                with self.storage.conn:
                    self.storage.conn.execute(
                        """UPDATE mesh_dispatches
                           SET status = 'interrupted',
                               error_text = 'gateway restarted; eligible for resume or requeue',
                               updated_at = ?
                           WHERE status IN ('queued', 'running') AND TRIM(COALESCE(spec, '')) != ''""",
                        (now,),
                    )
                    self.storage.conn.execute(
                        """UPDATE mesh_dispatches
                           SET status = 'failed',
                               error_text = 'gateway restarted before worker settled',
                               updated_at = ?
                           WHERE status IN ('queued', 'running') AND TRIM(COALESCE(spec, '')) = ''""",
                        (now,),
                    )
        except Exception:
            pass

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self.storage._db_lock:
            with self.storage.conn:
                self.storage.conn.executescript(SCHEMA)
                cols_d = {r["name"] for r in self.storage.conn.execute("PRAGMA table_info(mesh_dispatches)").fetchall()}
                for col_name, ddl in (
                    ("depth", "ALTER TABLE mesh_dispatches ADD COLUMN depth INTEGER NOT NULL DEFAULT 0"),
                    ("consumer_generation", "ALTER TABLE mesh_dispatches ADD COLUMN consumer_generation INTEGER NOT NULL DEFAULT 1"),
                    ("failure_count", "ALTER TABLE mesh_dispatches ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0"),
                    ("circuit_broken_at", "ALTER TABLE mesh_dispatches ADD COLUMN circuit_broken_at REAL"),
                    ("retry_of_dispatch_id", "ALTER TABLE mesh_dispatches ADD COLUMN retry_of_dispatch_id TEXT NOT NULL DEFAULT ''"),
                ):
                    if col_name not in cols_d:
                        self.storage.conn.execute(ddl)
                cols_m = {r["name"] for r in self.storage.conn.execute("PRAGMA table_info(mesh_mailbox)").fetchall()}
                if "delivery_generation" not in cols_m:
                    self.storage.conn.execute("ALTER TABLE mesh_mailbox ADD COLUMN delivery_generation INTEGER NOT NULL DEFAULT 1")
        self._schema_ready = True

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        bus = getattr(self.board, "stream_bus", None)
        if bus is not None:
            bus.publish("mesh_event", f"mesh:{kind}", {"kind": kind, **payload})
        with self._cond:
            self._cond.notify_all()

    @staticmethod
    def _row_to_dispatch(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        keys = row.keys()
        return {
            "id": row["id"],
            "operationId": row["operation_id"],
            "parentId": row["parent_id"],
            "taskId": int(row["task_id"] or 0),
            "chatId": int(row["chat_id"] or 0),
            "agentName": row["agent_name"],
            "harness": row["harness"],
            "model": row["model"],
            "cwd": row["cwd"],
            "worktreePath": row["worktree_path"],
            "isolation": row["isolation"],
            "status": row["status"],
            "depth": int(row["depth"] or 0) if "depth" in keys else 0,
            "consumerGeneration": int(row["consumer_generation"] or 1) if "consumer_generation" in keys else 1,
            "failureCount": int(row["failure_count"] or 0) if "failure_count" in keys else 0,
            "circuitBrokenAt": float(row["circuit_broken_at"]) if ("circuit_broken_at" in keys and row["circuit_broken_at"]) else None,
            "spec": row["spec"],
            "resultSummary": row["result_summary"],
            "error": row["error_text"],
            "quantAudit": _jload(row["quant_audit_json"], {}),
            "meta": _jload(row["meta_json"], {}),
            "createdAt": float(row["created_at"] or 0),
            "updatedAt": float(row["updated_at"] or 0),
        }

    @staticmethod
    def _row_to_mail(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "to": row["to_addr"],
            "from": row["from_addr"],
            "type": row["msg_type"],
            "subject": row["subject"],
            "body": row["body"],
            "replyToId": row["reply_to_id"],
            "status": row["status"],
            "meta": _jload(row["meta_json"], {}),
            "createdAt": float(row["created_at"] or 0),
            "readAt": float(row["read_at"]) if row["read_at"] else None,
        }

    def get_dispatch(self, dispatch_id: str) -> dict[str, Any] | None:
        self._ensure_schema()
        did = str(dispatch_id or "").removeprefix("dispatch:").strip()
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                "SELECT * FROM mesh_dispatches WHERE id = ? LIMIT 1", (did,)
            ).fetchone()
        return self._row_to_dispatch(row)

    def find_dispatches_by_operation_prefix(self, prefix: str) -> list[dict[str, Any]]:
        self._ensure_schema()
        pref = str(prefix or "").strip()
        if not pref:
            return []
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM mesh_dispatches WHERE operation_id LIKE ? ORDER BY created_at DESC",
                (pref + "%",),
            ).fetchall()
        return [r for r in (self._row_to_dispatch(x) for x in rows) if r]

    def _stop_and_record_chat(self, did: str, cid: int, *, actor: str = "mesh") -> tuple[bool, str]:
        if cid <= 0:
            return True, ""
        d_cur = self.get_dispatch(did) or {}
        m_cur = dict(d_cur.get("meta") or {})
        try:
            self.board.chat.cancel(cid, actor=actor or "mesh")
            self.board.chat.close(cid, actor=actor or "mesh")
            m_cur["chatCancelled"] = True
            m_cur["chatCancelledForId"] = int(cid)
            m_cur.pop("chatCancelError", None)
            self._pop_live_chat_id(did)
            self._clear_unconfirmed_stop(did)
            try:
                self._update_dispatch(did, chat_id=cid, meta_json=_jdump(m_cur))
            except Exception:
                pass
            return True, ""
        except Exception as exc:
            err = str(exc)[:200]
            m_cur["chatCancelled"] = False
            m_cur["chatCancelledForId"] = int(cid)
            m_cur["chatCancelError"] = err
            self._set_live_chat_id(did, cid)
            self._mark_unconfirmed_stop(did)
            try:
                self._update_dispatch(did, chat_id=cid, meta_json=_jdump(m_cur))
            except Exception:
                pass
            return False, err

    def confirm_stopped(self, dispatch_id: str, *, actor: str = "operator", reason: str = "") -> dict[str, Any]:
        """Ensure a dispatch (active or already terminal) has its bound chat stopped."""
        self._ensure_schema()
        did = str(dispatch_id or "").removeprefix("dispatch:").strip()
        if not did:
            return {"ok": True, "stopped": True}
        cur = self.get_dispatch(did)
        if cur is None:
            self._pop_live_chat_id(did)
            self._clear_unconfirmed_stop(did)
            return {"ok": True, "stopped": True}
        if cur["status"] not in ("completed", "failed", "circuit_broken"):
            res = self.cancel_dispatch(did, actor=actor, reason=reason)
            return {
                "ok": True,
                "stopped": bool(res.get("chatCancelled", False)),
                "error": str(res.get("chatCancelError") or ""),
                "dispatch": res.get("dispatch"),
            }
        meta = dict(cur.get("meta") or {})
        cid = int(cur.get("chatId") or 0) or self._get_live_chat_id(did)
        unconfirmed = (meta.get("chatCancelled") is False) or self._is_unconfirmed_stop(did)
        if unconfirmed:
            if cid > 0:
                ok_stop, err = self._stop_and_record_chat(did, cid, actor=actor or "mesh")
                return {
                    "ok": True,
                    "stopped": ok_stop,
                    "error": err,
                    "dispatch": self.get_dispatch(did) or cur,
                }
            return {"ok": True, "stopped": False, "error": "unconfirmed stop without chatId", "dispatch": cur}
        self._pop_live_chat_id(did)
        return {"ok": True, "stopped": True, "dispatch": cur}

    def _find_by_operation_id(self, operation_id: str) -> list[dict[str, Any]]:
        op = str(operation_id or "").strip()
        if not op:
            return []
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM mesh_dispatches WHERE operation_id = ? ORDER BY created_at ASC LIMIT 20",
                (op,),
            ).fetchall()
        return [r for r in (self._row_to_dispatch(x) for x in rows) if r]

    def _update_dispatch(self, dispatch_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "status", "chat_id", "worktree_path", "result_summary",
            "error_text", "quant_audit_json", "meta_json",
            "depth", "consumer_generation", "failure_count", "circuit_broken_at", "retry_of_dispatch_id",
        }
        sets: list[str] = ["updated_at = ?"]
        args: list[Any] = [time.time()]
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                args.append(v)
        did = str(dispatch_id)
        with self.storage._db_lock:
            self.storage.conn.execute("BEGIN IMMEDIATE")
            try:
                if "status" in fields:
                    cur_row = self.storage.conn.execute(
                        "SELECT status FROM mesh_dispatches WHERE id = ? LIMIT 1", (did,)
                    ).fetchone()
                    if cur_row is not None:
                        cur_st = str(cur_row["status"] or "")
                        next_st = str(fields["status"] or "")
                        legal = LEGAL_DISPATCH_TRANSITIONS.get(cur_st)
                        if legal is not None and next_st not in legal:
                            self.storage.conn.rollback()
                            raise ValueError(f"illegal_transition: {cur_st} -> {next_st}")
                self.storage.conn.execute(
                    f"UPDATE mesh_dispatches SET {', '.join(sets)} WHERE id = ?", [*args, did]
                )
                self.storage.conn.commit()
            except BaseException:
                try:
                    self.storage.conn.rollback()
                except Exception:
                    pass
                raise
        return self.get_dispatch(did)

    def has_active_workers(self, task_id: int) -> list[dict[str, Any]]:
        """Return any active (queued/running) mesh dispatches bound to task_id."""
        self._ensure_schema()
        tid = int(task_id or 0)
        if tid <= 0:
            return []
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM mesh_dispatches WHERE task_id = ? AND status IN ('queued', 'running')",
                (tid,),
            ).fetchall()
        return [r for r in (self._row_to_dispatch(x) for x in rows) if r]

    def bump_consumer_generation(self, dispatch_id: str) -> dict[str, Any] | None:
        """Increment consumer_generation on re-attach and fence older unread deliveries."""
        self._ensure_schema()
        did = str(dispatch_id or "").removeprefix("dispatch:").strip()
        with self.storage._db_lock:
            with self.storage.conn:
                self.storage.conn.execute(
                    "UPDATE mesh_dispatches SET consumer_generation = COALESCE(consumer_generation, 1) + 1, updated_at = ? WHERE id = ?",
                    (time.time(), did),
                )
                row = self.storage.conn.execute("SELECT consumer_generation FROM mesh_dispatches WHERE id = ?", (did,)).fetchone()
                new_gen = int(row["consumer_generation"] or 1) if row else 1
                self.storage.conn.execute(
                    "UPDATE mesh_mailbox SET status = 'fenced' WHERE to_addr = ? AND status = 'unread' AND COALESCE(delivery_generation, 1) < ?",
                    (f"dispatch:{did}", new_gen),
                )
        return self.get_dispatch(did)

    def escalate_failure(self, dispatch_id: str, reason: str = "") -> dict[str, Any] | None:
        """Atomically increment failure_count and trip to circuit_broken after CIRCUIT_BREAK_THRESHOLD failures."""
        self._ensure_schema()
        did = str(dispatch_id or "").removeprefix("dispatch:").strip()
        now = time.time()
        with self.storage._db_lock:
            self.storage.conn.execute("BEGIN IMMEDIATE")
            try:
                row = self.storage.conn.execute(
                    "SELECT status, failure_count, error_text FROM mesh_dispatches WHERE id = ? LIMIT 1",
                    (did,),
                ).fetchone()
                if row is None:
                    self.storage.conn.rollback()
                    raise ValueError(f"dispatch {did} 不存在")
                cur_st = str(row["status"] or "")
                new_count = int(row["failure_count"] or 0) + 1
                next_st = "circuit_broken" if new_count >= CIRCUIT_BREAK_THRESHOLD else "failed"
                legal = LEGAL_DISPATCH_TRANSITIONS.get(cur_st)
                if legal is not None and next_st not in legal:
                    self.storage.conn.rollback()
                    raise ValueError(f"illegal_transition: {cur_st} -> {next_st}")
                err_txt = str(reason or (f"circuit_broken after {new_count} failures" if next_st == "circuit_broken" else row["error_text"]) or "")[:500]
                cb_at = now if next_st == "circuit_broken" else None
                self.storage.conn.execute(
                    """UPDATE mesh_dispatches
                       SET status = ?, failure_count = ?, circuit_broken_at = COALESCE(?, circuit_broken_at),
                           error_text = ?, updated_at = ?
                       WHERE id = ?""",
                    (next_st, new_count, cb_at, err_txt, now, did),
                )
                self.storage.conn.commit()
            except BaseException:
                try:
                    self.storage.conn.rollback()
                except Exception:
                    pass
                raise
        return self.get_dispatch(did)

    def ask(
        self,
        to_addr: str,
        body: str,
        *,
        from_addr: str = "coordinator",
        subject: str = "",
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        """Send a question to a specific recipient and wait zero-polling for a reply."""
        addr = str(to_addr or "").strip()
        if not addr or addr in ("*", "all", "broadcast"):
            raise ValueError("ask 禁止广播地址，必须指定明确收件人")
        sent = self.send(
            {"to": addr, "from": from_addr, "type": "question", "subject": subject or "Question", "body": body, "deliver": True},
            actor=from_addr,
        )
        q_msg = sent["message"]
        q_id = q_msg["id"]
        deadline = time.monotonic() + max(0.05, min(float(timeout_sec or 30.0), 300.0))
        with self._cond:
            while True:
                with self.storage._db_lock:
                    rep = self.storage.conn.execute(
                        "SELECT * FROM mesh_mailbox WHERE reply_to_id = ? ORDER BY created_at ASC LIMIT 1",
                        (q_id,),
                    ).fetchone()
                if rep is not None:
                    return {"ok": True, "questionId": q_id, "answered": True, "reply": self._row_to_mail(rep)}
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return {"ok": True, "questionId": q_id, "answered": False, "timeout": True}
                self._cond.wait(timeout=rem)

    def _prepare_dispatch_record(self, spec_item: dict[str, Any], *, actor: str, op_id: str, parent_id: str) -> tuple[str, dict[str, Any], tuple[Any, ...]]:
        did = "disp_" + uuid.uuid4().hex[:10]
        harness = str(spec_item.get("harness") or spec_item.get("agent") or "codex").strip()
        model = str(spec_item.get("model") or "").strip()
        effort = str(spec_item.get("effort") or "").strip()
        perm = str(spec_item.get("permissionMode") or "read-only").strip()
        isolation = str(spec_item.get("isolation") or "shared").strip().lower()
        task_id = int(spec_item.get("taskId") or 0)
        cwd = str(spec_item.get("cwd") or self.board.repo_root).strip()
        worktree_path = ""
        raw_spec = str(spec_item.get("spec") or spec_item.get("prompt") or "").strip()
        if not raw_spec:
            raise ValueError("worker spec 不能为空")
        now = time.time()
        timeout_val = float(spec_item.get("timeoutSec") or 600)
        auto_fallback = bool(spec_item.get("autoFallback", False))
        quant_contract = bool(spec_item.get("quantContract"))
        agent_name = str(spec_item.get("name") or f"{harness}-{did[-4:]}").strip()

        wt_created = False
        if isolation == "worktree":
            if task_id <= 0:
                raise ValueError("isolation=worktree 必须指定有效的 taskId")
            try:
                from . import worktree_mgr
                wt_res = worktree_mgr.ensure_worktree(self.board.repo_root, task_id, name=_mesh_wt_name(task_id, agent_name))
                if not wt_res.get("ok") or not wt_res.get("path"):
                    raise ValueError(str(wt_res.get("error") or "worktree 创建返回无效结果"))
                worktree_path = str(wt_res["path"])
                wt_created = not bool(wt_res.get("reused"))
                cwd = worktree_path
            except Exception as exc:
                raise ValueError(f"隔离 worktree 创建失败，已拒绝降级到共享目录: {exc}") from exc

        prompt = raw_spec
        if quant_contract:
            prompt += (
                "\n\n[Quant Contract] 强制遵守：唯一目标函数为 E[net_pct|fillable] * fill_rate；"
                "禁止仅凭胜率判优；含双边>=30bps成本与T+1涨跌停约束；"
                "报告三层样本(events/signalDays>=30/uniqueStocks)及 DSR/RealityCheck/PurgedCV。"
            )
        row_tuple = (
            did, op_id, parent_id, task_id, agent_name, harness, model,
            cwd, worktree_path, isolation, raw_spec[:8000],
            _jdump({
                "actor": actor,
                "quantContract": quant_contract,
                "effort": effort,
                "permissionMode": perm,
                "timeoutSec": timeout_val,
                "autoFallback": auto_fallback,
            }),
            now, now,
        )
        ctx = {
            "did": did, "harness": harness, "model": model, "effort": effort,
            "perm": perm, "task_id": task_id, "cwd": cwd, "prompt": prompt,
            "quant_contract": quant_contract, "agent_name": agent_name,
            "actor": actor, "timeout_sec": timeout_val,
            "auto_fallback": auto_fallback, "wt_created": wt_created,
        }
        return did, ctx, row_tuple

    def _available_harness_ids(self) -> list[str]:
        try:
            hub = getattr(self.board, "hub", None)
            if hub is not None and hasattr(hub, "snapshot"):
                snap = hub.snapshot() or {}
                items = snap.get("harnesses") or snap.get("clients") or []
                avail = [
                    str(h.get("id") or h.get("harness") or "").strip().lower()
                    for h in items
                    if isinstance(h, dict) and (h.get("installed") or h.get("available") or h.get("ready"))
                ]
                avail = [x for x in avail if x]
                if avail:
                    return avail
        except Exception:
            pass
        try:
            from . import harness_matrix
            if hasattr(harness_matrix, "FIRST_CLASS_HARNESSES"):
                return list(harness_matrix.FIRST_CLASS_HARNESSES)
        except Exception:
            pass
        return ["claude-code", "codex", "opencode"]

    def _is_cancelled(self, dispatch_id: str) -> bool:
        d = self.get_dispatch(dispatch_id)
        return bool(d and d.get("status") == "cancelled")

    def _start_worker_thread(self, ctx: dict[str, Any]) -> None:
        did = ctx["did"]
        harness = ctx["harness"]
        model = ctx["model"]
        effort = ctx["effort"]
        perm = ctx["perm"]
        task_id = ctx["task_id"]
        cwd = ctx["cwd"]
        prompt = ctx["prompt"]
        quant_contract = ctx["quant_contract"]
        agent_name = ctx["agent_name"]
        actor = ctx["actor"]
        timeout_sec = ctx["timeout_sec"]
        auto_fallback = bool(ctx.get("auto_fallback", False))

        def _run_once(active_harness: str) -> tuple[str, int, str, dict[str, Any], str]:
            """Execute a single chat attempt; returns (status, chat_id, full_out, quant_audit, error)."""
            cid = 0
            with _SHARED_LIVE_LOCK:
                if self._is_cancelled(did):
                    return "cancelled", 0, "", {}, "cancelled"
                _SHARED_OPENING_CHATS.add((self._storage_key(), str(did)))
            try:
                chat_detail = self.board.chat.open_chat(
                    task_id=task_id,
                    harness=active_harness,
                    cwd=cwd,
                    model=model if active_harness == harness else "",
                    permission_mode=perm,
                    effort=effort,
                    actor=actor or "mesh",
                    new_session=True,
                    title=f"Mesh · {agent_name}",
                )
                cid = int(chat_detail["id"])
                self._set_live_chat_id(did, cid)
                self._clear_unconfirmed_stop(did)
                d_open = self.get_dispatch(did) or {}
                m_open = dict(d_open.get("meta") or {})
                m_open.pop("chatCancelled", None)
                m_open.pop("chatCancelledForId", None)
                m_open.pop("chatCancelError", None)
                try:
                    self._update_dispatch(did, chat_id=cid, meta_json=_jdump(m_open))
                except Exception:
                    pass
                if self._is_cancelled(did):
                    self._stop_and_record_chat(did, cid, actor="mesh")
                    return "cancelled", cid, "", {}, "cancelled"
                try:
                    self._update_dispatch(did, chat_id=cid, status="running", meta_json=_jdump(m_open))
                except ValueError:
                    if self._is_cancelled(did):
                        self._stop_and_record_chat(did, cid, actor="mesh")
                        return "cancelled", cid, "", {}, "cancelled"
                    raise
            finally:
                self._discard_opening_chat(did)
            self._publish("dispatch_update", {"dispatchId": did, "chatId": cid, "status": "running", "harness": active_harness})

            bus = getattr(self.board, "stream_bus", None)
            seq = bus.seq if bus is not None else 0
            ch = f"chat:{cid}"
            deadline_boot = time.monotonic() + 60.0
            booted_det = None
            while time.monotonic() < deadline_boot:
                if self._is_cancelled(did):
                    try:
                        self.board.chat.close(cid, actor="mesh")
                    except Exception:
                        pass
                    return "cancelled", cid, "", {}, "cancelled"
                det = self.board.chat.detail(cid)
                if det.get("canSend"):
                    booted_det = det
                    break
                if det.get("status") in ("error", "closed"):
                    break
                if bus is not None:
                    seq, _ = bus.wait(seq, channels={ch}, timeout=0.2)
                else:
                    time.sleep(0.05)

            if not booted_det or not booted_det.get("canSend"):
                try:
                    self.board.chat.close(cid, actor="mesh")
                except Exception:
                    pass
                return "failed", cid, "", {}, "worker chat failed to become ready"

            self.board.chat.send_message(
                cid,
                prompt,
                actor=actor or "mesh",
                model=model if active_harness == harness else "",
                permission_mode=perm,
                effort=effort,
            )

            seq = bus.seq if bus is not None else 0
            deadline = time.monotonic() + timeout_sec
            final_det = None
            while time.monotonic() < deadline:
                if self._is_cancelled(did):
                    try:
                        self.board.chat.cancel(cid, actor="mesh")
                        self.board.chat.close(cid, actor="mesh")
                    except Exception:
                        pass
                    return "cancelled", cid, "", {}, "cancelled"
                det = self.board.chat.detail(cid)
                if not det.get("running") and not det.get("booting") and det.get("status") in ("ready", "error", "interrupted", "closed"):
                    final_det = det
                    break
                if bus is not None:
                    seq, _ = bus.wait(seq, channels={ch}, timeout=1.0)
                else:
                    time.sleep(0.25)

            if final_det is None:
                self._stop_and_record_chat(did, cid, actor="mesh")
                return "failed", cid, "", {}, "worker timed out"
            self._pop_live_chat_id(did)

            msgs = [
                str(m.get("content") or "")
                for m in (final_det.get("messages") or [])
                if m.get("role") == "assistant" and str(m.get("kind") or "text") == "text"
            ]
            full_out = "\n".join(msgs).strip()
            quant_audit: dict[str, Any] = {}
            if quant_contract and full_out:
                try:
                    from . import research_guardrails
                    quant_audit = research_guardrails.audit_quant_submission(full_out)
                except Exception:
                    quant_audit = {}
            final_status = str(final_det.get("status") or "")
            st = "completed" if (final_status == "ready" and bool(full_out)) else "failed"
            err = (
                "worker returned empty output"
                if (final_status == "ready" and not full_out)
                else str(final_det.get("lastError") or f"worker ended with status={final_status}")
            ) if st == "failed" else ""
            return st, cid, full_out, quant_audit, err

        def _watch_worker() -> None:
            from . import circuit_breaker
            active_harness = harness
            cid = 0
            try:
                if self._is_cancelled(did):
                    return
                breaker = circuit_breaker.GLOBAL_BREAKER
                allowed, retry_after = breaker.allow_request(f"harness:{active_harness}")
                if not allowed and auto_fallback:
                    fb = circuit_breaker.select_fallback_harness(active_harness, self._available_harness_ids(), breaker=breaker)
                    if fb:
                        d_cur = self.get_dispatch(did)
                        meta_cur = dict((d_cur or {}).get("meta") or {})
                        meta_cur["fallbackFrom"] = active_harness
                        meta_cur["fallbackTo"] = fb
                        meta_cur["fallbackReason"] = f"circuit_open({retry_after}s)"
                        self._update_dispatch(did, meta_json=_jdump(meta_cur))
                        active_harness = fb

                st, cid, full_out, quant_audit, err = _run_once(active_harness)
                if st == "cancelled":
                    self._publish("dispatch_done", {"dispatchId": did, "status": "cancelled", "chatId": cid})
                    return

                if st == "failed":
                    if circuit_breaker.is_transient_failure(err):
                        breaker.record_failure(f"harness:{active_harness}", err)
                    d_chk = self.get_dispatch(did)
                    meta_chk = dict((d_chk or {}).get("meta") or {})
                    prev_stop_unconfirmed = (
                        (meta_chk.get("chatCancelled") is False)
                        or self._is_unconfirmed_stop(did)
                        or (self._get_live_chat_id(did) > 0)
                    )
                    if auto_fallback and not prev_stop_unconfirmed:
                        fb = circuit_breaker.select_fallback_harness(active_harness, self._available_harness_ids(), breaker=breaker)
                        if fb and fb != active_harness and not self._is_cancelled(did):
                            d_cur = self.get_dispatch(did)
                            meta_cur = dict((d_cur or {}).get("meta") or {})
                            meta_cur["fallbackFrom"] = active_harness
                            meta_cur["fallbackTo"] = fb
                            meta_cur["fallbackReason"] = err[:160]
                            self._update_dispatch(did, meta_json=_jdump(meta_cur))
                            active_harness = fb
                            st, cid, full_out, quant_audit, err = _run_once(active_harness)
                            if st == "cancelled":
                                self._publish("dispatch_done", {"dispatchId": did, "status": "cancelled", "chatId": cid})
                                return

                cur_before = self.get_dispatch(did)
                if cur_before and cur_before.get("status") in _TERMINAL_STATUSES:
                    return

                if st == "completed":
                    self._pop_live_chat_id(did)
                    breaker.record_success(f"harness:{active_harness}")
                    summary = full_out[:900] if len(full_out) <= 900 else (full_out[:899] + "…")
                    self._update_dispatch(
                        did,
                        status="completed",
                        result_summary=summary,
                        error_text="",
                        quant_audit_json=_jdump(quant_audit),
                    )
                    self._publish("dispatch_done", {"dispatchId": did, "status": "completed", "chatId": cid, "quantPassed": quant_audit.get("passed")})
                    return

                if circuit_breaker.is_transient_failure(err):
                    breaker.record_failure(f"harness:{active_harness}", err)
                upd = self.escalate_failure(did, reason=err or "worker failed")
                final_st = (upd or {}).get("status") or "failed"
                self._publish("dispatch_done", {"dispatchId": did, "status": final_st, "chatId": cid, "error": err[:240]})
            except Exception as exc:
                eff_cid = cid
                if eff_cid <= 0:
                    try:
                        eff_cid = int((self.get_dispatch(did) or {}).get("chatId") or 0)
                    except Exception:
                        eff_cid = 0
                if eff_cid <= 0:
                    eff_cid = self._get_live_chat_id(did)
                if eff_cid > 0:
                    self._stop_and_record_chat(did, eff_cid, actor="mesh")
                cur_exc = self.get_dispatch(did)
                if cur_exc and cur_exc.get("status") in _TERMINAL_STATUSES:
                    return
                if circuit_breaker.is_transient_failure(exc):
                    circuit_breaker.GLOBAL_BREAKER.record_failure(f"harness:{active_harness}", exc)
                try:
                    upd = self.escalate_failure(did, reason=str(exc)[:600])
                    final_st = (upd or {}).get("status") or "failed"
                except Exception:
                    final_st = "failed"
                    try:
                        self._update_dispatch(did, status="failed", error_text=str(exc)[:600])
                    except Exception:
                        pass
                self._publish("dispatch_done", {"dispatchId": did, "status": final_st, "error": str(exc)[:240]})

        threading.Thread(target=_watch_worker, name=f"mesh-w-{did}", daemon=True).start()

    def cancel_dispatch(self, dispatch_id: str, *, actor: str = "operator", reason: str = "") -> dict[str, Any]:
        """Cancel a queued, running, or interrupted dispatch and stop its bound chat session."""
        self._ensure_schema()
        did = str(dispatch_id or "").removeprefix("dispatch:").strip()
        if not did:
            raise ValueError("dispatchId 不能为空")
        cur = self.get_dispatch(did)
        if not cur:
            raise ValueError(f"dispatch {did} 不存在")
        if cur["status"] in ("completed", "failed", "circuit_broken"):
            raise ValueError(f"dispatch {did} 已终结 ({cur['status']})，无法取消")
        already = cur["status"] == "cancelled"
        err_msg = str(reason or f"cancelled by {actor}")[:300]
        updated = cur if already else self._update_dispatch(did, status="cancelled", error_text=err_msg)
        with _SHARED_LIVE_LOCK:
            opening_now = (self._storage_key(), str(did)) in _SHARED_OPENING_CHATS
            cur_latest = self.get_dispatch(did) or updated or cur
            cid = int(cur_latest.get("chatId") or 0) or int(_SHARED_LIVE_CHAT_IDS.get((self._storage_key(), str(did)), 0))
        meta = dict(cur_latest.get("meta") or {})
        already_for_cid = (
            bool(meta.get("chatCancelled"))
            and int(meta.get("chatCancelledForId") or 0) == cid
            and not self._is_unconfirmed_stop(did)
        )
        chat_cancelled = True
        chat_cancel_err = ""
        if cid <= 0 and opening_now:
            chat_cancelled = False
            chat_cancel_err = "chat is currently opening; retry cancel"
        elif cid > 0 and not already_for_cid:
            chat_cancelled, chat_cancel_err = self._stop_and_record_chat(did, cid, actor=actor or "mesh")
            updated = self.get_dispatch(did) or updated
        if not already:
            self._publish("dispatch_done", {"dispatchId": did, "status": "cancelled", "chatId": cid, "actor": actor})
        return {
            "ok": True,
            "alreadyCancelled": already,
            "chatCancelled": chat_cancelled,
            "chatCancelError": chat_cancel_err,
            "dispatch": updated,
        }

    def dispatch(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        self._ensure_schema()
        op_id = str(payload.get("operationId") or "").strip()
        workers = payload.get("workers")
        if isinstance(workers, list) and workers:
            if len(workers) > 6:
                raise ValueError("单次并行扇出最多支持 6 个异构 worker")
            items = [dict(w) for w in workers if isinstance(w, dict)]
        else:
            items = [dict(payload)]
        if not items:
            raise ValueError("workers 不能为空")
        parent_id = str(payload.get("parentId") or "").strip()
        depth = 0
        if parent_id:
            parent_d = self.get_dispatch(parent_id)
            depth = (int(parent_d.get("depth") or 0) + 1) if parent_d else 1
            import os as _os
            max_depth = max(1, int(_os.environ.get("ALLHARNESS_MESH_MAX_DEPTH", str(NESTED_WORKER_MAX_DEPTH)) or NESTED_WORKER_MAX_DEPTH))
            if depth > max_depth:
                raise ValueError(f"nested_worker_depth_exceeded: depth={depth} > max={max_depth}")

        # Validate basic spec fields before idempotency check & before creating any worktrees
        for it in items:
            if not str(it.get("spec") or it.get("prompt") or "").strip():
                raise ValueError("worker spec 不能为空")
            if str(it.get("isolation") or "shared").strip().lower() == "worktree" and int(it.get("taskId") or 0) <= 0:
                raise ValueError("isolation=worktree 必须指定有效的 taskId")

        with self._op_lock:
            if op_id:
                with self.storage._db_lock:
                    existing = self._find_by_operation_id(op_id)
                if existing:
                    return {
                        "ok": True,
                        "replayed": True,
                        "operationId": op_id,
                        "dispatches": existing,
                        "dispatchIds": [d["id"] for d in existing],
                    }

            # Prepare records (including worktree creation) only after validation & serialized op_id check
            prepared: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = []
            try:
                for it in items:
                    prepared.append(self._prepare_dispatch_record(it, actor=actor, op_id=op_id, parent_id=parent_id))
                with self.storage._db_lock:
                    with self.storage.conn:
                        for _, _, row_tuple in prepared:
                            self.storage.conn.execute(
                                """
                                INSERT INTO mesh_dispatches(
                                    id, operation_id, parent_id, task_id, chat_id, agent_name, harness,
                                    model, cwd, worktree_path, isolation, status, depth, spec, meta_json, created_at, updated_at
                                ) VALUES(?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
                                """,
                                (*row_tuple[:10], depth, *row_tuple[10:]),
                            )
            except BaseException:
                for _, ctx_item, row_tuple in prepared:
                    wt_p = str(row_tuple[8] or "")
                    if wt_p and ctx_item.get("wt_created"):
                        try:
                            from . import worktree_mgr
                            worktree_mgr.remove_worktree(self.board.repo_root, wt_p, force=True)
                        except Exception:
                            pass
                raise

        for did, ctx, row_tuple in prepared:
            try:
                self._start_worker_thread(ctx)
            except Exception as exc:
                wt_p = str(row_tuple[8] or "")
                wt_removed = False
                if ctx.get("wt_created") and wt_p:
                    existed_before = Path(wt_p).exists()
                    try:
                        from . import worktree_mgr
                        rm_res = worktree_mgr.remove_worktree(self.board.repo_root, wt_p, force=True)
                        if isinstance(rm_res, dict) and "ok" in rm_res:
                            wt_removed = bool(rm_res.get("ok"))
                        else:
                            wt_removed = bool(rm_res) or (existed_before and not Path(wt_p).exists())
                    except Exception:
                        wt_removed = existed_before and not Path(wt_p).exists()
                try:
                    upd_fields: dict[str, Any] = {
                        "status": "failed",
                        "error_text": f"worker thread start failed: {str(exc)[:300]}",
                    }
                    if wt_removed:
                        upd_fields["worktree_path"] = ""
                    self._update_dispatch(did, **upd_fields)
                except Exception:
                    pass

        created = [self.get_dispatch(did) or {"id": did, "status": "queued"} for did, _, _ in prepared]
        return {
            "ok": True,
            "replayed": False,
            "operationId": op_id,
            "dispatches": created,
            "dispatchIds": [d["id"] for d in created],
        }

    def _deliver_live_chat(
        self,
        to_addr: str,
        from_addr: str,
        msg_type: str,
        subject: str,
        body: str,
        *,
        expected_generation: int | None = None,
    ) -> None:
        target_chat_id = 0
        if to_addr.startswith("chat:"):
            try:
                target_chat_id = int(to_addr.split(":", 1)[1])
            except ValueError:
                target_chat_id = 0
        elif to_addr.startswith("dispatch:"):
            d = self.get_dispatch(to_addr)
            if d:
                if expected_generation is not None and int(d.get("consumerGeneration") or 1) != int(expected_generation):
                    return
                target_chat_id = int(d.get("chatId") or 0)
        if target_chat_id > 0:
            try:
                self.board.chat.steer_message(
                    target_chat_id,
                    mode="queue",
                    text=f"[Mesh {msg_type} from {from_addr}] {subject}\n{body}".strip(),
                    actor=from_addr,
                )
            except Exception:
                pass

    def send(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        self._ensure_schema()
        to_addr = str(payload.get("to") or "").strip()
        if not to_addr:
            raise ValueError("收件地址 to 不能为空（如 dispatch:disp_xxx / chat:12 / agent:codex）")
        msg_type = str(payload.get("type") or "status").strip().lower()
        if msg_type not in ("dispatch", "question", "steer", "finding", "merge_ready", "status"):
            msg_type = "status"
        body = str(payload.get("body") or payload.get("text") or "").strip()
        if not body:
            raise ValueError("消息正文 body 不能为空")
        subject = str(payload.get("subject") or "")[:160]
        from_addr = str(payload.get("from") or actor or "coordinator")[:120]
        mid = "msg_" + uuid.uuid4().hex[:12]
        now = time.time()
        with self.storage._db_lock:
            self.storage.conn.execute("BEGIN IMMEDIATE")
            try:
                delivery_gen = 1
                if to_addr.startswith("dispatch:"):
                    td_row = self.storage.conn.execute(
                        "SELECT consumer_generation FROM mesh_dispatches WHERE id = ? LIMIT 1",
                        (to_addr.removeprefix("dispatch:").strip(),),
                    ).fetchone()
                    if td_row:
                        delivery_gen = int(td_row["consumer_generation"] or 1)
                self.storage.conn.execute(
                    """
                    INSERT INTO mesh_mailbox(id, to_addr, from_addr, msg_type, subject, body, reply_to_id, status, delivery_generation, meta_json, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, 'unread', ?, ?, ?)
                    """,
                    (mid, to_addr, from_addr, msg_type, subject, body[:16000], str(payload.get("replyToId") or ""), delivery_gen, _jdump(payload.get("meta") or {}), now),
                )
                self.storage.conn.commit()
                row = self.storage.conn.execute("SELECT * FROM mesh_mailbox WHERE id = ? LIMIT 1", (mid,)).fetchone()
            except BaseException:
                try:
                    self.storage.conn.rollback()
                except Exception:
                    pass
                raise
        mail = self._row_to_mail(row)

        if payload.get("deliver", True):
            self._deliver_live_chat(to_addr, from_addr, msg_type, subject, body, expected_generation=delivery_gen)

        self._publish("mail", {"messageId": mid, "to": to_addr, "from": from_addr, "msgType": msg_type})
        return {"ok": True, "message": mail}

    def reply(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        self._ensure_schema()
        msg_id = str(payload.get("id") or payload.get("messageId") or "").strip()
        body = str(payload.get("body") or payload.get("text") or "").strip()
        if not msg_id or not body:
            raise ValueError("reply 需要 messageId 与 body")
        now = time.time()
        rep_id = "msg_" + uuid.uuid4().hex[:12]
        with self.storage._db_lock:
            self.storage.conn.execute("BEGIN IMMEDIATE")
            try:
                orig_row = self.storage.conn.execute("SELECT * FROM mesh_mailbox WHERE id = ? LIMIT 1", (msg_id,)).fetchone()
                orig = self._row_to_mail(orig_row)
                if not orig:
                    self.storage.conn.rollback()
                    raise ValueError(f"消息 {msg_id} 不存在")
                from_addr = str(payload.get("from") or actor or orig["to"])[:120]
                subject = (f"Re: {orig['subject']}" if orig.get("subject") else "Reply")[:160]
                delivery_gen = 1
                if orig["from"].startswith("dispatch:"):
                    td_row = self.storage.conn.execute(
                        "SELECT consumer_generation FROM mesh_dispatches WHERE id = ? LIMIT 1",
                        (orig["from"].removeprefix("dispatch:").strip(),),
                    ).fetchone()
                    if td_row:
                        delivery_gen = int(td_row["consumer_generation"] or 1)
                self.storage.conn.execute(
                    "UPDATE mesh_mailbox SET status = 'replied', read_at = COALESCE(read_at, ?) WHERE id = ?",
                    (now, msg_id),
                )
                self.storage.conn.execute(
                    """
                    INSERT INTO mesh_mailbox(id, to_addr, from_addr, msg_type, subject, body, reply_to_id, status, delivery_generation, meta_json, created_at)
                    VALUES(?, ?, ?, 'status', ?, ?, ?, 'unread', ?, '{}', ?)
                    """,
                    (rep_id, orig["from"], from_addr, subject, body[:16000], msg_id, delivery_gen, now),
                )
                self.storage.conn.commit()
                rep_row = self.storage.conn.execute("SELECT * FROM mesh_mailbox WHERE id = ? LIMIT 1", (rep_id,)).fetchone()
            except BaseException:
                try:
                    self.storage.conn.rollback()
                except Exception:
                    pass
                raise
        mail = self._row_to_mail(rep_row)
        if payload.get("deliver", True):
            self._deliver_live_chat(orig["from"], from_addr, "status", subject, body, expected_generation=delivery_gen)
        self._publish("mail", {"messageId": rep_id, "to": orig["from"], "from": from_addr, "msgType": "status"})
        return {"ok": True, "message": mail}

    def inbox(self, *, to_addr: str = "", status: str = "", limit: int = 50, mark_read: bool = False) -> dict[str, Any]:
        self._ensure_schema()
        lim = max(1, min(200, int(limit or 50)))
        clauses: list[str] = ["status != 'fenced'"]
        args: list[Any] = []
        if to_addr:
            clauses.append("to_addr = ?")
            args.append(str(to_addr).strip())
        if status:
            clauses.append("status = ?")
            args.append(str(status).strip())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(lim)
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                f"SELECT * FROM mesh_mailbox {where} ORDER BY created_at DESC LIMIT ?",
                args,
            ).fetchall()
            items = [m for m in (self._row_to_mail(r) for r in rows) if m]
            if mark_read and items:
                now = time.time()
                ids = [x["id"] for x in items if x["status"] == "unread"]
                if ids:
                    ph = ",".join("?" for _ in ids)
                    with self.storage.conn:
                        self.storage.conn.execute(
                            f"UPDATE mesh_mailbox SET status = 'read', read_at = ? WHERE id IN ({ph})",
                            [now, *ids],
                        )
        return {"ok": True, "items": items, "total": len(items)}

    def wait(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        self._ensure_schema()
        raw_ids = payload.get("dispatchIds") or payload.get("ids") or []
        if isinstance(raw_ids, str):
            raw_ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
        dispatch_ids = [str(x).removeprefix("dispatch:").strip() for x in raw_ids if str(x).strip()]
        for_addr = str(payload.get("forAddr") or payload.get("to") or "").strip()
        wait_mode = str(payload.get("waitMode") or payload.get("joinMode") or "all").strip().lower()
        if wait_mode not in ("all", "any"):
            wait_mode = "all"
        timeout_sec = max(0.05, min(300.0, float(payload.get("timeoutSec") or 25.0)))
        deadline = time.monotonic() + timeout_sec

        def _snapshot() -> tuple[bool, list[dict[str, Any]], list[str], list[dict[str, Any]]]:
            found_map = {did: d for did in dispatch_ids if (d := self.get_dispatch(did))}
            disps = list(found_map.values())
            missing_ids = [did for did in dispatch_ids if did not in found_map]
            if wait_mode == "any":
                all_done = any(d["status"] in _TERMINAL_STATUSES for d in disps)
            else:
                all_done = bool(dispatch_ids) and not missing_ids and all(d["status"] in _TERMINAL_STATUSES for d in disps)
            unread_q: list[dict[str, Any]] = []
            if for_addr:
                mail_res = self.inbox(to_addr=for_addr, status="unread", limit=20)
                unread_q = mail_res["items"]
            settled = all_done or bool(unread_q)
            return settled, disps, missing_ids, unread_q

        with self._cond:
            while True:
                settled, disps, missing_ids, unread_q = _snapshot()
                if settled:
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=rem)

        compact_disps = [
            {
                "id": d["id"],
                "harness": d["harness"],
                "agent": d["agentName"],
                "status": d["status"],
                "chatId": d["chatId"],
                "summary": (d["resultSummary"] or d["error"] or "")[:280],
                "quantPassed": (d.get("quantAudit") or {}).get("passed"),
            }
            for d in disps
        ]
        next_action = "reply_unread_mail" if unread_q else ("collect_results" if settled else "wait_again")
        return {
            "ok": True,
            "settled": settled,
            "timedOut": not settled,
            "waitMode": wait_mode,
            "dispatches": compact_disps,
            "missingIds": missing_ids,
            "unreadMail": unread_q,
            "nextAction": next_action,
        }

    def requeue_interrupted(
        self,
        dispatch_ids: list[str] | None = None,
        *,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Re-enqueue interrupted mesh dispatches that persisted a valid worker spec."""
        self._ensure_schema()
        lim = max(1, min(100, int(limit or 20)))
        clean_ids = [
            str(x).removeprefix("dispatch:").strip()
            for x in (dispatch_ids or ())
            if str(x or "").strip()
        ]
        with self.storage._db_lock:
            if clean_ids:
                ph = ",".join("?" for _ in clean_ids)
                rows = self.storage.conn.execute(
                    f"SELECT * FROM mesh_dispatches WHERE status = 'interrupted' AND id IN ({ph}) "
                    "ORDER BY updated_at ASC LIMIT ?",
                    [*clean_ids, lim],
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    "SELECT * FROM mesh_dispatches WHERE status = 'interrupted' ORDER BY updated_at ASC LIMIT ?",
                    (lim,),
                ).fetchall()

        contexts: list[dict[str, Any]] = []
        now = time.time()
        with self.storage._db_lock:
            with self.storage.conn:
                for row in rows:
                    raw_spec = str(row["spec"] or "").strip()
                    if not raw_spec:
                        continue
                    did = str(row["id"])
                    meta = _jload(row["meta_json"], {})
                    if not isinstance(meta, dict):
                        meta = {}
                    harness = str(row["harness"] or "codex").strip()
                    model = str(row["model"] or "").strip()
                    effort = str(meta.get("effort") or "").strip()
                    perm = str(meta.get("permissionMode") or "read-only").strip()
                    task_id = int(row["task_id"] or 0)
                    wt_path = str(row["worktree_path"] or "").strip()
                    cwd = wt_path if (wt_path and Path(wt_path).is_dir()) else str(row["cwd"] or self.board.repo_root).strip()
                    quant_contract = bool(meta.get("quantContract"))
                    prompt = raw_spec
                    if quant_contract and "[Quant Contract]" not in prompt:
                        prompt += (
                            "\n\n[Quant Contract] 强制遵守：唯一目标函数为 E[net_pct|fillable] * fill_rate；"
                            "禁止仅凭胜率判优；含双边>=30bps成本与T+1涨跌停约束；"
                            "报告三层样本(events/signalDays>=30/uniqueStocks)及 DSR/RealityCheck/PurgedCV。"
                        )
                    meta["requeuedCount"] = int(meta.get("requeuedCount") or 0) + 1
                    meta["requeuedAt"] = now
                    cur_upd = self.storage.conn.execute(
                        """UPDATE mesh_dispatches
                           SET status = 'queued', chat_id = 0, error_text = '', result_summary = '',
                               consumer_generation = COALESCE(consumer_generation, 1) + 1,
                               meta_json = ?, updated_at = ?
                           WHERE id = ? AND status = 'interrupted'""",
                        (_jdump(meta), now, did),
                    )
                    if int(cur_upd.rowcount or 0) <= 0:
                        continue
                    new_gen = int(row["consumer_generation"] or 1) + 1
                    self.storage.conn.execute(
                        "UPDATE mesh_mailbox SET status = 'fenced' WHERE to_addr = ? AND status = 'unread' AND COALESCE(delivery_generation, 1) < ?",
                        (f"dispatch:{did}", new_gen),
                    )
                    contexts.append({
                        "did": did,
                        "harness": harness,
                        "model": model,
                        "effort": effort,
                        "perm": perm,
                        "task_id": task_id,
                        "cwd": cwd,
                        "prompt": prompt,
                        "quant_contract": quant_contract,
                        "agent_name": str(row["agent_name"] or f"{harness}-{did[-4:]}"),
                        "actor": str(meta.get("actor") or "recovery"),
                        "timeout_sec": float(meta.get("timeoutSec") or 600.0),
                        "auto_fallback": bool(meta.get("autoFallback", False)),
                    })

        for ctx in contexts:
            try:
                self._start_worker_thread(ctx)
            except Exception as exc:
                try:
                    self._update_dispatch(
                        ctx["did"],
                        status="failed",
                        error_text=f"requeue worker thread start failed: {str(exc)[:300]}",
                    )
                except Exception:
                    pass

        requeued = [self.get_dispatch(ctx["did"]) or {"id": ctx["did"], "status": "queued"} for ctx in contexts]
        if requeued:
            self._publish("dispatch_requeued", {"dispatchIds": [d["id"] for d in requeued], "count": len(requeued)})
        return {
            "ok": True,
            "requeuedCount": len(requeued),
            "dispatchIds": [d["id"] for d in requeued],
            "dispatches": requeued,
        }

    def status(self, *, limit: int = 40) -> dict[str, Any]:
        self._ensure_schema()
        lim = max(1, min(100, int(limit or 40)))
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM mesh_dispatches ORDER BY updated_at DESC LIMIT ?", (lim,)
            ).fetchall()
            unread = int(self.storage.conn.execute(
                "SELECT COUNT(*) FROM mesh_mailbox WHERE status = 'unread'"
            ).fetchone()[0])
        items = [d for d in (self._row_to_dispatch(r) for r in rows) if d]
        active = sum(1 for x in items if x["status"] in ("queued", "running"))
        interrupted = sum(1 for x in items if x["status"] == "interrupted")
        return {"ok": True, "active": active, "interrupted": interrupted, "unreadMail": unread, "dispatches": items}


def check_close_guard(storage: Any, task_id: int) -> dict[str, Any] | None:
    try:
        active_workers = has_active_workers_for_task(storage, task_id)
    except Exception as exc:
        return {
            "ok": False,
            "code": "guard_unavailable",
            "error": f"无法校验活跃 Mesh worker 状态（fail-closed）: {str(exc)[:180]}",
        }
    if not active_workers:
        return None
    return {
        "ok": False,
        "code": "task_has_active_workers",
        "activeWorkers": [w["id"] for w in active_workers],
        "error": f"任务 #{task_id} 仍有 {len(active_workers)} 个活跃 Mesh worker 运行中，禁止直接结单（如需强制请传 force=True）",
    }


def has_active_workers_for_task(storage: Any, task_id: int) -> list[dict[str, Any]]:
    tid = int(task_id or 0)
    if tid <= 0 or storage is None or not hasattr(storage, "conn"):
        return []
    try:
        with storage._db_lock:
            rows = storage.conn.execute(
                "SELECT id, status, agent_name FROM mesh_dispatches WHERE task_id = ? AND status IN ('queued', 'running')",
                (tid,),
            ).fetchall()
        return [{"id": r["id"], "status": r["status"], "agentName": r["agent_name"]} for r in rows]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def mesh_manager(board: Any) -> AgentMesh:
    with board.lock:
        mgr = getattr(board, "mesh", None)
        if mgr is None:
            mgr = AgentMesh(board)
            board.mesh = mgr
        return mgr


def dispatch_http(method: str, route: str, query: dict, payload: dict, auth: dict, is_local: bool, board: Any):
    def reply(st: int, data: dict):
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return st, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Content-Length": str(len(encoded))}, encoded

    if not is_local or auth.get("role") != "operator":
        return reply(403, {"ok": False, "error": "Agent Mesh 仅允许本机 operator 操作"})
    try:
        mgr = mesh_manager(board)
        actor = str((payload or {}).get("actor") or (payload or {}).get("agent") or "operator")
        if method in ("GET", "HEAD"):
            if route == "/_board/api/mesh/status":
                lim = int(query.get("limit", ["40"])[0] or 40)
                return reply(200, mgr.status(limit=lim))
            if route == "/_board/api/mesh/inbox":
                return reply(200, mgr.inbox(
                    to_addr=query.get("to", [""])[0],
                    status=query.get("status", [""])[0],
                    limit=int(query.get("limit", ["50"])[0] or 50),
                    mark_read=str(query.get("markRead", [""])[0]).lower() in ("1", "true"),
                ))
            return reply(404, {"ok": False, "error": "unknown mesh GET endpoint"})
        if method != "POST":
            return reply(405, {"ok": False, "error": "method not allowed"})
        if route == "/_board/api/mesh/dispatch":
            return reply(200, mgr.dispatch(payload, actor=actor))
        if route == "/_board/api/mesh/send":
            return reply(200, mgr.send(payload, actor=actor))
        if route == "/_board/api/mesh/reply":
            return reply(200, mgr.reply(payload, actor=actor))
        if route == "/_board/api/mesh/wait":
            return reply(200, mgr.wait(payload, actor=actor))
        if route == "/_board/api/mesh/ask":
            return reply(200, mgr.ask(
                to_addr=str((payload or {}).get("to") or ""),
                body=str((payload or {}).get("body") or (payload or {}).get("text") or ""),
                from_addr=str((payload or {}).get("from") or actor),
                subject=str((payload or {}).get("subject") or ""),
                timeout_sec=float((payload or {}).get("timeoutSec") or 30.0),
            ))
        if route == "/_board/api/mesh/cancel":
            return reply(200, mgr.cancel_dispatch(
                str((payload or {}).get("dispatchId") or (payload or {}).get("id") or ""),
                actor=actor,
                reason=str((payload or {}).get("reason") or ""),
            ))
        if route == "/_board/api/mesh/requeue":
            raw_ids = (payload or {}).get("dispatchIds")
            ids_list = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else None
            return reply(200, mgr.requeue_interrupted(ids_list, limit=int((payload or {}).get("limit") or 20)))
        return reply(404, {"ok": False, "error": "unknown mesh POST endpoint"})
    except (ValueError, TypeError, KeyError) as exc:
        return reply(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        return reply(500, {"ok": False, "error": str(exc)})
