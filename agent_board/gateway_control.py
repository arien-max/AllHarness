"""Pluggable gateway lifecycle controller and HTTP API (/_board/api/gateway/*)."""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from typing import Any, Callable

DEFAULT_BOOT_ID = f"{os.getpid()}-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
DEFAULT_STARTED_AT = time.time()

_LOCK = threading.Lock()
_CONTROLLER: dict[str, Any] | None = None
_RESTARTING_UNTIL: float = 0.0
_RESTART_LOCK_SEC = 15.0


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


def register_controller(
    *,
    mode: str,
    restart_fn: Callable[..., Any],
    status_fn: Callable[[], dict[str, Any]] | None = None,
    boot_id: str | None = None,
    started_at: float | None = None,
    restart_supported: bool = True,
) -> None:
    """Register the active gateway lifecycle controller."""
    with _LOCK:
        global _CONTROLLER, _RESTARTING_UNTIL
        _CONTROLLER = {
            "mode": str(mode or "standalone"),
            "restart_fn": restart_fn,
            "status_fn": status_fn,
            "boot_id": str(boot_id or DEFAULT_BOOT_ID),
            "started_at": float(started_at if started_at is not None else DEFAULT_STARTED_AT),
            "restart_supported": bool(restart_supported),
        }
        _RESTARTING_UNTIL = 0.0


def clear_controller() -> None:
    """Clear the registered controller (intended for tests)."""
    with _LOCK:
        global _CONTROLLER, _RESTARTING_UNTIL
        _CONTROLLER = None
        _RESTARTING_UNTIL = 0.0


def current_boot_id() -> str:
    with _LOCK:
        ctrl = _CONTROLLER
    return str((ctrl or {}).get("boot_id") or DEFAULT_BOOT_ID)


def current_started_at() -> float:
    with _LOCK:
        ctrl = _CONTROLLER
    return float((ctrl or {}).get("started_at") or DEFAULT_STARTED_AT)


def _snapshot_controller() -> tuple[dict[str, Any] | None, bool]:
    with _LOCK:
        ctrl = dict(_CONTROLLER) if _CONTROLLER is not None else None
        restarting = time.time() < _RESTARTING_UNTIL
    return ctrl, restarting


def _read_status_details(ctrl: dict[str, Any] | None) -> dict[str, Any]:
    if not ctrl:
        return {
            "mode": "unmanaged",
            "supervised": False,
            "restartSupported": False,
            "activeDeploy": None,
        }
    mode = str(ctrl.get("mode") or "standalone")
    supervised = mode == "supervisor"
    restart_supported = bool(ctrl.get("restart_supported"))
    active_deploy: dict[str, Any] | None = None
    status_fn = ctrl.get("status_fn")
    if callable(status_fn):
        try:
            extra = status_fn()
            if isinstance(extra, dict):
                if extra.get("mode"):
                    mode = str(extra["mode"])
                if "supervised" in extra:
                    supervised = bool(extra["supervised"])
                if "restartSupported" in extra:
                    restart_supported = bool(extra["restartSupported"])
                if isinstance(extra.get("activeDeploy"), dict):
                    active_deploy = dict(extra["activeDeploy"])
        except Exception:
            pass
    return {
        "mode": mode,
        "supervised": supervised,
        "restartSupported": restart_supported,
        "activeDeploy": active_deploy,
    }


def _count_active_runs(board: Any) -> int:
    try:
        storage = getattr(board, "storage", None)
        if storage is not None and hasattr(storage, "active_runs"):
            return len(storage.active_runs() or [])
    except Exception:
        pass
    return 0


def _active_collaboration(board: Any) -> tuple[int | None, int | None]:
    tasks: int | None = None
    try:
        if board is not None:
            with board.lock:
                tasks = sum(t.get("status") == "active" for t in board.state["tasks"])
    except Exception:
        pass
    try:
        from . import mcp_http
        calls = mcp_http.active_tool_calls()
    except Exception:
        calls = None
    return tasks, calls


def _busy_or_unknown(board: Any) -> bool:
    return any(value is None or value > 0 for value in _active_collaboration(board))


def get_status(board: Any, *, is_local: bool, role: str) -> dict[str, Any]:
    ctrl, restarting = _snapshot_controller()
    details = _read_status_details(ctrl)
    boot_id = str((ctrl or {}).get("boot_id") or DEFAULT_BOOT_ID)
    started_at = float((ctrl or {}).get("started_at") or DEFAULT_STARTED_AT)
    restart_supported = bool(details["restartSupported"])
    can_restart = bool(is_local and role == "operator" and restart_supported)
    active_tasks, active_mcp_calls = _active_collaboration(board)
    return {
        "ok": True,
        "pid": os.getpid(),
        "bootId": boot_id,
        "uptimeSec": round(max(0.0, time.time() - started_at), 2),
        "mode": details["mode"],
        "supervised": details["supervised"],
        "restartSupported": restart_supported,
        "canRestart": can_restart,
        "restarting": restarting,
        "activeRuns": _count_active_runs(board),
        "activeTasks": active_tasks,
        "activeMcpCalls": active_mcp_calls,
        "activeDeploy": details["activeDeploy"],
        "role": role,
        "isLocal": bool(is_local),
    }


