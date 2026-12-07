"""多Agent协作 · 高并发微批异步历史持久化与实时流式泳道快照注册表。"""
from __future__ import annotations

from collections import OrderedDict
import contextlib
import copy
import queue
import sqlite3
import threading
import time
from typing import Any

_BATCH_WINDOW_SEC = 0.050
_BATCH_MAX_ITEMS = 128
_TOOLS_FLUSH_DEBOUNCE_SEC = 0.120
_LANE_IDLE_TTL_SEC = 1800.0
_MAX_THOUGHTS_PER_LANE = 24
_MAX_TOOLS_PER_LANE = 200
_MAX_TOOLS_PER_RUN = 400
_MAX_TEXT_CHARS = 200_000
_MAX_THOUGHT_CHARS = 16_000


class CollaborationLiveState:
    """Thread-safe live lane snapshot registry + micro-batched async SQLite history writer."""

    def __init__(self, store: Any, *, queue_maxsize: int = 8192, event_log: Any = None) -> None:
        self.store = store
        self.event_log = event_log
        self._lanes_lock = threading.RLock()
        self._lanes: dict[str, dict[str, dict[str, Any]]] = {}
        self._expert_locks_guard = threading.Lock()
        self._expert_locks: dict[tuple[str, str], threading.RLock] = {}

        self._tools_lock = threading.RLock()
        self._run_tools: dict[str, OrderedDict[str, dict[str, Any]]] = {}
        self._run_room_map: dict[str, str] = {}
        self._dirty_runs: dict[str, float] = {}
        self._dirty_ver: dict[str, int] = {}
        self._last_flush_ok = True

        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=max(128, int(queue_maxsize)))
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker = threading.Thread(
            target=self._run_loop,
            name="mas-async-hist",
            daemon=True,
        )
        self._worker.start()

    # ── 1. 内存实时流式执行泳道快照 ───────────────────────────────────────────

    @staticmethod
    def _lane_key(run_id: str, expert_id: str, step: str) -> str:
        return f"{str(run_id or '')}:{str(expert_id or '')}:{str(step or '')}"

    @contextlib.contextmanager
    def expert_slot(
        self,
        run_id: str,
        expert_id: str,
        stop_event: threading.Event | None = None,
        check_fn: Any = None,
    ):
        """Serialize calls for the same (run_id, expert_id) while remaining interruptible."""
        r_id = str(run_id or "").strip()
        e_id = str(expert_id or "").strip()
        if not r_id or not e_id:
            yield
            return
        slot_key = (r_id, e_id)
        with self._expert_locks_guard:
            lock = self._expert_locks.get(slot_key)
            if lock is None:
                lock = threading.RLock()
                self._expert_locks[slot_key] = lock
        while not lock.acquire(timeout=0.25):
            if callable(check_fn):
                check_fn()
            elif stop_event is not None and stop_event.is_set():
                raise RuntimeError("stopped")
        try:
            yield
        finally:
            lock.release()

    def clear_lane(self, room_id: str, run_id: str, expert_id: str = "", step: str = "") -> None:
        rid = str(room_id or "").strip()
        r_id = str(run_id or "").strip()
        e_id = str(expert_id or "").strip()
        st_name = str(step or "").strip()
        if not rid:
            return
        with self._lanes_lock:
            room_lanes = self._lanes.get(rid)
            if not room_lanes:
                return
            if st_name:
                room_lanes.pop(self._lane_key(r_id, e_id, st_name), None)
            elif e_id:
                for k in [
                    kk for kk, lv in room_lanes.items()
                    if lv.get("runId") == r_id and lv.get("expertId") == e_id
                ]:
                    room_lanes.pop(k, None)
            if not room_lanes:
                self._lanes.pop(rid, None)

    def record_delta(
        self,
        room_id: str,
        run_id: str,
        *,
        expert_id: str = "",
        expert_name: str = "",
        step: str = "",
        kind: str = "text",
        delta: str = "",
        status: str = "streaming",
        extra: dict[str, Any] | None = None,
    ) -> None:
        rid = str(room_id or "").strip()
        if not rid:
            return
        r_id = str(run_id or "").strip()
        e_id = str(expert_id or "").strip()
        st_name = str(step or "").strip()
        lk = self._lane_key(r_id, e_id, st_name)
        now = time.time()
        ext = extra if isinstance(extra, dict) else {}

        with self._lanes_lock:
            room_lanes = self._lanes.setdefault(rid, {})
            if kind == "phase":
                return
            if kind == "run_settled":
                if r_id:
                    for k in [kk for kk, lv in room_lanes.items() if lv.get("runId") == r_id]:
                        room_lanes.pop(k, None)
                    if not room_lanes:
                        self._lanes.pop(rid, None)
                return
            if kind == "lane_clear":
                if st_name:
                    room_lanes.pop(lk, None)
                elif e_id:
                    for k in [
                        kk for kk, lv in room_lanes.items()
                        if lv.get("runId") == r_id and lv.get("expertId") == e_id
                    ]:
                        room_lanes.pop(k, None)
                if not room_lanes:
                    self._lanes.pop(rid, None)
                return
            if kind == "reset":
                lane = room_lanes.get(lk)
                if lane is not None:
                    lane["text"] = ""
                    lane["updatedAt"] = now
                return
            if kind == "message" or (status in ("error", "cancelled", "paused") and kind != "tool"):
                if not st_name and r_id:
                    for k in [kk for kk, lv in room_lanes.items() if lv.get("runId") == r_id]:
                        room_lanes.pop(k, None)
                else:
                    room_lanes.pop(lk, None)
                if not room_lanes:
                    self._lanes.pop(rid, None)
                return

            lane = room_lanes.get(lk)
            if lane is None:
                lane = {
                    "key": lk,
                    "roomId": rid,
                    "runId": r_id,
                    "expertId": e_id,
                    "expertName": str(expert_name or e_id or "Expert"),
                    "step": st_name,
                    "startedAt": now,
                    "updatedAt": now,
                    "status": "streaming",
                    "progress": "",
                    "thoughts": [],
                    "tools": [],
                    "text": "",
                    "_thoughtIdx": {},
                    "_toolIdx": {},
                }
                room_lanes[lk] = lane
            else:
                lane["updatedAt"] = now
                if expert_name and not lane.get("expertName"):
                    lane["expertName"] = str(expert_name)

            if kind == "start":
                lane["status"] = "streaming"
                return

            if kind == "progress":
                prog = str(ext.get("progress") or delta or "").strip()[:140]
                if prog:
                    lane["progress"] = prog
                return

            if kind == "thought" and delta:
                tk = str(ext.get("thoughtKey") or "default")
                t_idx_map: dict[str, int] = lane["_thoughtIdx"]
                thoughts: list[dict[str, Any]] = lane["thoughts"]
                if tk in t_idx_map:
                    item = thoughts[t_idx_map[tk]]
                    cur = str(item.get("text") or "")
                    if len(cur) < _MAX_THOUGHT_CHARS:
                        item["text"] = (cur + str(delta))[:_MAX_THOUGHT_CHARS]
                        item["updatedAt"] = now
                elif len(thoughts) < _MAX_THOUGHTS_PER_LANE:
                    t_idx_map[tk] = len(thoughts)
                    thoughts.append({
                        "key": tk,
                        "text": str(delta)[:_MAX_THOUGHT_CHARS],
                        "createdAt": now,
                        "updatedAt": now,
                    })
                return

            if kind == "tool":
                tl_key = str(ext.get("toolKey") or f"t-{len(lane['tools'])}")
                tl_idx_map: dict[str, int] = lane["_toolIdx"]
                tools: list[dict[str, Any]] = lane["tools"]
                tl_status = str(ext.get("toolStatus") or status or "running")
                tl_title = str(ext.get("toolTitle") or "")[:140]
                tl_text = str(ext.get("text") or "")[:2000]
                tl_dur = float(ext.get("durationSec") or 0.0)
                if tl_key in tl_idx_map:
                    prev = tools[tl_idx_map[tl_key]]
                    if tl_title:
                        prev["title"] = tl_title
                    if tl_text:
                        prev["text"] = tl_text
                    if tl_status:
                        prev["status"] = tl_status
                    if tl_dur > 0:
                        prev["durationSec"] = tl_dur
                    prev["updatedAt"] = now
                elif len(tools) < _MAX_TOOLS_PER_LANE:
                    tl_idx_map[tl_key] = len(tools)
                    tools.append({
                        "key": tl_key,
                        "title": tl_title,
                        "text": tl_text,
                        "status": tl_status,
                        "durationSec": tl_dur,
                        "createdAt": now,
                        "updatedAt": now,
                    })
                return

            if kind == "text" and delta:
                cur_txt = str(lane.get("text") or "")
                if len(cur_txt) < _MAX_TEXT_CHARS:
                    lane["text"] = (cur_txt + str(delta))[:_MAX_TEXT_CHARS]

    def record_progress(
        self,
        room_id: str,
        run_id: str,
        *,
        expert_id: str = "",
        expert_name: str = "",
        step: str = "",
        progress: str = "",
    ) -> None:
        if not progress:
            return
        self.record_delta(
            room_id,
            run_id,
            expert_id=expert_id,
            expert_name=expert_name,
            step=step,
            kind="progress",
            extra={"progress": progress},
        )

    def clear_run(self, room_id: str, run_id: str) -> None:
        rid = str(room_id or "").strip()
        r_id = str(run_id or "").strip()
        if r_id:
            with self._expert_locks_guard:
                for sk in [k for k in self._expert_locks if k[0] == r_id]:
                    self._expert_locks.pop(sk, None)
        if not rid or not r_id:
            return
        with self._lanes_lock:
            room_lanes = self._lanes.get(rid)
            if not room_lanes:
                return
            for k in [kk for kk, lv in room_lanes.items() if lv.get("runId") == r_id]:
                room_lanes.pop(k, None)
            if not room_lanes:
                self._lanes.pop(rid, None)

    def emit_terminal(self, room_id: str, run_id: str, status: str, *, error: str = "") -> dict[str, Any] | None:
        """Atomically flush, close dangling running tools, clear lanes, and append lifecycle event."""
        from .collaboration_event_log import status_to_event_kind

        rid = str(room_id or "").strip()
        r_id = str(run_id or "").strip()
        st = str(status or "completed").strip().lower()
        if st in ("failed", "cancelled", "rejected"):
            dangling_tool_status = "error"
        elif st in ("awaiting_approval", "awaiting_user", "paused", "interrupted"):
            dangling_tool_status = "paused"
        else:
            dangling_tool_status = "done"
        if r_id:
            with self._tools_lock:
                bucket = self._run_tools.get(r_id)
                if bucket:
                    changed = False
                    for item in bucket.values():
                        if isinstance(item, dict) and item.get("status") in ("running", "paused"):
                            item["status"] = dangling_tool_status
                            changed = True
                    if changed:
                        self._dirty_runs[r_id] = time.time()
                        self._dirty_ver[r_id] = int(self._dirty_ver.get(r_id) or 0) + 1
        try:
            self.flush(room_id=rid, run_id=r_id, timeout=2.0)
        except Exception:
            pass
        self.clear_run(rid, r_id)
        if self.event_log is not None:
            return self.event_log.append(
                rid,
                r_id,
                status_to_event_kind(st),
                step=st,
                status=st,
                payload={"error": str(error or "")[:320]} if error else {},
            )
        return None

    def snapshot_room(
        self,
        room_id: str,
        active_run_ids: set[str] | None = None,
        active_step_keys: dict[str, set[str]] | None = None,
    ) -> list[dict[str, Any]]:
        rid = str(room_id or "").strip()
        if not rid:
            return []
        now = time.time()
        out: list[dict[str, Any]] = []
        with self._lanes_lock:
            room_lanes = self._lanes.get(rid)
            if not room_lanes:
                return []
            stale_keys = []
            for lk, lv in room_lanes.items():
                if (now - float(lv.get("updatedAt") or 0.0)) > _LANE_IDLE_TTL_SEC:
                    stale_keys.append(lk)
                    continue
                lv_rid = str(lv.get("runId") or "")
                if active_run_ids is not None and lv_rid and lv_rid not in active_run_ids:
                    stale_keys.append(lk)
                    continue
                lv_step = str(lv.get("step") or "")
                if active_step_keys is not None and lv_rid in active_step_keys:
                    if lv_step and lv_step not in active_step_keys[lv_rid]:
                        stale_keys.append(lk)
                        continue
                clean = {k: copy.deepcopy(v) for k, v in lv.items() if not k.startswith("_")}
                out.append(clean)
            for sk in stale_keys:
                room_lanes.pop(sk, None)
            if not room_lanes:
                self._lanes.pop(rid, None)
        out.sort(key=lambda x: float(x.get("startedAt") or 0.0))
        return out

    def active_rooms_summary(self) -> dict[str, dict[str, Any]]:
        now = time.time()
        summary: dict[str, dict[str, Any]] = {}
        with self._lanes_lock:
            for rid, room_lanes in list(self._lanes.items()):
                live_experts: list[str] = []
                seen_exp: set[str] = set()
                running_tools = 0
                lane_cnt = 0
                for lv in room_lanes.values():
                    if (now - float(lv.get("updatedAt") or 0.0)) > _LANE_IDLE_TTL_SEC:
                        continue
                    lane_cnt += 1
                    eid = str(lv.get("expertId") or "")
                    if eid and eid not in seen_exp:
                        seen_exp.add(eid)
                        live_experts.append(eid)
                    for tl in lv.get("tools") or ():
                        if tl.get("status") == "running":
                            running_tools += 1
                if lane_cnt > 0:
                    summary[rid] = {
                        "laneCount": lane_cnt,
                        "expertIds": live_experts,
                        "runningTools": running_tools,
                    }
        return summary

    # ── 2. 高并发微批异步写库队列 & 工具历史持久化 ───────────────────────────

    def enqueue_process_message(self, room_id: str, sender: str, text: str, **meta: Any) -> None:
        rid = str(room_id or "").strip()
        if not rid:
            return
        item = (rid, str(sender or "system"), str(text or ""), dict(meta, createdAt=time.time()))
        try:
            self._queue.put_nowait(("msg", item))
            self._wake.set()
        except queue.Full:
            # 队列极度拥塞时降级同步写入单条，保证工具完成/错误记录不丢
            try:
                self._write_message_batch([item])
            except Exception:
                pass

    def record_tool_call(self, room_id: str, run_id: str, record: dict[str, Any]) -> None:
        rid = str(room_id or "").strip()
        r_id = str(run_id or "").strip()
        if not r_id or not isinstance(record, dict):
            return
        t_key = str(record.get("toolKey") or "").strip()
        if not t_key:
            t_key = f"{record.get('step') or ''}:{record.get('expertId') or ''}:{record.get('tool') or ''}:{len(self._run_tools.get(r_id, ()))}"
        now = time.time()
        clean_rec = {
            "toolKey": t_key[:160],
            "step": str(record.get("step") or "")[:80],
            "expertId": str(record.get("expertId") or "")[:80],
            "expertName": str(record.get("expertName") or "")[:80],
            "tool": str(record.get("tool") or "")[:120],
            "source": str(record.get("source") or "MCP")[:60],
            "argsPreview": str(record.get("argsPreview") or "")[:240],
            "resultPreview": str(record.get("resultPreview") or "")[:800],
            "status": str(record.get("status") or "running")[:24],
            "durationSec": float(record.get("durationSec") or 0.0),
            "startedAt": float(record.get("startedAt") or now),
            "finishedAt": float(record.get("finishedAt") or (now if record.get("status") in ("complete", "error", "aborted", "denied") else 0.0)),
            "at": float(record.get("at") or now),
        }
        with self._tools_lock:
            od = self._run_tools.get(r_id)
            if od is None:
                od = OrderedDict()
                self._run_tools[r_id] = od
            prev = od.get(t_key)
            if prev is not None:
                merged = dict(prev)
                for k, v in clean_rec.items():
                    if k == "startedAt" and prev.get("startedAt"):
                        continue
                    if v or k in ("status", "durationSec", "finishedAt"):
                        merged[k] = v
                od[t_key] = merged
            else:
                if len(od) >= _MAX_TOOLS_PER_RUN:
                    od.popitem(last=False)
                od[t_key] = clean_rec
            if rid:
                self._run_room_map[r_id] = rid
            self._dirty_runs.setdefault(r_id, now)
            self._dirty_ver[r_id] = int(self._dirty_ver.get(r_id) or 0) + 1
        self._wake.set()

    def get_run_tool_calls(self, run_id: str, legacy_list: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        r_id = str(run_id or "").strip()
        if not r_id:
            return list(legacy_list or [])
        merged: OrderedDict[str, dict[str, Any]] = OrderedDict()

        # 1. Legacy list on run object (for older runs)
        for idx, item in enumerate(legacy_list or ()):
            if not isinstance(item, dict):
                continue
            tk = str(item.get("toolKey") or f"legacy:{idx}:{item.get('step') or ''}:{item.get('tool') or ''}")
            merged[tk] = dict(item, toolKey=tk)

        # 2. Persisted run_tools object from SQLite
        try:
            persisted = self.store.get("run_tools", r_id, read_only=True) if hasattr(self.store, "get") else None
            if isinstance(persisted, dict) and isinstance(persisted.get("tools"), list):
                for idx, item in enumerate(persisted["tools"]):
                    if not isinstance(item, dict):
                        continue
                    tk = str(item.get("toolKey") or f"db:{idx}:{item.get('tool') or ''}")
                    merged[tk] = dict(item, toolKey=tk)
        except Exception:
            pass

        # 3. Live in-memory latest state (includes currently running tools)
        with self._tools_lock:
            od = self._run_tools.get(r_id)
            if od:
                for tk, item in od.items():
                    merged[tk] = dict(item)

        return list(merged.values())

    def flush(self, room_id: str | None = None, run_id: str | None = None, timeout: float = 2.5) -> bool:
        """Causal barrier: wait until all previously queued process messages and dirty run_tools are committed."""
        if self._stop.is_set() or not self._worker.is_alive():
            return False
        ev = threading.Event()
        try:
            self._queue.put(("barrier", (ev, str(run_id or ""))), timeout=max(0.2, float(timeout)))
            self._wake.set()
            woke = ev.wait(timeout=max(0.2, float(timeout)))
            return bool(woke and self._last_flush_ok)
        except Exception:
            return False

    def close(self, timeout: float = 1.5) -> None:
        self._stop.set()
        self._wake.set()
        if self._worker.is_alive() and threading.current_thread() is not self._worker:
            self._worker.join(timeout=max(0.1, float(timeout)))

    # ── 内部后台写线程 ───────────────────────────────────────────────────────

    @staticmethod
    def _coalesce_batch(items: list[tuple[str, str, str, dict[str, Any]]]) -> list[tuple[str, str, str, dict[str, Any]]]:
        """Coalesce duplicate thinking/tool updates within a single 50ms micro-batch."""
        out: list[tuple[str, str, str, dict[str, Any]]] = []
        thought_pos: dict[tuple[str, str], int] = {}
        tool_pos: dict[tuple[str, str], int] = {}
        for item in items:
            rid, _sender, _txt, meta = item
            step = str(meta.get("step") or "")
            if step == "thinking" and meta.get("thoughtKey"):
                key = (rid, str(meta["thoughtKey"]))
                if key in thought_pos:
                    out[thought_pos[key]] = item
                    continue
                thought_pos[key] = len(out)
            elif step == "tool" and meta.get("toolKey"):
                key = (rid, str(meta["toolKey"]))
                if key in tool_pos:
                    prev_item = out[tool_pos[key]]
                    prev_st = str(prev_item[3].get("toolStatus") or "")
                    cur_st = str(meta.get("toolStatus") or "")
                    # 同批内 running -> complete/error 合流，避免冗余行
                    if prev_st == "running" or cur_st in ("complete", "error"):
                        out[tool_pos[key]] = item
                        continue
                tool_pos[key] = len(out)
            out.append(item)
        return out

    def _write_message_batch(self, items: list[tuple[str, str, str, dict[str, Any]]]) -> None:
        if not items:
            return
        coalesced = self._coalesce_batch(items)
        if hasattr(self.store, "messages_batch"):
            self.store.messages_batch(coalesced)
        else:
            for rid, sender, txt, meta in coalesced:
                self.store.message(rid, sender, txt, **meta)

    def _flush_dirty_tools(self, force_all: bool = False) -> bool:
        now = time.time()
        to_write: list[tuple[str, str, int, list[dict[str, Any]]]] = []
        with self._tools_lock:
            for r_id, dirty_since in list(self._dirty_runs.items()):
                if not force_all and (now - dirty_since) < _TOOLS_FLUSH_DEBOUNCE_SEC:
                    continue
                od = self._run_tools.get(r_id)
                rid = self._run_room_map.get(r_id, "")
                ver = int(self._dirty_ver.get(r_id) or 0)
                tools_copy = [dict(v) for v in od.values()] if od else []
                to_write.append((r_id, rid, ver, tools_copy))
        all_ok = True
        for r_id, rid, ver, tools_copy in to_write:
            if hasattr(self.store, "save_run_tools"):
                try:
                    self.store.save_run_tools(r_id, rid, tools_copy)
                    with self._tools_lock:
                        if int(self._dirty_ver.get(r_id) or 0) == ver:
                            self._dirty_runs.pop(r_id, None)
                except Exception:
                    all_ok = False
            else:
                with self._tools_lock:
                    if int(self._dirty_ver.get(r_id) or 0) == ver:
                        self._dirty_runs.pop(r_id, None)
        return all_ok

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            if self._queue.empty():
                self._wake.wait(timeout=_BATCH_WINDOW_SEC)
            self._wake.clear()
            batch: list[tuple[str, str, str, dict[str, Any]]] = []
            barriers: list[tuple[threading.Event, str]] = []

            # 收集微批（最多等待 50ms 窗口或凑齐 64 条）
            deadline = time.monotonic() + _BATCH_WINDOW_SEC
            while len(batch) < _BATCH_MAX_ITEMS:
                try:
                    kind, payload = self._queue.get_nowait()
                    if kind == "msg":
                        batch.append(payload)
                    elif kind == "barrier":
                        barriers.append(payload)
                except queue.Empty:
                    if barriers or self._stop.is_set():
                        break
                    rem = deadline - time.monotonic()
                    if rem <= 0 or not batch:
                        break
                    time.sleep(min(0.01, rem))
                    continue

            try:
                if batch:
                    self._write_message_batch(batch)
                flush_ok = self._flush_dirty_tools(force_all=bool(barriers))
                self._last_flush_ok = bool(flush_ok)
            except (sqlite3.ProgrammingError, sqlite3.OperationalError, OSError):
                # 单测 tearDown 提前关闭数据库时静默退出
                self._last_flush_ok = False
            except Exception:
                self._last_flush_ok = False
            finally:
                for ev, _ in barriers:
                    ev.set()

        # 退出前尽量排空剩余队列
        try:
            rem_msgs: list[tuple[str, str, str, dict[str, Any]]] = []
            rem_barriers: list[threading.Event] = []
            while True:
                try:
                    kind, payload = self._queue.get_nowait()
                    if kind == "msg":
                        rem_msgs.append(payload)
                    elif kind == "barrier":
                        rem_barriers.append(payload[0])
                except queue.Empty:
                    break
            if rem_msgs:
                self._write_message_batch(rem_msgs)
            self._flush_dirty_tools(force_all=True)
            for ev in rem_barriers:
                ev.set()
        except Exception:
            pass
