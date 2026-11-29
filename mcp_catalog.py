"""Tool, resource, and prompt catalog for ScopeBaton Gateway MCP."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlencode

from . import api as board_api

ALL_TOOLSETS = ("core", "board", "workflow", "runs", "chat", "context", "worktrees", "deploy")
LITE_TOOLSETS = ("core", "board", "workflow")

R = frozenset({"operator", "viewer", "project"})
P = frozenset({"operator", "project"})
W = frozenset({"operator"})

MAX_RESULT_CHARS = 100_000
_DEPLOY_LOCK = threading.Lock()
_DEPLOY_JOBS: dict[str, dict[str, Any]] = {}
_DEPLOY_ORDER: list[str] = []

_API_CALL_BLOCKLIST = frozenset({
    "/_board/api/unlock",
    "/_board/api/logout",
    "/_board/api/auth/password",
    "/_deploy/api/force",
    "/_deploy/api/request",
    "/_deploy/api/publish",
})

_CLIENT_METADATA_ROUTES = frozenset({
    "/_board/api/claim",
    "/_board/api/acquire",
    "/_board/api/take",
    "/_board/api/hello",
})

_SUBSCRIPTION_URIS = frozenset({
    "scopebaton://gateway/overview",
    "scopebaton://board/summary",
    "scopebaton://board/locks",
})


def _ann(*, read_only: bool = False, destructive: bool = False, idempotent: bool = False, open_world: bool = False) -> dict[str, Any]:
    return {
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


def _schema(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _str(desc: str = "", *, min_len: int = 0, max_len: int = 4000, enum: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "string"}
    if desc:
        out["description"] = desc
    if min_len > 0:
        out["minLength"] = min_len
    if max_len:
        out["maxLength"] = max_len
    if enum is not None:
        out["enum"] = enum
    return out


def _int(desc: str = "", *, minimum: int | None = None, maximum: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "integer"}
    if desc:
        out["description"] = desc
    if minimum is not None:
        out["minimum"] = minimum
    if maximum is not None:
        out["maximum"] = maximum
    return out


def _bool(desc: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"type": "boolean"}
    if desc:
        out["description"] = desc
    return out


def _arr(items: dict[str, Any], desc: str = "", *, min_items: int = 0, max_items: int = 400) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "array", "items": items, "minItems": min_items, "maxItems": max_items}
    if desc:
        out["description"] = desc
    return out


def validate_schema(value: Any, schema: dict[str, Any], path: str = "$") -> str | None:
    """Validate arguments against a JSON Schema subset used by MCP tools."""
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return f"{path}: expected object"
        props = schema.get("properties") or {}
        req = schema.get("required") or []
        for k in req:
            if k not in value:
                return f"{path}.{k}: missing required property"
        if schema.get("additionalProperties") is False:
            extra = set(value.keys()) - set(props.keys())
            if extra:
                return f"{path}: unexpected properties {sorted(extra)}"
        for k, v in value.items():
            if k in props:
                err = validate_schema(v, props[k], f"{path}.{k}")
                if err:
                    return err
        return None
    if kind == "string":
        if not isinstance(value, str):
            return f"{path}: expected string"
        if "minLength" in schema and len(value) < schema["minLength"]:
            return f"{path}: length < {schema['minLength']}"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return f"{path}: length > {schema['maxLength']}"
        if "enum" in schema and value not in schema["enum"]:
            return f"{path}: must be one of {schema['enum']}"
        return None
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{path}: expected integer"
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: value < {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: value > {schema['maximum']}"
        return None
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{path}: expected number"
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: value < {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: value > {schema['maximum']}"
        return None
    if kind == "boolean":
        if not isinstance(value, bool):
            return f"{path}: expected boolean"
        return None
    if kind == "array":
        if not isinstance(value, list):
            return f"{path}: expected array"
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path}: items < {schema['minItems']}"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path}: items > {schema['maxItems']}"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                err = validate_schema(item, item_schema, f"{path}[{idx}]")
                if err:
                    return err
        return None
    return None


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    toolset: str
    description: str
    schema: dict[str, Any]
    roles: frozenset[str]
    annotations: dict[str, Any]
    exec: tuple[Any, ...]


# Complete catalog of gateway HTTP routes exposed via gateway_api_catalog.
ROUTES: list[tuple[str, str, str, str]] = [
    ("GET", "/_board/api/summary", "R", "Board-wide summary"),
    ("GET", "/_board/api/brief", "R", "Compact board status"),
    ("GET", "/_board/api/board", "R", "Full board state"),
    ("GET", "/_board/api/cockpit", "R", "Cockpit snapshot (supports since_rev)"),
    ("GET", "/_board/api/tasks", "R", "Paginated tasks list"),
    ("GET", "/_board/api/task", "R", "Single task detail"),
    ("GET", "/_board/api/locks", "R", "Active locks & queue"),
    ("GET", "/_board/api/metrics", "R", "Board metrics"),
    ("GET", "/_board/api/events/recent", "R", "Recent board events"),
    ("GET", "/_board/api/events/query", "R", "Query board events"),
    ("GET", "/_board/api/harnesses", "R", "Available harnesses"),
    ("GET", "/_board/api/harnesses/matrix", "R", "Harness capability matrix"),
    ("GET", "/_board/api/recovery", "R", "Execution recovery report"),
    ("GET", "/_board/api/tasks/verifications", "R", "Task verification records"),
    ("GET", "/_board/api/tasks/workflow", "R", "Task 3-stage workflow state"),
    ("GET", "/_board/api/projects/join", "R", "Project tasks and shared context"),
    ("GET", "/_board/api/projects", "R", "Registered projects"),
    ("GET", "/_board/api/shared/context", "R", "Shared skills & MCP errors"),
    ("GET", "/_board/api/skills/local", "R", "Local skills list"),
    ("GET", "/_board/api/skills/detail", "R", "Skill detail & SKILL.md"),
    ("GET", "/_board/api/mcp-errors", "R", "Recorded MCP errors"),
    ("GET", "/_board/api/runs", "R", "Harness runs list"),
    ("GET", "/_board/api/runs/detail", "R", "Run detail"),
    ("GET", "/_board/api/runs/log", "R", "Run log slice"),
    ("GET", "/_board/api/worktrees", "W", "Git worktrees list"),
    ("GET", "/_board/api/worktrees/diff", "W", "Worktree git diff"),
    ("GET", "/_board/api/chat/list", "W", "ACP chat sessions"),
    ("GET", "/_board/api/chat/detail", "W", "ACP chat messages"),
    ("GET", "/_board/api/chat/diff", "W", "ACP chat workspace diff"),
    ("GET", "/_board/api/chat/sources", "W", "Handoff source sessions"),
    ("GET", "/_board/api/chat/source-detail", "W", "Handoff source messages"),
    ("GET", "/_board/api/context/index", "W", "Cross-harness context index"),
    ("GET", "/_board/api/context/full", "W", "Full context by sourceKey"),
    ("GET", "/_board/api/storage/stats", "R", "SQLite storage stats"),
    ("GET", "/_board/api/fs/browse", "W", "Browse local directories"),
    ("GET", "/_board/api/auth/status", "W", "Auth configuration status"),
    ("POST", "/_board/api/hello", "P", "Register agent presence"),
    ("POST", "/_board/api/rename", "W", "Rename agent"),
    ("POST", "/_board/api/check", "P", "Check scope conflicts"),
    ("POST", "/_board/api/claim", "P", "Claim task scope"),
    ("POST", "/_board/api/acquire", "P", "Acquire exclusive lock"),
    ("POST", "/_board/api/take", "P", "Take over task"),
    ("POST", "/_board/api/wait", "P", "Wait for lock"),
    ("POST", "/_board/api/release", "P", "Release task & lock"),
    ("POST", "/_board/api/beat", "P", "Renew task TTL heartbeat"),
    ("POST", "/_board/api/close", "P", "Close task"),
    ("POST", "/_board/api/close_all", "W", "Close all tasks for agent"),
    ("POST", "/_board/api/assign", "W", "Assign task to another agent"),
    ("POST", "/_board/api/say", "P", "Post comment on task"),
    ("POST", "/_board/api/inbox", "P", "Read agent inbox"),
    ("POST", "/_board/api/reap", "W", "Reap expired tasks"),
    ("POST", "/_board/api/tasks/handoff", "P", "Hand off task with evidence"),
    ("POST", "/_board/api/tasks/verify", "P", "Record task verification"),
    ("POST", "/_board/api/tasks/workflow", "P", "Advance workflow stage"),
    ("POST", "/_board/api/executions/begin", "P", "Begin fenced execution"),
    ("POST", "/_board/api/executions/commit", "P", "Commit fenced execution"),
    ("POST", "/_board/api/runs/launch", "W", "Launch harness run"),
    ("POST", "/_board/api/runs/cancel", "W", "Cancel running harness"),
    ("POST", "/_board/api/harnesses/probe", "W", "Re-probe local harnesses"),
    ("POST", "/_board/api/harnesses/config", "W", "Configure harness defaults"),
    ("POST", "/_board/api/chat/open", "W", "Open ACP chat session"),
    ("POST", "/_board/api/chat/send", "W", "Send ACP chat message"),
    ("POST", "/_board/api/chat/cancel", "W", "Cancel ACP chat turn"),
    ("POST", "/_board/api/chat/close", "W", "Close ACP chat session"),
    ("POST", "/_board/api/chat/permission", "W", "Resolve ACP permission"),
    ("POST", "/_board/api/chat/config", "W", "Update ACP chat config"),
    ("POST", "/_board/api/chat/update", "W", "Update ACP chat metadata"),
    ("POST", "/_board/api/chat/fork", "W", "Fork ACP chat session"),
    ("POST", "/_board/api/projects/import", "W", "Import project directory"),
    ("POST", "/_board/api/projects/inject", "W", "Inject gateway rules"),
    ("POST", "/_board/api/skills/share", "W", "Toggle skill sharing"),
    ("POST", "/_board/api/skills/share/bulk", "W", "Bulk toggle skill sharing"),
    ("POST", "/_board/api/mcp-errors/report", "P", "Report MCP error"),
    ("POST", "/_board/api/mcp-errors/share", "W", "Share MCP error solution"),
    ("POST", "/_board/api/worktrees/create", "W", "Create git worktree"),
    ("POST", "/_board/api/worktrees/adopt", "W", "Adopt existing worktree"),
    ("POST", "/_board/api/worktrees/integrate", "W", "Integrate worktree"),
    ("POST", "/_board/api/worktrees/remove", "W", "Remove worktree"),
    ("GET", "/_deploy/api/status", "W", "Deploy queue status"),
    ("GET", "/_deploy/api/guide", "W", "Deploy next-step guide"),
    ("GET", "/_deploy/api/history", "W", "Deploy request history"),
    ("GET", "/_deploy/api/job", "W", "Deploy request status by id"),
    ("GET", "/_deploy/api/metrics", "W", "Deploy queue metrics"),
    ("POST", "/_deploy/api/verify", "W", "Submit deploy verification"),
    ("POST", "/_deploy/api/cancel", "W", "Cancel queued deploy"),
]


def _call_board(method: str, path: str, params: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    full_path = path
    body = b""
    if method in ("GET", "HEAD"):
        query_items: list[tuple[str, str]] = []
        for k, v in params.items():
            if v is None:
                continue
            if isinstance(v, bool):
                query_items.append((k, "1" if v else "0"))
            else:
                query_items.append((k, str(v)))
        if query_items:
            full_path = f"{path}?{urlencode(query_items)}"
    else:
        payload = dict(params)
        if not payload.get("agent"):
            payload["agent"] = ctx.agent
        if path in _CLIENT_METADATA_ROUTES and "client" not in payload:
            payload["client"] = {"harness": ctx.client_name or "mcp", "label": "mcp"}
        if path == "/_board/api/tasks/verify":
            # MCP callers never run host shell checks; enforce self_reported provenance.
            payload["mode"] = "self_reported"
        if path == "/_board/api/runs/launch" and "openClient" not in payload:
            payload["openClient"] = False
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    status, _hdrs, raw = board_api.dispatch(
        method, full_path, ctx.internal_headers, body, ctx.is_local, ctx.board
    )
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else {"ok": status < 400}
    except Exception:
        obj = {"ok": False, "error": "Invalid JSON from board", "status": status}
    if not isinstance(obj, dict):
        obj = {"ok": status < 400, "data": obj}
    is_err = status >= 400 or obj.get("ok") is False
    return obj, is_err


def _call_deploy(method: str, path: str, params: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    if ctx.deploy_dispatch is None or ctx.queue is None:
        return {"ok": False, "error": "Deploy queue is not attached in this context"}, True
    full_path = path
    body = b""
    if method in ("GET", "HEAD"):
        query_items = [(k, "1" if isinstance(v, bool) and v else ("0" if isinstance(v, bool) else str(v)))
                       for k, v in params.items() if v is not None]
        if query_items:
            full_path = f"{path}?{urlencode(query_items)}"
    else:
        payload = dict(params)
        if not payload.get("agent"):
            payload["agent"] = ctx.agent
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    status, _hdrs, raw = ctx.deploy_dispatch(
        method, full_path, ctx.internal_headers, body, ctx.is_local, ctx.queue
    )
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else {"ok": status < 400}
    except Exception:
        obj = {"ok": False, "error": "Invalid JSON from deploy queue", "status": status}
    if not isinstance(obj, dict):
        obj = {"ok": status < 400, "data": obj}
    is_err = status >= 400 or obj.get("ok") is False
    return obj, is_err


def _exec_gateway_overview(_args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    brief_obj, is_err = _call_board("GET", "/_board/api/brief", {}, ctx)
    deploy_summary: dict[str, Any] = {"available": False}
    if ctx.queue is not None:
        try:
            st = ctx.queue.status(full=False)
            deploy_summary = {
                "available": True,
                "busy": bool(st.get("busy")),
                "current": st.get("current"),
                "queued": len(st.get("queued") or []),
            }
        except Exception:
            pass
    overview = {
        "ok": not is_err,
        "role": ctx.role,
        "agent": ctx.agent,
        "isLocal": ctx.is_local,
        "endpoints": {
            "streamableHttp": "/_board/mcp",
            "legacySse": "/_board/mcp/sse",
            "manifest": "/_board/mcp/manifest",
        },
        "enabledToolsets": sorted(ctx.toolsets),
        "readonly": ctx.readonly,
        "board": brief_obj,
        "deploy": deploy_summary,
    }
    return overview, is_err


def _exec_gateway_api_catalog(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    q = str(args.get("q") or "").strip().lower()
    items = []
    for method, path, role_code, desc in ROUTES:
        if ctx.role == "viewer" and role_code != "R":
            continue
        if ctx.role == "project" and role_code == "W":
            continue
        if q and q not in path.lower() and q not in desc.lower() and q not in method.lower():
            continue
        items.append({"method": method, "path": path, "roles": role_code, "description": desc})
    return {"ok": True, "total": len(items), "routes": items}, False


def _exec_gateway_api_call(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    method = str(args.get("method") or "GET").upper()
    path = str(args.get("path") or "").strip()
    if ".." in path or not (path.startswith("/_board/api/") or path.startswith("/_deploy/api/")):
        return {"ok": False, "error": "path must start with /_board/api/ or /_deploy/api/ without '..'"}, True
    clean_path = path.split("?", 1)[0].rstrip("/")
    if clean_path in _API_CALL_BLOCKLIST:
        hint = " Use deploy_request tool instead." if clean_path == "/_deploy/api/request" else ""
        return {"ok": False, "error": f"Route {clean_path} is blocked via gateway_api_call.{hint}"}, True
    if method != "GET" and ctx.role != "operator":
        return {"ok": False, "error": "Non-GET gateway_api_call requires operator role"}, True
    query = args.get("query") or {}
    body = args.get("body") or {}
    params = query if method == "GET" else body
    if clean_path.startswith("/_deploy/api/"):
        return _call_deploy(method, clean_path, params, ctx)
    return _call_board(method, clean_path, params, ctx)


def _exec_gateway_toolsets(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    enable = args.get("enable") or []
    disable = args.get("disable") or []
    if ctx.session is None:
        return {"ok": False, "error": "gateway_toolsets requires an active MCP session"}, True
    current = set(ctx.session.toolsets)
    for item in enable:
        if item in ALL_TOOLSETS:
            current.add(item)
    for item in disable:
        current.discard(item)
    if not current:
        current.add("core")
    ctx.session.toolsets = current
    ctx.toolsets = current
    ctx.notify("notifications/tools/list_changed", {})
    return {"ok": True, "enabledToolsets": sorted(current)}, False


def _exec_deploy_request(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    if not ctx.is_local or ctx.role != "operator":
        return {"ok": False, "error": "deploy_request requires local operator authority"}, True
    repo_root = Path(getattr(ctx.board, "repo_root", ".")).resolve()
    deployq_path = repo_root / "tools" / "deployq.py"
    if not deployq_path.is_file():
        return {"ok": False, "error": f"deployq.py not found at {deployq_path}"}, True
    task = str(args.get("task") or "").strip()
    scope = [str(s).strip() for s in (args.get("scope") or []) if str(s).strip()]
    harness = str(args.get("harness") or "").strip()
    if not task or not scope:
        return {"ok": False, "error": "task and scope are required"}, True

    with _DEPLOY_LOCK:
        running = next((j for j in _DEPLOY_JOBS.values() if j["status"] == "running"), None)
        if running:
            return {"ok": False, "error": f"Another deploy_request job ({running['jobId']}) is already running"}, True
        job_id = "dr_" + secrets.token_hex(6)
        job: dict[str, Any] = {
            "jobId": job_id,
            "status": "running",
            "exitCode": None,
            "outputTail": "",
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "finishedAt": "",
        }
        _DEPLOY_JOBS[job_id] = job
        _DEPLOY_ORDER.append(job_id)
        while len(_DEPLOY_ORDER) > 20:
            old_id = _DEPLOY_ORDER.pop(0)
            if old_id != job_id:
                _DEPLOY_JOBS.pop(old_id, None)

    cmd = [
        sys.executable,
        str(deployq_path),
        "request",
        "--task",
        task,
        "--agent",
        ctx.agent,
        "--compact",
        "--no-wait",
        "--scope",
        *scope,
    ]
    if harness:
        cmd.extend(["--harness", harness])

    def _runner() -> None:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
                shell=False,
            )
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            status = "succeeded" if proc.returncode == 0 else "failed"
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            combined = "deployq request timed out after 900s"
            status = "failed"
            exit_code = -1
        except Exception as exc:
            combined = f"deployq invocation failed: {exc}"
            status = "failed"
            exit_code = -1
        with _DEPLOY_LOCK:
            job["status"] = status
            job["exitCode"] = exit_code
            job["outputTail"] = combined[-8000:]
            job["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    threading.Thread(target=_runner, name=f"mcp-deploy-{job_id}", daemon=True).start()
    return {"ok": True, "jobId": job_id, "status": "running"}, False


def _exec_deploy_request_status(args: dict[str, Any], _ctx) -> tuple[dict[str, Any], bool]:
    job_id = str(args.get("jobId") or "").strip()
    with _DEPLOY_LOCK:
        job = _DEPLOY_JOBS.get(job_id)
        if not job:
            return {"ok": False, "error": f"Unknown deploy_request jobId: {job_id}"}, True
        return {"ok": True, **dict(job)}, False


def _build_tools() -> list[Tool]:
    return [
        # ── core ──
        Tool("gateway_overview", "Gateway Overview", "core",
             "Start here. Compact summary of Board, deploy queue, active role, and endpoints.",
             _schema({}), R, _ann(read_only=True, idempotent=True), ("custom", _exec_gateway_overview)),
        Tool("gateway_api_catalog", "Gateway API Catalog", "core",
             "List gateway HTTP routes accessible to current role; filter with q.",
             _schema({"q": _str("Filter substring")}), R, _ann(read_only=True, idempotent=True), ("custom", _exec_gateway_api_catalog)),
        Tool("gateway_api_call", "Gateway API Call", "core",
             "Call a Board or Deploy HTTP route directly when no dedicated tool exists.",
             _schema({
                 "method": _str("HTTP method", enum=["GET", "POST"]),
                 "path": _str("Route starting with /_board/api/ or /_deploy/api/", min_len=12, max_len=200),
                 "query": {"type": "object", "description": "Query params for GET"},
                 "body": {"type": "object", "description": "JSON body for POST"},
             }, "method", "path"),
             R, _ann(destructive=True), ("custom", _exec_gateway_api_call)),
        Tool("gateway_toolsets", "Manage Toolsets", "core",
             "Enable or disable toolsets for the current MCP session.",
             _schema({
                 "enable": _arr(_str(enum=list(ALL_TOOLSETS)), max_items=10),
                 "disable": _arr(_str(enum=list(ALL_TOOLSETS)), max_items=10),
             }),
             R, _ann(idempotent=True), ("custom", _exec_gateway_toolsets)),

        # ── board ──
        Tool("board_summary", "Board Summary", "board",
             "Read Board-wide counts, active tasks, and agent list.",
             _schema({}), R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/summary")),
        Tool("task_list", "List Tasks", "board",
             "Query Board tasks with optional filters and pagination.",
             _schema({
                 "status": _str(max_len=64), "project": _str(max_len=64),
                 "harness": _str(max_len=64), "client": _str(max_len=64),
                 "mode": _str(max_len=32), "q": _str(max_len=160),
                 "sort": _str(max_len=32), "page": _int(minimum=1),
                 "pageSize": _int(minimum=1, maximum=100), "includeClosed": _bool(),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/tasks")),
        Tool("task_get", "Get Task", "board",
             "Get full detail, comments, and history for a task id.",
             _schema({"id": _int(minimum=1)}, "id"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/task")),
        Tool("task_check", "Check Scope Conflicts", "board",
             "Check if files/directories conflict with active Board claims or locks.",
             _schema({
                 "scope": _arr(_str(min_len=1, max_len=400), min_items=1),
                 "intent": _str(enum=["edit", "read"]),
                 "withDirty": _bool(), "exclude": _int(minimum=1), "project": _str(max_len=64),
             }, "scope"),
             P, _ann(read_only=True, idempotent=True), ("board", "POST", "/_board/api/check")),
        Tool("task_claim", "Claim Task Scope", "board",
             "Claim a task title and file scope on the Board before editing.",
             _schema({
                 "title": _str(min_len=1, max_len=160),
                 "scope": _arr(_str(min_len=1, max_len=400), min_items=1),
                 "intent": _str(enum=["edit", "read"]), "kind": _str(max_len=32),
                 "ttlMin": _int(minimum=1, maximum=480), "note": _str(max_len=2000),
                 "acceptance": _arr(_str(max_len=400), max_items=20),
                 "parent": _int(minimum=1), "priority": _int(minimum=0, maximum=100),
                 "project": _str(max_len=64), "worktree": _str(max_len=400),
                 "lane": _str(max_len=64), "force": _bool(), "wait": _bool(),
             }, "title", "scope"),
             P, _ann(), ("board", "POST", "/_board/api/claim")),
        Tool("task_acquire_lock", "Acquire Exclusive Lock", "board",
             "Acquire an exclusive lock or enter the ordered queue.",
             _schema({
                 "title": _str(min_len=1, max_len=160),
                 "scope": _arr(_str(min_len=1, max_len=400), min_items=1),
                 "priority": _int(minimum=0, maximum=100), "ttlMin": _int(minimum=1, maximum=480),
                 "note": _str(max_len=2000), "preempt": _bool(), "project": _str(max_len=64),
             }, "title", "scope"),
             P, _ann(), ("board", "POST", "/_board/api/acquire")),
        Tool("task_take", "Take Over Task", "board",
             "Take over an existing task by id.",
             _schema({
                 "id": _int(minimum=1), "ttlMin": _int(minimum=1, maximum=480),
                 "note": _str(max_len=2000), "force": _bool(), "wait": _bool(),
             }, "id"),
             P, _ann(), ("board", "POST", "/_board/api/take")),
        Tool("task_heartbeat", "Task Heartbeat", "board",
             "Extend TTL lease on an active task.",
             _schema({"id": _int(minimum=1), "ttlMin": _int(minimum=1, maximum=480)}, "id"),
             P, _ann(idempotent=True), ("board", "POST", "/_board/api/beat")),
        Tool("task_release", "Release Task", "board",
             "Mark a task done and release its scope/lock.",
             _schema({"id": _int(minimum=1), "note": _str(max_len=1000)}, "id"),
             P, _ann(idempotent=True), ("board", "POST", "/_board/api/release")),
        Tool("task_close", "Close Task", "board",
             "Close a task with result (done/abandoned/blocked).",
             _schema({
                 "id": _int(minimum=1),
                 "result": _str(enum=["done", "abandoned", "blocked"]),
                 "note": _str(max_len=1000),
             }, "id"),
             P, _ann(destructive=True), ("board", "POST", "/_board/api/close")),
        Tool("task_assign", "Assign Task", "board",
             "Reassign a task to another agent.",
             _schema({"id": _int(minimum=1), "assignee": _str(min_len=1, max_len=64), "note": _str(max_len=1000)}, "id", "assignee"),
             W, _ann(), ("board", "POST", "/_board/api/assign")),
        Tool("task_comment", "Comment on Task", "board",
             "Post a collaboration comment on a Board task.",
             _schema({"id": _int(minimum=1), "text": _str(min_len=1, max_len=2000)}, "id", "text"),
             P, _ann(), ("board", "POST", "/_board/api/say")),
        Tool("inbox_read", "Read Agent Inbox", "board",
             "Read messages addressed to this agent.",
             _schema({"mark": _bool("Mark messages as read")}),
             P, _ann(idempotent=True), ("board", "POST", "/_board/api/inbox")),
        Tool("locks_list", "List Locks", "board",
             "Inspect active exclusive locks and waiting queue.",
             _schema({}), R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/locks")),
        Tool("events_query", "Query Events", "board",
             "Query Board audit events.",
             _schema({
                 "eventType": _str(max_len=64), "taskId": _int(minimum=1),
                 "actor": _str(max_len=64), "q": _str(max_len=160),
                 "page": _int(minimum=1), "pageSize": _int(minimum=1, maximum=100),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/events/query")),
        Tool("board_metrics", "Board Metrics", "board",
             "Read Board performance and conflict metrics.",
             _schema({}), R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/metrics")),

        # ── workflow ──
        Tool("task_handoff", "Hand Off Task", "workflow",
             "Hand off a task to another agent with verification evidence.",
             _schema({
                 "id": _int(minimum=1), "to": _str(min_len=1, max_len=64),
                 "note": _str(max_len=2000),
                 "stage": _str(enum=["implement", "independent_review", "rework", "accepted"]),
                 "findings": _arr(_str(min_len=1, max_len=400), max_items=30),
                 "executionId": _str(max_len=64), "idempotencyKey": _str(max_len=120),
             }, "id", "to"),
             P, _ann(), ("board", "POST", "/_board/api/tasks/handoff")),
        Tool("task_verify", "Record Task Verification", "workflow",
             "Record a self-reported verification check for a task (never runs host shell).",
             _schema({
                 "id": _int(minimum=1), "command": _str(min_len=1, max_len=500),
                 "passed": _bool(), "summary": _str(max_len=1000),
                 "gitHead": _str(max_len=64), "executionId": _str(max_len=64),
             }, "id", "command", "passed"),
             P, _ann(), ("board", "POST", "/_board/api/tasks/verify")),
        Tool("workflow_get", "Get Task Workflow", "workflow",
             "Inspect 3-stage workflow state for a task.",
             _schema({"taskId": _int(minimum=1)}, "taskId"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/tasks/workflow")),
        Tool("workflow_advance", "Advance Workflow", "workflow",
             "Advance task workflow stage (implement -> independent_review -> rework -> accepted).",
             _schema({
                 "id": _int(minimum=1),
                 "stage": _str(enum=["implement", "independent_review", "rework", "accepted"]),
                 "to": _str(max_len=64), "note": _str(max_len=1000),
                 "findings": _arr(_str(min_len=1, max_len=400), max_items=30),
                 "allowSameReviewer": _bool(),
             }, "id", "stage"),
             P, _ann(), ("board", "POST", "/_board/api/tasks/workflow")),
        Tool("verifications_list", "List Task Verifications", "workflow",
             "List gateway_verified and self_reported verifications for a task.",
             _schema({"taskId": _int(minimum=1)}, "taskId"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/tasks/verifications")),
        Tool("recovery_report", "Recovery Report", "workflow",
             "Inspect active, resumable, and needsRequeue execution attempts.",
             _schema({}), R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/recovery")),
        Tool("project_join", "Join Project", "workflow",
             "Read project active tasks and shared rules/skills context.",
             _schema({"project": _str(max_len=64), "harness": _str(max_len=64)}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/projects/join")),

        # ── runs ──
        Tool("harness_list", "List Harnesses", "runs",
             "List available AI CLI harnesses on the host.",
             _schema({"probe": _bool()}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/harnesses")),
        Tool("harness_matrix", "Harness Matrix", "runs",
             "Read tiered Harness Capability Matrix.",
             _schema({"probeVersions": _bool()}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/harnesses/matrix")),
        Tool("run_list", "List Runs", "runs",
             "Query harness execution runs.",
             _schema({
                 "taskId": _int(minimum=1), "harness": _str(max_len=64),
                 "status": _str(max_len=32), "page": _int(minimum=1),
                 "pageSize": _int(minimum=1, maximum=100),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/runs")),
        Tool("run_get", "Get Run Detail", "runs",
             "Get metadata and status of a run by id.",
             _schema({"id": _str(min_len=1, max_len=64)}, "id"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/runs/detail")),
        Tool("run_log", "Read Run Log", "runs",
             "Read incremental log output for a run.",
             _schema({"id": _str(min_len=1, max_len=64), "offset": _int(minimum=0), "limit": _int(minimum=1, maximum=131072)}, "id"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/runs/log")),
        Tool("run_launch", "Launch Harness Run", "runs",
             "Launch a headless harness run for a task (openClient defaults to false).",
             _schema({
                 "taskId": _int(minimum=1), "harness": _str(min_len=1, max_len=64),
                 "model": _str(max_len=128), "instruction": _str(max_len=8000),
                 "cwd": _str(max_len=400), "permissionMode": _str(max_len=32),
                 "effort": _str(max_len=32), "isolation": _str(max_len=32),
                 "timeoutSec": _int(minimum=10, maximum=3600),
                 "idempotencyKey": _str(max_len=120), "openClient": _bool(),
             }, "taskId", "harness"),
             W, _ann(open_world=True), ("board", "POST", "/_board/api/runs/launch")),
        Tool("run_cancel", "Cancel Run", "runs",
             "Cancel a running harness execution.",
             _schema({"id": _str(min_len=1, max_len=64)}, "id"),
             W, _ann(destructive=True), ("board", "POST", "/_board/api/runs/cancel")),

        # ── chat ──
        Tool("chat_list", "List ACP Chats", "chat",
             "List interactive ACP chat sessions.",
             _schema({
                 "taskId": _int(minimum=1), "harness": _str(max_len=64),
                 "includeClosed": _bool(), "limit": _int(minimum=1, maximum=100),
                 "offset": _int(minimum=0), "q": _str(max_len=160), "client": _str(max_len=64),
             }),
             W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/chat/list")),
        Tool("chat_get", "Get ACP Chat", "chat",
             "Read messages and status of an ACP chat session.",
             _schema({"id": _int(minimum=1)}, "id"),
             W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/chat/detail")),
        Tool("chat_open", "Open ACP Chat", "chat",
             "Open or resume an interactive ACP chat session.",
             _schema({
                 "harness": _str(max_len=64), "taskId": _int(minimum=1),
                 "cwd": _str(max_len=400), "model": _str(max_len=128),
                 "permissionMode": _str(max_len=32), "effort": _str(max_len=32),
                 "seedPrompt": _str(max_len=8000), "title": _str(max_len=160),
                 "isolation": _str(max_len=32), "chatId": _int(minimum=1),
                 "newSession": _bool(),
             }),
             W, _ann(open_world=True), ("board", "POST", "/_board/api/chat/open")),
        Tool("chat_send", "Send ACP Chat Message", "chat",
             "Send a user message into an ACP chat session.",
             _schema({
                 "chatId": _int(minimum=1), "text": _str(min_len=1, max_len=16000),
                 "model": _str(max_len=128), "permissionMode": _str(max_len=32),
                 "effort": _str(max_len=32), "harness": _str(max_len=64),
                 "taskId": _int(minimum=1), "cwd": _str(max_len=400),
             }, "chatId", "text"),
             W, _ann(open_world=True), ("board", "POST", "/_board/api/chat/send")),
        Tool("chat_cancel", "Cancel ACP Chat Turn", "chat",
             "Cancel the active turn in an ACP chat session.",
             _schema({"chatId": _int(minimum=1)}, "chatId"),
             W, _ann(destructive=True), ("board", "POST", "/_board/api/chat/cancel")),
        Tool("chat_close", "Close ACP Chat", "chat",
             "Close an ACP chat session.",
             _schema({"chatId": _int(minimum=1)}, "chatId"),
             W, _ann(destructive=True), ("board", "POST", "/_board/api/chat/close")),

        # ── context ──
        Tool("shared_context", "Shared Context", "context",
             "Read shared skills, gateway rules, and MCP error notes.",
             _schema({"project": _str(max_len=64), "harness": _str(max_len=64)}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/shared/context")),
        Tool("skills_search", "Search Local Skills", "context",
             "Search discovered local/shared skills.",
             _schema({
                 "q": _str(max_len=160), "harness": _str(max_len=64),
                 "origin": _str(max_len=64), "project": _str(max_len=64),
                 "shared": _bool(), "page": _int(minimum=1), "pageSize": _int(minimum=1, maximum=100),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/skills/local")),
        Tool("skill_get", "Get Skill Detail", "context",
             "Read SKILL.md and metadata for a skill id.",
             _schema({"id": _str(min_len=1, max_len=200)}, "id"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/skills/detail")),
        Tool("mcp_errors_list", "List MCP Errors", "context",
             "List recorded MCP error notes and solutions.",
             _schema({
                 "shared": _bool(), "harness": _str(max_len=64),
                 "project": _str(max_len=64), "q": _str(max_len=160),
                 "page": _int(minimum=1), "pageSize": _int(minimum=1, maximum=100),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/mcp-errors")),
        Tool("mcp_error_report", "Report MCP Error", "context",
             "Report a reusable MCP troubleshooting note.",
             _schema({
                 "server": _str(max_len=160), "error": _str(min_len=1, max_len=4000),
                 "context": _str(max_len=2000), "solution": _str(max_len=4000),
                 "harness": _str(max_len=64), "project": _str(max_len=64), "shared": _bool(),
             }, "error"),
             P, _ann(), ("board", "POST", "/_board/api/mcp-errors/report")),
        Tool("projects_list", "List Projects", "context",
             "List projects registered on the Board.",
             _schema({"q": _str(max_len=160), "status": _str(max_len=32), "page": _int(minimum=1), "pageSize": _int(minimum=1, maximum=100)}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/projects")),
        Tool("context_index", "Cross-Harness Context Index", "context",
             "Read cross-harness context index report.",
             _schema({"refresh": _bool()}),
             W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/context/index")),

        # ── worktrees ──
        Tool("worktree_list", "List Worktrees", "worktrees",
             "List git worktrees managed in the repository.",
             _schema({}), W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/worktrees")),
        Tool("worktree_diff", "Worktree Diff", "worktrees",
             "Inspect git diff of a worktree by path or taskId.",
             _schema({"path": _str(max_len=400), "taskId": _int(minimum=1), "baseRef": _str(max_len=120)}),
             W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/worktrees/diff")),

        # ── deploy ──
        Tool("deploy_guide", "Deploy Guide", "deploy",
             "Read current deploy queue state and next-step guidance.",
             _schema({}), W, _ann(read_only=True, idempotent=True), ("deploy", "GET", "/_deploy/api/guide")),
        Tool("deploy_status", "Deploy Queue Status", "deploy",
             "Read deploy queue status, active build, and recent requests.",
             _schema({"requests": _int(minimum=1, maximum=200), "history": _int(minimum=0, maximum=50), "offset": _int(minimum=0)}),
             W, _ann(read_only=True, idempotent=True), ("deploy", "GET", "/_deploy/api/status")),
        Tool("deploy_job", "Get Deploy Job", "deploy",
             "Read status of a deploy request id.",
             _schema({"id": _int(minimum=1)}, "id"),
             W, _ann(read_only=True, idempotent=True), ("deploy", "GET", "/_deploy/api/job")),
        Tool("deploy_verify", "Verify Deploy", "deploy",
             "Submit post-deploy verification result for a build round.",
             _schema({
                 "round": _int(minimum=1), "id": _int(minimum=1),
                 "result": _str(enum=["pass", "fail"]), "note": _str(max_len=1000),
             }, "round", "result"),
             W, _ann(), ("deploy", "POST", "/_deploy/api/verify")),
        Tool("deploy_cancel", "Cancel Deploy", "deploy",
             "Cancel a queued deploy request by id.",
             _schema({"id": _int(minimum=1)}, "id"),
             W, _ann(destructive=True), ("deploy", "POST", "/_deploy/api/cancel")),
        Tool("deploy_request", "Request Deploy (with Gate)", "deploy",
             "Run tools/deployq.py request asynchronously (includes mandatory audit_gate).",
             _schema({
                 "task": _str(min_len=1, max_len=300),
                 "scope": _arr(_str(min_len=1, max_len=400), min_items=1),
                 "harness": _str(max_len=64),
             }, "task", "scope"),
             W, _ann(open_world=True), ("custom", _exec_deploy_request)),
        Tool("deploy_request_status", "Deploy Request Job Status", "deploy",
             "Poll async deploy_request job status and output tail.",
             _schema({"jobId": _str(min_len=1, max_len=64)}, "jobId"),
             W, _ann(read_only=True, idempotent=True), ("custom", _exec_deploy_request_status)),
    ]


TOOLS: list[Tool] = _build_tools()
TOOLS_BY_NAME: dict[str, Tool] = {t.name: t for t in TOOLS}


def visible_tools(role: str, toolsets: set[str] | tuple[str, ...] | None = None, readonly: bool = False) -> list[Tool]:
    allowed_sets = set(toolsets) if toolsets is not None else set(ALL_TOOLSETS)
    out: list[Tool] = []
    for t in TOOLS:
        if t.toolset not in allowed_sets:
            continue
        if role not in t.roles:
            continue
        if role == "viewer" and not t.annotations.get("readOnlyHint"):
            continue
        if role == "project" and t.exec[0] == "board" and t.exec[1] != "GET":
            if t.exec[2] not in board_api._PROJECT_WRITE_ROUTES:
                continue
        if readonly and not t.annotations.get("readOnlyHint"):
            continue
        out.append(t)
    return out


def tool_to_mcp(tool: Tool) -> dict[str, Any]:
    return {
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "inputSchema": tool.schema,
        "annotations": tool.annotations,
    }


def execute_tool(tool: Tool, args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    kind = tool.exec[0]
    if kind == "board":
        return _call_board(tool.exec[1], tool.exec[2], args, ctx)
    if kind == "deploy":
        return _call_deploy(tool.exec[1], tool.exec[2], args, ctx)
    if kind == "custom":
        fn: Callable[[dict[str, Any], Any], tuple[dict[str, Any], bool]] = tool.exec[1]
        return fn(args, ctx)
    return {"ok": False, "error": "Unsupported tool executor"}, True


def format_tool_result(obj: Any, *, is_error: bool = False, protocol_version: str = "2025-11-25") -> dict[str, Any]:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    truncated = False
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n...[truncated; please paginate or narrow filters]"
        truncated = True
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
    }
    if not truncated and protocol_version >= "2025-06-18" and isinstance(obj, dict):
        result["structuredContent"] = obj
    return result


# ── Resources ────────────────────────────────────────────────────────────────

RESOURCES = [
    {"uri": "scopebaton://gateway/overview", "name": "Gateway Overview", "description": "Live gateway, board, and deploy status", "mimeType": "application/json", "roles": R},
    {"uri": "scopebaton://board/summary", "name": "Board Summary", "description": "Active tasks and agents summary", "mimeType": "application/json", "roles": R},
    {"uri": "scopebaton://board/locks", "name": "Board Locks", "description": "Active exclusive locks and queue", "mimeType": "application/json", "roles": R},
    {"uri": "scopebaton://deploy/guide", "name": "Deploy Guide", "description": "Current deploy queue guide", "mimeType": "application/json", "roles": W},
    {"uri": "scopebaton://rules/gateway", "name": "Gateway Rules", "description": ".flowops/gateway-rules.md", "mimeType": "text/markdown", "roles": R},
    {"uri": "scopebaton://rules/agents", "name": "AGENTS.md", "description": "Repository AGENTS.md entry rules", "mimeType": "text/markdown", "roles": R},
]

RESOURCE_TEMPLATES = [
    {"uriTemplate": "scopebaton://task/{id}", "name": "Task Detail", "description": "Read a Board task by numeric id", "mimeType": "application/json"},
    {"uriTemplate": "scopebaton://run/{id}/log", "name": "Run Log", "description": "Read tail/slice of a run log", "mimeType": "application/json"},
    {"uriTemplate": "scopebaton://skill/{id}", "name": "Skill Detail", "description": "Read skill metadata and SKILL.md", "mimeType": "application/json"},
]


def list_resources(role: str) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in r.items() if k != "roles"}
        for r in RESOURCES
        if role in r["roles"]
    ]


def list_resource_templates(_role: str) -> list[dict[str, Any]]:
    return list(RESOURCE_TEMPLATES)


def is_subscribable(uri: str) -> bool:
    return uri in _SUBSCRIPTION_URIS


def read_resource(uri: str, ctx) -> dict[str, Any] | None:
    if uri == "scopebaton://gateway/overview":
        obj, _ = _exec_gateway_overview({}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "scopebaton://board/summary":
        obj, _ = _call_board("GET", "/_board/api/summary", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "scopebaton://board/locks":
        obj, _ = _call_board("GET", "/_board/api/locks", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "scopebaton://deploy/guide":
        if ctx.role != "operator":
            return None
        obj, _ = _call_deploy("GET", "/_deploy/api/guide", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    repo_root = Path(getattr(ctx.board, "repo_root", ".")).resolve()
    if uri == "scopebaton://rules/gateway":
        p = repo_root / ".flowops" / "gateway-rules.md"
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "# Gateway rules not found"
        return {"uri": uri, "mimeType": "text/markdown", "text": text}
    if uri == "scopebaton://rules/agents":
        p = repo_root / "AGENTS.md"
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "# AGENTS.md not found"
        return {"uri": uri, "mimeType": "text/markdown", "text": text}

    m_task = re.fullmatch(r"scopebaton://task/(\d+)", uri)
    if m_task:
        obj, err = _call_board("GET", "/_board/api/task", {"id": int(m_task.group(1))}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    m_run = re.fullmatch(r"scopebaton://run/([A-Za-z0-9_.-]+)/log", uri)
    if m_run:
        obj, err = _call_board("GET", "/_board/api/runs/log", {"id": m_run.group(1), "offset": 0, "limit": 32768}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    m_skill = re.fullmatch(r"scopebaton://skill/([^/]+)", uri)
    if m_skill:
        obj, err = _call_board("GET", "/_board/api/skills/detail", {"id": m_skill.group(1)}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    return None


# ── Prompts ──────────────────────────────────────────────────────────────────

PROMPTS = [
    {
        "name": "start_task",
        "description": "Standard FlowOps task workflow: join project, check scope, claim, verify, release.",
        "arguments": [
            {"name": "title", "description": "Short task title", "required": True},
            {"name": "scope", "description": "Comma-separated file or directory paths", "required": True},
        ],
    },
    {
        "name": "review_handoff",
        "description": "Independent review & handoff checklist for a Board task.",
        "arguments": [
            {"name": "taskId", "description": "Board task id", "required": True},
        ],
    },
    {
        "name": "safe_deploy",
        "description": "Safe deploy queue workflow using deploy_guide, deploy_request, and deploy_verify.",
        "arguments": [
            {"name": "task", "description": "Deploy summary", "required": True},
            {"name": "scope", "description": "Comma-separated changed paths", "required": True},
        ],
    },
    {
        "name": "diagnose_gateway",
        "description": "Diagnose gateway health, active locks, recovery state, and recent errors.",
        "arguments": [],
    },
]


def list_prompts(_role: str) -> list[dict[str, Any]]:
    return list(PROMPTS)


def get_prompt(name: str, arguments: dict[str, Any], _role: str) -> dict[str, Any] | None:
    args = arguments or {}
    if name == "start_task":
        title = str(args.get("title") or "<task title>")
        scope = str(args.get("scope") or "<path1,path2>")
        text = (
            f"Follow the ScopeBaton Board workflow for '{title}' (scope: {scope}):\n"
            "1. Call `project_join` to load active tasks and shared rules.\n"
            "2. Call `task_check` with your scope list to verify no conflict.\n"
            "3. Call `task_claim` with title and scope.\n"
            "4. Perform your edits and tests.\n"
            "5. Call `task_verify` with your test command and result.\n"
            "6. Call `task_release` when finished."
        )
        return {"description": "Start task workflow", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "review_handoff":
        tid = str(args.get("taskId") or "<id>")
        text = (
            f"Review and hand off Board task #{tid}:\n"
            "1. Call `task_get` and `verifications_list` for taskId.\n"
            "2. Call `workflow_get` to inspect current stage.\n"
            "3. Record findings via `task_handoff` or `workflow_advance`."
        )
        return {"description": "Review and handoff workflow", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "safe_deploy":
        task = str(args.get("task") or "<summary>")
        scope = str(args.get("scope") or "<path1,path2>")
        text = (
            f"Deploy changes safely ('{task}', scope: {scope}):\n"
            "1. Call `deploy_guide` to check queue readiness.\n"
            "2. Call `deploy_request` with task and scope list (runs mandatory audit_gate).\n"
            "3. Poll `deploy_request_status` with the returned jobId, then `deploy_job`.\n"
            "4. After verification, call `deploy_verify`."
        )
        return {"description": "Safe deploy workflow", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "diagnose_gateway":
        text = (
            "Diagnose ScopeBaton Gateway state:\n"
            "1. Call `gateway_overview`.\n"
            "2. Call `locks_list`, `recovery_report`, and `events_query`.\n"
            "3. Call `mcp_errors_list` to check recent MCP issues."
        )
        return {"description": "Gateway diagnosis", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    return None
