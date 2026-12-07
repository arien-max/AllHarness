"""多Agent协作租约与续租状态机：自动续租、手动续租、防 PauseRun 吞状态与孤儿态自愈。"""
from __future__ import annotations

import math
import threading
import time
from typing import Any

DEFAULT_TIMEOUT_SEC = 900
MIN_TIMEOUT_SEC = 60
MAX_ROOM_TIMEOUT_SEC = 3600
MAX_RUN_TIMEOUT_CAP_SEC = 14400

DEFAULT_AUTO_EXTEND_SEC = 300
MAX_AUTO_EXTEND_SEC = 1800
DEFAULT_MAX_AUTO_EXTENDS = 4
MAX_AUTO_EXTENDS = 12

DEFAULT_MANUAL_EXTEND_SEC = 900
MIN_MANUAL_EXTEND_SEC = 60
MAX_MANUAL_EXTEND_SEC = 3600


def _bounded_int(value: Any, low: int, high: int, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError("数值无效")
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("数值无效") from exc
    if allow_zero and num == 0:
        return 0
    if not low <= num <= high:
        hint = f"0 或 {low}–{high}" if allow_zero else f"{low}–{high}"
        raise ValueError(f"数值必须在 {hint} 之间")
    return num


def format_lease_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec >= 60 and sec % 60 == 0:
        return f"{sec // 60}m"
    if sec >= 60:
        return f"{sec // 60}m{sec % 60}s"
    return f"{sec}s"


def parse_lease_config(payload: dict[str, Any]) -> dict[str, int]:
    raw_sec = payload.get("autoExtendSec", DEFAULT_AUTO_EXTEND_SEC)
    raw_max = payload.get("maxAutoExtends", DEFAULT_MAX_AUTO_EXTENDS)
    return {
        "autoExtendSec": _bounded_int(raw_sec, 60, MAX_AUTO_EXTEND_SEC, allow_zero=True),
        "maxAutoExtends": _bounded_int(raw_max, 0, MAX_AUTO_EXTENDS),
    }


def lease_snapshot(run: dict[str, Any]) -> dict[str, Any]:
    room = run.get("room") or {}
    timeout_sec = max(MIN_TIMEOUT_SEC, int(room.get("timeoutSec") or DEFAULT_TIMEOUT_SEC))
    auto_sec = int(room.get("autoExtendSec") if room.get("autoExtendSec") is not None else DEFAULT_AUTO_EXTEND_SEC)
    max_auto = int(room.get("maxAutoExtends") if room.get("maxAutoExtends") is not None else DEFAULT_MAX_AUTO_EXTENDS)
    from .collaboration_horizon import LONG_HORIZON_MAX_AUTO_EXTENDS, is_long_horizon_run
    long_h = is_long_horizon_run(run)
    if max_auto > 0:
        if long_h:
            max_auto = max(max_auto, LONG_HORIZON_MAX_AUTO_EXTENDS)
        elif int(run.get("repairRound") or 0) >= 1 or len(run.get("tasks") or []) >= 3:
            max_auto = max(max_auto, 6)
        elif max_auto == 1 and auto_sec == DEFAULT_AUTO_EXTEND_SEC:
            # 历史已落盘群聊曾默认持久化 maxAutoExtends=1（+5m 即硬断）；对正常推进的多阶段任务自动平滑升级至弹性默认配额
            max_auto = DEFAULT_MAX_AUTO_EXTENDS
    return {
        "timeoutSec": timeout_sec,
        "activeSeconds": float(run.get("activeSeconds") or 0),
        "autoExtendSec": max(0, auto_sec),
        "maxAutoExtends": max(0, max_auto),
        "autoExtendCount": int(run.get("autoExtendCount") or 0),
        "manualExtendCount": int(run.get("manualExtendCount") or 0),
        "capSec": MAX_RUN_TIMEOUT_CAP_SEC,
        "longHorizon": long_h,
    }


def sync_lease_fields(src: dict[str, Any] | None, dst: dict[str, Any] | None) -> bool:
    """将 src 上更高的租约预算、续租计数和记录单调合并到 dst，避免并发覆盖。"""
    if not src or not dst or src is dst:
        return False
    changed = False
    src_to = int((src.get("room") or {}).get("timeoutSec") or 0)
    dst_to = int((dst.get("room") or {}).get("timeoutSec") or 0)
    if src_to > dst_to:
        dst.setdefault("room", {})["timeoutSec"] = src_to
        changed = True
    for count_key in ("manualExtendCount", "autoExtendCount"):
        src_cnt = int(src.get(count_key) or 0)
        dst_cnt = int(dst.get(count_key) or 0)
        if src_cnt > dst_cnt:
            dst[count_key] = src_cnt
            changed = True
    src_exts = src.get("leaseExtensions") or []
    dst_exts = dst.get("leaseExtensions") or []
    if len(src_exts) > len(dst_exts):
        dst["leaseExtensions"] = list(src_exts)
        changed = True
    return changed


def timeout_error_message(run: dict[str, Any]) -> str:
    if run.get("contextAttachments"):
        return "本次执行因引用上下文体积超出时限中断，可点击「续租并继续」追加时间预算，或缩减引用后重发"
    return "任务总执行时间预算耗尽；可点击「续租并继续」追加时间预算后恢复"


def apply_manual_extension(
    run: dict[str, Any],
    store: Any,
    *,
    extend_sec: Any = None,
    note: str = "",
) -> tuple[int, int]:
    raw_ext = DEFAULT_MANUAL_EXTEND_SEC if extend_sec is None else extend_sec
    req_sec = _bounded_int(raw_ext, MIN_MANUAL_EXTEND_SEC, MAX_MANUAL_EXTEND_SEC)
    room = run.setdefault("room", {})
    cur_timeout = int(room.get("timeoutSec") or DEFAULT_TIMEOUT_SEC)
    active_sec = float(run.get("activeSeconds") or 0)
    base_timeout = max(cur_timeout, math.ceil(active_sec))
    new_timeout = min(MAX_RUN_TIMEOUT_CAP_SEC, base_timeout + req_sec)
    added = new_timeout - cur_timeout
    if new_timeout <= active_sec or added <= 0:
        raise ValueError("已达到单任务最高执行时长上限（4 小时），建议拆分任务后重发")
    room["timeoutSec"] = new_timeout
    run["manualExtendCount"] = int(run.get("manualExtendCount") or 0) + 1
    run.setdefault("leaseExtensions", []).append({
        "kind": "manual",
        "addedSec": added,
        "newTimeoutSec": new_timeout,
        "at": time.time(),
        "calls": len(run.get("calls") or {}),
    })
    suffix = f"（{note}）" if note else ""
    store.message(
        run["roomId"],
        "system",
        f"已手动续租 +{format_lease_duration(added)}（当前总预算 {format_lease_duration(new_timeout)}）{suffix}",
        runId=run["id"],
        step="lease",
    )
    return added, new_timeout


def heal_orphan_run(service: Any, run_id: str, *, grace_sec: float = 0.0) -> dict[str, Any] | None:
    from .collaboration_recovery import scrub_abandoned_inflight

    with service.lock:
        run = service.store.get("run", run_id)
        active_th = service.workers.get(run_id)
        if not run or run.get("status") not in ("queued", "running") or (active_th is not None and active_th.is_alive()):
            return run
        if grace_sec > 0 and run.get("status") == "queued":
            ref_ts = float(run.get("updatedAt") or run.get("turnStartedAt") or run.get("createdAt") or 0)
            if time.time() - ref_ts < grace_sec:
                return run
        scrub_abandoned_inflight(run, preserve_unknown_inflight=False, clear_warm_chats=True)
        run.update(
            status="interrupted",
            error="后台执行线程已退出，可点击「续租并继续」恢复执行",
            errorKind="orphan_worker",
            pendingApproval=None,
        )
        return service.store.save("run", run)


def handle_control_lease(
    service: Any,
    run: dict[str, Any],
    action: str,
    payload: dict[str, Any],
    conflict_cls: type[Exception],
) -> tuple[dict[str, Any], str, bool, dict[str, Any] | None]:
    """处理孤儿态自愈、action=extend 在线/离线续租与 resume 前的预算检查。"""
    if run.get("status") in ("queued", "running") and run["id"] not in service.workers:
        run = heal_orphan_run(service, run["id"], grace_sec=0.0) or run
    if action == "extend":
        if run["status"] in ("completed", "cancelled", "rejected"):
            raise conflict_cls("已结束的任务不能续租")
        apply_manual_extension(run, service.store, extend_sec=payload.get("extendTimeoutSec"))
        run = service.store.save("run", run)
        if run["id"] in service.workers:
            tr = service.trackers.get(run["id"])
            if tr:
                tr.reschedule(run)
            return run, action, True, run
        if run["status"] not in ("failed", "interrupted") or payload.get("autoResume") is False:
            return run, action, True, run
        return run, "resume", True, None
    return run, action, False, None


def finalize_pause_run(service: Any, run_id: str, tracker: LeaseTracker | None) -> None:
    with service.lock:
        current = service.store.get("run", run_id)
        if not current:
            return
        if current.get("status") == "awaiting_approval":
            current["resumeFromCheckpoint"] = True
            service.store.save("run", current)
            return
        if current.get("status") not in ("queued", "running"):
            return
        if getattr(service, "_shutting_down", False):
            current.update(
                status="interrupted",
                errorKind="gateway_restart",
                interruptedByRestart=True,
                pendingApproval=None,
                resumeFromCheckpoint=True,
                error="网关正在重启，启动完成后将自动从断点恢复（或点击继续）",
            )
            service.store.save("run", current)
            return
        if tracker and tracker.timed_out:
            err_msg = timeout_error_message(current)
            current.update(
                status="failed",
                error=err_msg,
                errorKind="context_timeout" if current.get("contextAttachments") else "timeout",
                pendingApproval=None,
                resumeFromCheckpoint=True,
            )
            service.store.save("run", current)
            service.store.message(current["roomId"], "system", err_msg, runId=run_id, step="error")
            return
        current.update(
            status="interrupted",
            error="任务执行已暂停，可点击继续恢复",
            pendingApproval=None,
            resumeFromCheckpoint=True,
        )
        service.store.save("run", current)


class LeaseTracker:
    """单次 worker 运行的动态租约计时器：有进展自动顺延，支持运行中热续租。"""

    def __init__(self, service: Any, run: dict[str, Any], stop: threading.Event, started: float):
        self.service = service
        self.run_id = run["id"]
        self.run = run
        self.stop = stop
        self.started = started
        self.timed_out = False
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._timer_gen = 0
        self._closed = False
        self._window_calls = len(run.get("calls") or {})
        self._window_activity = 0
        self._intra_step_extends = 0

    def note_activity(self, delta: int = 1, calls_count: int | None = None) -> None:
        with self._lock:
            self._window_activity += max(1, int(delta or 1))
            if calls_count is not None and calls_count > self._window_calls:
                self._window_activity += calls_count - self._window_calls

    def _sync_budget(self, target: dict[str, Any]) -> None:
        sync_lease_fields(self.run, target)

    def remaining_sec(self, run: dict[str, Any] | None = None) -> float:
        target = run if run is not None else self.run
        self._sync_budget(target)
        timeout_sec = float((target.get("room") or {}).get("timeoutSec") or DEFAULT_TIMEOUT_SEC)
        active_sec = float(target.get("activeSeconds") or 0)
        return timeout_sec - (active_sec + (time.monotonic() - self.started))

    def start(self) -> None:
        self.reschedule(self.run)

    def cancel(self) -> None:
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def reschedule(self, run: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            if run is not None and run is not self.run:
                sync_lease_fields(run, self.run)
            if self._timer is not None:
                self._timer.cancel()
            self._timer_gen += 1
            gen = self._timer_gen
            delay = max(0.01, self.remaining_sec(self.run))
            timer = threading.Timer(delay, lambda g=gen: self._on_timer(g))
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _on_timer(self, gen: int | None = None) -> None:
        with self._lock:
            if self._closed or (gen is not None and gen != self._timer_gen):
                return
        if self.stop.is_set():
            return
        try:
            if self.try_auto_extend(self.run):
                return
            if self.remaining_sec(self.run) > 0.5:
                self.reschedule(self.run)
                return
        except Exception:
            pass
        with self._lock:
            if self._closed or (gen is not None and gen != self._timer_gen):
                return
        if self.remaining_sec(self.run) > 0.5:
            self.reschedule(self.run)
            return
        self.timed_out = True
        self.stop.set()

    def try_auto_extend(self, run: dict[str, Any] | None = None) -> bool:
        with self.service.lock:
            target = run if run is not None else self.run
            current = self.service.store.get("run", self.run_id)
            if current and current.get("status") == "cancelled":
                return False
            if current and sync_lease_fields(current, target):
                if target is not self.run:
                    sync_lease_fields(target, self.run)
                if self.remaining_sec(target) > 0.5:
                    self.reschedule(target)
                    return True
            snap = lease_snapshot(target)
            if snap["autoExtendSec"] <= 0 or snap["autoExtendCount"] >= snap["maxAutoExtends"]:
                return False
            calls_now = len(target.get("calls") or {})
            with self._lock:
                step_progressed = calls_now > self._window_calls
                activity_only = (not step_progressed) and (self._window_activity > 0)
                if step_progressed:
                    self._intra_step_extends = 0
                    progressed = True
                elif activity_only and self._intra_step_extends < (5 if snap.get("longHorizon") else 3):
                    self._intra_step_extends += 1
                    progressed = True
                else:
                    progressed = False
            if not progressed:
                return False
            cur_timeout = snap["timeoutSec"]
            active_sec = float(target.get("activeSeconds") or 0)
            base_timeout = cur_timeout if cur_timeout + snap["autoExtendSec"] > active_sec else max(cur_timeout, math.ceil(active_sec))
            new_timeout = min(MAX_RUN_TIMEOUT_CAP_SEC, base_timeout + snap["autoExtendSec"])
            added = new_timeout - cur_timeout
            if added <= 0:
                return False
            target.setdefault("room", {})["timeoutSec"] = new_timeout
            target["autoExtendCount"] = snap["autoExtendCount"] + 1
            target.setdefault("leaseExtensions", []).append({
                "kind": "auto",
                "addedSec": added,
                "newTimeoutSec": new_timeout,
                "at": time.time(),
                "calls": calls_now,
            })
            if target is not self.run:
                sync_lease_fields(target, self.run)
            if current is not None:
                sync_lease_fields(target, current)
            self.service.store.save("run", current if current is not None else target)
            with self._lock:
                self._window_calls = calls_now
                self._window_activity = 0
            self.service.store.message(
                target["roomId"],
                "system",
                f"执行进展正常，已自动续租 +{format_lease_duration(added)}（{target['autoExtendCount']}/{snap['maxAutoExtends']}，当前总预算 {format_lease_duration(new_timeout)}）",
                runId=self.run_id,
                step="lease",
            )
            self.reschedule(target)
            return True

    def check(self, run: dict[str, Any]) -> str | None:
        if self.remaining_sec(run) <= 0:
            if not self.try_auto_extend(run) and self.remaining_sec(run) <= 0:
                self.timed_out = True
                run["errorKind"] = "context_timeout" if run.get("contextAttachments") else "timeout"
                raise ValueError(timeout_error_message(run))
        if self.stop.is_set():
            if self.timed_out:
                run["errorKind"] = "context_timeout" if run.get("contextAttachments") else "timeout"
                raise ValueError(timeout_error_message(run))
            return "pause"
        return None