def trigger_restart(
    board: Any,
    *,
    is_local: bool,
    role: str,
    actor: str,
    force: bool = False,
    reason: str = "cockpit-ui",
) -> tuple[int, dict[str, Any]]:
    if not is_local or role != "operator":
        return 403, {"ok": False, "error": "重启网关需要本机 operator 权限"}

    ctrl, _ = _snapshot_controller()
    details = _read_status_details(ctrl)
    restart_fn = (ctrl or {}).get("restart_fn")
    if not ctrl or not details["restartSupported"] or not callable(restart_fn):
        return 501, {"ok": False, "error": "当前运行模式暂不支持网页端一键重启"}

    active_deploy = details["activeDeploy"]
    if isinstance(active_deploy, dict) and active_deploy.get("busy") and not force:
        return 409, {
            "ok": False,
            "needForce": True,
            "activeDeploy": active_deploy,
            "error": "当前有部署任务正在执行，确认强制重启请勾选继续",
        }

    active_tasks, active_mcp_calls = _active_collaboration(board)
    if (active_tasks is None or active_mcp_calls is None or active_tasks or active_mcp_calls) and not force:
        return 409, {
            "ok": False,
            "needForce": True,
            "activeTasks": active_tasks,
            "activeMcpCalls": active_mcp_calls,
            "error": "当前有协作任务或 MCP 调用正在执行；请等待空闲后重启",
        }

    with _LOCK:
        global _RESTARTING_UNTIL
        now = time.time()
        if now < _RESTARTING_UNTIL:
            return 409, {
                "ok": False,
                "restarting": True,
                "error": "网关正在重启中，请稍候",
            }
        _RESTARTING_UNTIL = now + _RESTART_LOCK_SEC

    boot_id = str(ctrl.get("boot_id") or DEFAULT_BOOT_ID)
    mode = details["mode"]

    if board is not None and hasattr(board, "notify_change"):
        try:
            board.notify_change(
                "gateway_restart",
                actor=actor,
                payload={
                    "mode": mode,
                    "pid": os.getpid(),
                    "bootId": boot_id,
                    "force": bool(force),
                    "reason": reason,
                },
            )
        except Exception:
            pass

    try:
        from . import api as board_api
        board_api._security("gateway.restart", actor)
    except Exception:
        pass

    def _delayed_restart() -> None:
        global _RESTARTING_UNTIL
        # Let the HTTP 200 response flush to the browser before the gateway stops.
        time.sleep(0.25)
        try:
            if not force and _busy_or_unknown(board):
                with _LOCK:
                    _RESTARTING_UNTIL = 0.0
                print("[gateway] restart cancelled: collaboration became active", flush=True)
                return
            restart_fn(reason=reason, force=bool(force))
        except Exception as exc:
            with _LOCK:
                _RESTARTING_UNTIL = 0.0
            print(f"[gateway] restart failed: {type(exc).__name__}: {exc}", flush=True)

    threading.Thread(target=_delayed_restart, name="GatewayRestartTrigger", daemon=True).start()
    return 200, {
        "ok": True,
        "restarting": True,
        "oldPid": os.getpid(),
        "oldBootId": boot_id,
        "mode": mode,
    }


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    del query
    role = str((auth or {}).get("role") or "")
    method = method.upper()

    if route == "/_board/api/gateway/status":
        if method not in ("GET", "HEAD"):
            return _json(405, {"ok": False, "error": "不支持的请求方法"})
        return _json(200, get_status(board, is_local=is_local, role=role))

    if route == "/_board/api/gateway/restart":
        if method != "POST":
            return _json(405, {"ok": False, "error": "不支持的请求方法"})
        payload = _parse_json(body)
        actor = str(payload.get("actor") or payload.get("agent") or "operator").strip()[:80] or "operator"
        force = bool(payload.get("force"))
        reason = str(payload.get("reason") or "cockpit-ui").strip()[:80] or "cockpit-ui"
        status_code, data = trigger_restart(
            board,
            is_local=is_local,
            role=role,
            actor=actor,
            force=force,
            reason=reason,
        )
        return _json(status_code, data)

    return _json(404, {"ok": False, "error": "unknown gateway endpoint"})
