"""Durable deferred trigger queue & DAG task waitFor gate for Multi-Agent Collaboration."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import threading
import time
import uuid
from typing import Any, Callable

from . import chat_chain_agent_ops, chat_chain_probes
from .chat_chain_store import redact_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS collab_deferred_triggers (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL,
    lane TEXT NOT NULL DEFAULT 'main',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'waiting',
    wait_spec_json TEXT NOT NULL DEFAULT '{}',
    submit_payload_json TEXT NOT NULL DEFAULT '{}',
    wait_state_json TEXT NOT NULL DEFAULT '{}',
    wait_output_json TEXT NOT NULL DEFAULT '{}',
    result_run_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    fired_at REAL
);
CREATE INDEX IF NOT EXISTS idx_collab_wait_room ON collab_deferred_triggers(room_id, status, created_at);
"""

_TERMINAL_TRIGGER_STATUSES = frozenset({"fired", "failed", "cancelled"})


def _jload(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw:
        return default() if callable(default) else default
    try:
        val = json.loads(str(raw))
        return val if isinstance(val, type(default() if callable(default) else default)) else (default() if callable(default) else default)
    except Exception:
        return default() if callable(default) else default


def _jdump(val: Any) -> str:
    try:
        return json.dumps(val, ensure_ascii=False)
    except Exception:
        return "{}"


def _run_wait_spec(
    board: Any,
    wait_spec: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    actor: str = "operator",
    room_id: str = "",
) -> dict[str, Any]:
    """Execute a wait condition (agent/chat/mesh/collab/board_task/shell/http/port/file/timer)."""
    spec = dict(wait_spec or {})
    kind = str(spec.get("kind") or spec.get("targetType") or "wait_agent").strip().lower()
    if kind in ("chat", "mesh", "collab", "board_task", "task", "room"):
        cfg = dict(spec)
        if "targetType" not in cfg:
            cfg["targetType"] = kind
        kind = "wait_agent"
    elif kind == "current_room":
        cfg = dict(spec)
        cfg["targetType"] = "collab"
        cfg["roomId"] = str(cfg.get("roomId") or room_id or "")
        if cfg.get("runId"):
            cfg["targetId"] = str(cfg["runId"])
        else:
            cfg["targetId"] = cfg["roomId"]
        kind = "wait_agent"
    else:
        cfg = dict(spec)

    step = {"id": 0, "kind": kind, "title": str(spec.get("title") or kind), "config": cfg}
    ctx = {
        "board": board,
        "cwd": str(spec.get("cwd") or getattr(board, "repo_root", ".")),
        "projectKey": str(spec.get("projectKey") or ""),
        "actor": actor,
    }
    if kind == "wait_agent":
        return chat_chain_agent_ops.wait_agent_targets(step, ctx, cancel_event=cancel_event, on_progress=on_progress)
    if kind == "dispatch_agent":
        return chat_chain_agent_ops.dispatch_and_wait_agents(step, ctx, cancel_event=cancel_event, on_progress=on_progress)
    probe_map = {
        "shell_exec": chat_chain_probes.exec_shell_command,
        "wait_project": chat_chain_probes.wait_project_ready,
        "wait_http": chat_chain_probes.wait_http_probe,
        "wait_port": chat_chain_probes.wait_port_probe,
        "wait_file": chat_chain_probes.wait_file_signal,
        "wait_timer": chat_chain_probes.wait_timer_delay,
    }
    fn = probe_map.get(kind)
    if fn is None:
        return chat_chain_probes._make_result(False, f"不支持的等待条件类型: {kind}", error="unsupported wait kind")
    return fn(step, ctx, cancel_event=cancel_event, on_progress=on_progress)


def await_task_wait_for(board: Any, run: dict[str, Any], task_item: dict[str, Any], stop: threading.Event) -> str:
    """Wait on a DAG task node's `waitFor` spec before invoking its LLM/CLI worker."""
    wf = task_item.get("waitFor")
    if not isinstance(wf, dict) or not wf:
        return ""
    res = _run_wait_spec(
        board,
        wf,
        cancel_event=stop,
        actor="collab-dag",
        room_id=str(run.get("roomId") or ""),
    )
    if not res.get("ok"):
        on_timeout = str(wf.get("onTimeout") or wf.get("onFailure") or "fail").strip().lower()
        if on_timeout != "continue":
            raise RuntimeError(str(res.get("error") or res.get("summary") or "前置 waitFor 条件未满足"))
    summary = str(res.get("summary") or "").strip()
    tail = str(res.get("tail") or "").strip()
    parts = [f"### 前置跨 Agent 等待结果（task:{task_item.get('id')}）"]
    if summary:
        parts.append(f"- 摘要: {summary}")
    if tail:
        parts.append(f"```text\n{tail[-3500:]}\n```")
    return "\n".join(parts)


@dataclass
class _TriggerControl:
    trigger_id: str
    room_id: str
    cancel_event: threading.Event = field(default_factory=threading.Event)
    fire_now_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    last_sse: float = 0.0


class CollabWaitManager:
    """Persistent deferred trigger queue for Multi-Agent Collaboration rooms."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.storage = board.storage
        self._lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._workers: dict[str, _TriggerControl] = {}
        self._schema_ready = False
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self.storage._db_lock:
            with self.storage.conn:
                self.storage.conn.executescript(SCHEMA)
        self._schema_ready = True

    @staticmethod
    def _row_to_trigger(row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        r = dict(row)
        return {
            "id": str(r["id"]),
            "roomId": str(r["room_id"]),
            "lane": str(r.get("lane") or "main"),
            "title": str(r.get("title") or ""),
            "status": str(r.get("status") or "waiting"),
            "waitSpec": _jload(r.get("wait_spec_json"), dict),
            "submitPayload": _jload(r.get("submit_payload_json"), dict),
            "waitState": _jload(r.get("wait_state_json"), dict),
            "waitOutput": _jload(r.get("wait_output_json"), dict),
            "resultRunId": str(r.get("result_run_id") or ""),
            "error": str(r.get("error") or ""),
            "createdBy": str(r.get("created_by") or "operator"),
            "createdAt": float(r.get("created_at") or 0),
            "updatedAt": float(r.get("updated_at") or 0),
            "firedAt": float(r["fired_at"]) if r.get("fired_at") else None,
        }

    def get_trigger(self, trigger_id: str) -> dict[str, Any] | None:
        self._ensure_schema()
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                "SELECT * FROM collab_deferred_triggers WHERE id = ? LIMIT 1", (str(trigger_id),)
            ).fetchone()
        return self._row_to_trigger(row)

    def list_triggers(self, *, room_id: str = "", include_finished: bool = False, limit: int = 30) -> list[dict[str, Any]]:
        self._ensure_schema()
        clauses: list[str] = []
        args: list[Any] = []
        if room_id:
            clauses.append("room_id = ?")
            args.append(str(room_id))
        if not include_finished:
            clauses.append("status = 'waiting'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(max(1, min(100, int(limit or 30))))
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                f"SELECT * FROM collab_deferred_triggers {where} ORDER BY created_at DESC LIMIT ?",
                args,
            ).fetchall()
        return [t for t in (self._row_to_trigger(r) for r in rows) if t]

    def _update_trigger(self, tid: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"status", "wait_state_json", "wait_output_json", "result_run_id", "error", "fired_at"}
        sets = ["updated_at = ?"]
        args: list[Any] = [time.time()]
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                args.append(v)
        args.append(str(tid))
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                f"UPDATE collab_deferred_triggers SET {', '.join(sets)} WHERE id = ?",
                args,
            )
        return self.get_trigger(tid)

    def _publish_room_triggers(self, room_id: str, *, force: bool = False, ctrl: _TriggerControl | None = None) -> None:
        bus = getattr(self.board, "stream_bus", None)
        if bus is None:
            return
        if not force and ctrl is not None:
            now_m = time.monotonic()
            if (now_m - ctrl.last_sse) < 0.6:
                return
            ctrl.last_sse = now_m
        items = self.list_triggers(room_id=room_id, include_finished=False, limit=20)
        bus.publish(
            "collab_delta",
            f"collab:{room_id}",
            {
                "roomId": str(room_id),
                "kind": "wait_queue",
                "triggers": items,
                "ts": round(time.time(), 3),
            },
        )

    def create_trigger(self, payload: dict[str, Any], *, actor: str = "operator") -> dict[str, Any]:
        self._ensure_schema()
        from . import collaboration
        svc = collaboration.manager(self.board)
        room_id = str(payload.get("roomId") or "").strip()
        room = svc.store.get("room", room_id) if room_id else None
        if not room:
            raise ValueError("群聊不存在")
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("下一步发送给群聊的内容不能为空")

        raw_spec = payload.get("waitSpec") if isinstance(payload.get("waitSpec"), dict) else {}
        wait_spec = dict(raw_spec)
        kind = str(wait_spec.get("kind") or payload.get("waitKind") or "current_room").strip().lower()
        wait_spec["kind"] = kind

        lane = str(payload.get("lane") or "main").strip() or "main"
        if kind == "current_room" and not wait_spec.get("runId"):
            active_run = svc.store.active_run_in_lane(room_id, lane)
            if active_run:
                wait_spec["runId"] = str(active_run["id"])
            wait_spec["roomId"] = room_id

        submit_payload = {
            "roomId": room_id,
            "lane": lane,
            "text": text,
            "concurrent": bool(payload.get("concurrent", kind != "current_room")),
            "autoAcceptPrevious": bool(payload.get("autoAcceptPrevious", kind == "current_room")),
            "webResearch": bool(payload.get("webResearch", False)),
        }
        if isinstance(payload.get("mentionIds"), list):
            submit_payload["mentionIds"] = [str(x) for x in payload["mentionIds"] if str(x or "").strip()]
        elif payload.get("mentionId"):
            submit_payload["mentionId"] = str(payload["mentionId"])
        if isinstance(payload.get("contextRefs"), list):
            submit_payload["contextRefs"] = payload["contextRefs"]
        if payload.get("reviewMode"):
            submit_payload["reviewMode"] = str(payload["reviewMode"])

        inject_wait_output = bool(payload.get("injectWaitOutput", True))
        on_wait_failure = str(payload.get("onWaitFailure") or "stop").strip().lower()
        wait_spec["injectWaitOutput"] = inject_wait_output
        wait_spec["onWaitFailure"] = on_wait_failure

        tid = "cw_" + uuid.uuid4().hex[:10]
        title = str(payload.get("title") or wait_spec.get("title") or f"{kind} → 群聊接续").strip()[:160]
        now = time.time()
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """
                INSERT INTO collab_deferred_triggers (
                    id, room_id, lane, title, status, wait_spec_json, submit_payload_json,
                    wait_state_json, wait_output_json, result_run_id, error, created_by,
                    created_at, updated_at, fired_at
                ) VALUES (?, ?, ?, ?, 'waiting', ?, ?, '{}', '{}', '', '', ?, ?, ?, NULL)
                """,
                (tid, room_id, lane, title, _jdump(wait_spec), _jdump(submit_payload), str(actor or "operator")[:80], now, now),
            )

        self._spawn_watcher(tid, room_id)
        self._publish_room_triggers(room_id, force=True)
        return self.get_trigger(tid) or {}

    def _spawn_watcher(self, tid: str, room_id: str) -> None:
        with self._lock:
            old = self._workers.get(tid)
            if old and old.thread and old.thread.is_alive():
                return
            ctrl = _TriggerControl(trigger_id=tid, room_id=room_id)
            t = threading.Thread(
                target=self._watch_trigger,
                args=(ctrl,),
                name=f"collab-wait-{tid}",
                daemon=True,
            )
            ctrl.thread = t
            self._workers[tid] = ctrl
            t.start()

    def _watch_trigger(self, ctrl: _TriggerControl) -> None:
        tid = ctrl.trigger_id
        room_id = ctrl.room_id
        try:
            trig = self.get_trigger(tid)
            if not trig or trig["status"] != "waiting":
                return
            spec = trig["waitSpec"]
            kind = str(spec.get("kind") or "current_room")

            def _on_prog(ws: dict[str, Any]) -> None:
                self._update_trigger(tid, wait_state_json=_jdump(ws))
                self._publish_room_triggers(room_id, force=False, ctrl=ctrl)

            # current_room without an active run at creation fires immediately
            if kind == "current_room" and not spec.get("runId"):
                wait_res = chat_chain_probes._make_result(True, "当前群聊无运行中任务，立即发送")
            else:
                wait_res = _run_wait_spec(
                    self.board,
                    spec,
                    cancel_event=ctrl.cancel_event,
                    on_progress=_on_prog,
                    actor=trig.get("createdBy") or "operator",
                    room_id=room_id,
                )

            if self._shutdown_event.is_set():
                return
            if ctrl.cancel_event.is_set() and not ctrl.fire_now_event.is_set():
                self._update_trigger(tid, status="cancelled", error="已取消")
                self._publish_room_triggers(room_id, force=True)
                return

            if not ctrl.fire_now_event.is_set() and not wait_res.get("ok"):
                if str(spec.get("onWaitFailure") or "stop") != "continue":
                    err = str(wait_res.get("error") or wait_res.get("summary") or "等待条件失败")
                    self._update_trigger(tid, status="failed", wait_output_json=_jdump(wait_res), error=err)
                    self._publish_room_triggers(room_id, force=True)
                    return

            sub = dict(trig["submitPayload"])
            sub["requestId"] = f"wait_{tid}"
            if ctrl.fire_now_event.is_set() and sub.get("lane", "main") == "main" and sub.get("concurrent") is not False:
                sub["concurrent"] = True
            if spec.get("injectWaitOutput", True) and not ctrl.fire_now_event.is_set():
                summary = str(wait_res.get("summary") or "").strip()
                tail = str(wait_res.get("tail") or "").strip()
                prefix_parts: list[str] = []
                if summary:
                    prefix_parts.append(f"### 前置等待完成摘要\n- {summary}")
                if tail:
                    prefix_parts.append(f"```text\n{tail[-3000:]}\n```")
                if prefix_parts:
                    sub["text"] = ("\n".join(prefix_parts) + "\n\n" + str(sub.get("text") or "")).strip()[:12000]

            from . import collaboration
            svc = collaboration.manager(self.board)
            run_obj = svc.submit(sub)
            self._update_trigger(
                tid,
                status="fired",
                wait_output_json=_jdump(wait_res),
                result_run_id=str((run_obj or {}).get("id") or ""),
                error="",
                fired_at=time.time(),
            )
            self._publish_room_triggers(room_id, force=True)
        except Exception as exc:
            self._update_trigger(tid, status="failed", error=redact_text(str(exc))[:600])
            self._publish_room_triggers(room_id, force=True)
        finally:
            with self._lock:
                cur = self._workers.get(tid)
                if cur is ctrl:
                    self._workers.pop(tid, None)

    def cancel_trigger(self, trigger_id: str) -> dict[str, Any]:
        trig = self.get_trigger(trigger_id)
        if not trig:
            raise ValueError(f"等待触发器 {trigger_id} 不存在")
        if trig["status"] in _TERMINAL_TRIGGER_STATUSES:
            return trig
        with self._lock:
            ctrl = self._workers.get(str(trigger_id))
        if ctrl is not None:
            ctrl.cancel_event.set()
        updated = self._update_trigger(str(trigger_id), status="cancelled", error="用户取消")
        self._publish_room_triggers(trig["roomId"], force=True)
        return updated or trig

    def fire_now(self, trigger_id: str) -> dict[str, Any]:
        trig = self.get_trigger(trigger_id)
        if not trig:
            raise ValueError(f"等待触发器 {trigger_id} 不存在")
        if trig["status"] in _TERMINAL_TRIGGER_STATUSES:
            return trig
        with self._lock:
            ctrl = self._workers.get(str(trigger_id))
        if ctrl is not None:
            ctrl.fire_now_event.set()
            ctrl.cancel_event.set()
            if ctrl.thread and ctrl.thread.is_alive():
                ctrl.thread.join(timeout=3.0)
        else:
            # No live thread (e.g. cold row), spawn with fire_now_event pre-set
            nctrl = _TriggerControl(trigger_id=str(trigger_id), room_id=trig["roomId"])
            nctrl.fire_now_event.set()
            nctrl.cancel_event.set()
            self._watch_trigger(nctrl)
        return self.get_trigger(str(trigger_id)) or trig

    def rehydrate_on_boot(self) -> None:
        for trig in self.list_triggers(include_finished=False, limit=50):
            self._spawn_watcher(trig["id"], trig["roomId"])

    def shutdown(self, timeout: float = 1.5) -> None:
        self._shutdown_event.set()
        with self._lock:
            ctrls = list(self._workers.values())
        for c in ctrls:
            c.cancel_event.set()
        deadline = time.monotonic() + max(0.2, float(timeout))
        for c in ctrls:
            if c.thread and c.thread.is_alive():
                c.thread.join(timeout=max(0.05, deadline - time.monotonic()))


def wait_manager(board: Any) -> CollabWaitManager:
    with board.lock:
        mgr = getattr(board, "collab_wait", None)
        if mgr is None:
            mgr = CollabWaitManager(board)
            board.collab_wait = mgr
        return mgr
