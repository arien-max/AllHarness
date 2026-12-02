"""Tool, resource, and prompt catalog for AllHarness Gateway MCP."""
from __future__ import annotations

import base64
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
from urllib.parse import unquote, urlencode

from . import api as board_api
from . import mcp_fs
from . import project_access

ALL_TOOLSETS = ("core", "board", "workflow", "runs", "chat", "context", "worktrees", "deploy", "fs")
LITE_TOOLSETS = ("core", "board", "workflow", "fs")
DEV_TOOLSETS = ("core", "board", "fs", "context", "worktrees", "deploy", "chat")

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

# Remote operator tokens must never turn every internal board route into a
# loopback request. Only this small, reviewed task-collaboration surface may
# use the local dispatcher semantics, and project-scoped tokens are still
# checked against explicit project & task-ownership grants below.
_REMOTE_DELEGATED_ROUTES = frozenset({
    ("GET", "/_board/api/tasks"),
    ("GET", "/_board/api/projects/join"),
    ("GET", "/_board/api/worktrees"),
    ("GET", "/_board/api/worktrees/diff"),
    ("POST", "/_board/api/check"),
    ("POST", "/_board/api/claim"),
    ("POST", "/_board/api/acquire"),
    ("POST", "/_board/api/release"),
    ("POST", "/_board/api/beat"),
    ("POST", "/_board/api/close"),
    ("POST", "/_board/api/take"),
    ("POST", "/_board/api/assign"),
    ("POST", "/_board/api/say"),
    ("POST", "/_board/api/inbox"),
    ("POST", "/_board/api/tasks/handoff"),
    ("POST", "/_board/api/tasks/verify"),
    ("POST", "/_board/api/tasks/workflow"),
    ("POST", "/_board/api/mcp-errors/report"),
    ("POST", "/_board/api/worktrees/create"),
    ("POST", "/_board/api/worktrees/integrate"),
    ("POST", "/_board/api/worktrees/remove"),
})

_REMOTE_AGENT_ONLY_ROUTES = frozenset({
    ("POST", "/_board/api/inbox"),
    ("GET", "/_board/api/worktrees"),
})

_REMOTE_TASK_BOUND_WORKTREE_ROUTES = frozenset({
    "/_board/api/worktrees/create",
    "/_board/api/worktrees/integrate",
    "/_board/api/worktrees/remove",
})

_PROJECT_FILTERABLE_READ_ROUTES = frozenset({
    "/_board/api/brief",
    "/_board/api/board",
    "/_board/api/locks",
    "/_board/api/tasks",
    "/_board/api/projects/join",
    "/_board/api/shared/context",
    "/_board/api/context/pack",
    "/_board/api/notices",
})

_NON_TASK_ID_ROUTES = frozenset({
    "/_board/api/runs/detail",
    "/_board/api/runs/log",
    "/_board/api/skills/detail",
    "/_board/api/chat/detail",
})

_SUBSCRIPTION_URIS = frozenset({
    "allharness://gateway/overview",
    "allharness://gateway/notices",
    "allharness://board/summary",
    "allharness://board/locks",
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
    ("GET", "/_board/api/notices", "R", "Active time-limited gateway broadcast notices"),
    ("POST", "/_board/api/notices", "W", "Publish a time-limited gateway broadcast notice"),
    ("POST", "/_board/api/notices/revoke", "W", "Revoke an active gateway broadcast notice"),
    ("POST", "/_board/api/notices/extend", "W", "Extend TTL of an active gateway broadcast notice"),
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
    # Project-scoped ahmcp tokens must not reach other projects through ANY board
    # route, not just the fs tools. Always verify task ownership by task_id when
    # present (even for single-project tokens or when params['project'] is set),
    # and reject early when the request names a project outside the token grant.
    meta = getattr(ctx, "token_meta", None) or {}
    allowed_projects = [str(p).strip() for p in (meta.get("projects") or []) if str(p).strip()]
    params = dict(params or {})
    route = path.rstrip("/")
    delegated_route = (method.upper(), route) in _REMOTE_DELEGATED_ROUTES
    token_meta = getattr(ctx, "token_meta", None) or {}
    if not ctx.is_local and bool(token_meta) and route in _REMOTE_TASK_BOUND_WORKTREE_ROUTES:
        tid_val = params.get("taskId") if params.get("taskId") is not None else params.get("id")
        if tid_val is None or str(tid_val).strip() == "":
            return {"ok": False, "error": "远程 worktree 操作必须指定 taskId"}, True
        if route in ("/_board/api/worktrees/integrate", "/_board/api/worktrees/remove"):
            params.pop("path", None)
            params.pop("worktree", None)
    proj_param = str(params.get("project") or params.get("projectId") or "").strip().strip("@")
    if allowed_projects:
        task_id = None
        if params.get("taskId") is not None:
            task_id = params.get("taskId")
        elif params.get("id") is not None and route not in _NON_TASK_ID_ROUTES:
            task_id = params.get("id")
        has_valid_task_id = False
        if task_id is not None and str(task_id).strip() != "":
            try:
                row, _, _ = ctx.board.storage.get_task_full(int(task_id))
                task_proj = str((row or {}).get("project") or (row or {}).get("projectKey") or "").strip()
            except Exception:
                task_proj = ""
            if not task_proj or task_proj not in allowed_projects:
                return {"ok": False, "error": f"当前 MCP 密钥无权操作任务 #{task_id}（所属项目不在授权范围: {', '.join(allowed_projects)}）"}, True
            has_valid_task_id = True
            if not proj_param:
                proj_param = task_proj
        if route == "/_board/api/evidence/verify" and not has_valid_task_id:
            return {"ok": False, "error": "项目授权令牌只能校验授权项目内单个任务的证据链"}, True
        if delegated_route and (method.upper(), route) not in _REMOTE_AGENT_ONLY_ROUTES and not proj_param:
            if len(allowed_projects) == 1:
                params["project"] = allowed_projects[0]
                proj_param = allowed_projects[0]
            else:
                return {"ok": False, "error": "项目授权令牌必须在该 board 操作中明确绑定项目或项目内任务"}, True
        elif (not delegated_route and method.upper() in ("GET", "HEAD")
              and route in _PROJECT_FILTERABLE_READ_ROUTES and not proj_param
              and len(allowed_projects) == 1):
            params["project"] = allowed_projects[0]
            proj_param = allowed_projects[0]
        if proj_param and proj_param not in allowed_projects:
            return {"ok": False, "error": f"当前 MCP 密钥无权操作项目 '{proj_param}'（授权范围: {', '.join(allowed_projects)}）"}, True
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
        take_with_harness = path == "/_board/api/take" and bool(str(payload.get("harness") or "").strip())
        if not payload.get("agent") and not take_with_harness:
            payload["agent"] = ctx.agent
        if path in _CLIENT_METADATA_ROUTES and "client" not in payload and not take_with_harness:
            payload["client"] = {"harness": ctx.client_name or "mcp", "label": "mcp"}
        if path == "/_board/api/tasks/verify":
            # MCP callers never run host shell checks; enforce self_reported provenance.
            payload["mode"] = "self_reported"
        if path == "/_board/api/runs/launch" and "openClient" not in payload:
            payload["openClient"] = False
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    delegated_local = (
        not ctx.is_local
        and bool(token_meta)
        and str(getattr(ctx, "role", "")) == "operator"
        and delegated_route
    )
    internal_local = bool(ctx.is_local or delegated_local)
    dispatch_headers = ctx.internal_headers
    if (not internal_local and method.upper() in ("GET", "HEAD") and bool(token_meta)
            and str(getattr(ctx, "role", "")) == "operator"):
        from . import mcp_http
        viewer_hdrs = mcp_http._internal_headers_for_role("viewer")
        if viewer_hdrs:
            dispatch_headers = viewer_hdrs
    status, _hdrs, raw = board_api.dispatch(
        method, full_path, dispatch_headers, body, internal_local, ctx.board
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

    # Deploy routes have their own operator checks; remote MCP credentials must
    # never inherit loopback-only privileges implicitly.
    internal_local = bool(ctx.is_local)
    status, _hdrs, raw = ctx.deploy_dispatch(
        method, full_path, ctx.internal_headers, body, internal_local, ctx.queue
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
        "activeNotices": brief_obj.get("notices") or [],
        "deploy": deploy_summary,
    }
    return overview, is_err


def _exec_gateway_api_catalog(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    q = str(args.get("q") or "").strip().lower()
    items = []
    for method, path, role_code, desc in ROUTES:
        if ctx.role == "viewer" and role_code != "R":
            continue
        if ctx.role == "project":
            if role_code == "W":
                continue
            if method in ("GET", "HEAD") and path.startswith("/_board/api/") and not project_access.read_allowed(path):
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
    # The catch-all proxy is a privilege-escalation surface: new sensitive board
    # routes would automatically become reachable through it. Remote sessions must
    # use the dedicated typed tools instead of write access through the proxy.
    if method != "GET" and not getattr(ctx, "is_local", False):
        return {"ok": False, "error": "Non-GET gateway_api_call is disabled for remote sessions; use the dedicated typed tools"}, True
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


def _exec_managed_deploy(action: str, args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    if getattr(ctx, "role", "") != "operator":
        return {"ok": False, "error": f"managed_deploy_{action} requires operator authority"}, True
    from deploy_queue import managed as managed_mod

    res = managed_mod.mcp_managed_deploy_dispatch(
        action,
        args,
        board=getattr(ctx, "board", None),
        actor=str(getattr(ctx, "agent", "") or "mcp"),
    )
    return res, not bool(res.get("ok"))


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
             R, _ann(destructive=True, open_world=True), ("custom", _exec_gateway_api_call)),
        Tool("gateway_toolsets", "Manage Toolsets", "core",
             "Enable or disable toolsets for the current MCP session.",
             _schema({
                 "enable": _arr(_str(enum=list(ALL_TOOLSETS)), max_items=10),
                 "disable": _arr(_str(enum=list(ALL_TOOLSETS)), max_items=10),
             }),
             R, _ann(idempotent=True), ("custom", _exec_gateway_toolsets)),
        Tool("gateway_notices", "Active Gateway Notices", "core",
             "Read active time-limited gateway broadcast notices that all harnesses and agents must follow.",
             _schema({"includeExpired": _bool(), "project": _str(max_len=64)}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/notices")),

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
             "Take over an existing task by id, optionally targeting a specific client harness/CLI and dispatching immediately.",
             _schema({
                 "id": _int(minimum=1),
                 "harness": _str("Target client harness/CLI id (e.g. codex, claude-code, devin, agy, opencode, codebuddy, deepseek-harness)", max_len=64),
                 "agent": _str("Optional takeover agent identity (auto-derived from harness if omitted)", max_len=64),
                 "model": _str("Optional model override for the takeover client", max_len=128),
                 "effort": _str("Optional reasoning effort level", max_len=32),
                 "permissionMode": _str("Optional CLI permission mode when dispatching", max_len=32),
                 "execMode": _str("Optional post-takeover execution mode", enum=["none", "handoff", "exec", "dry-run"]),
                 "instruction": _str("Optional instruction passed to the takeover harness/CLI", max_len=8000),
                 "cwd": _str("Optional working directory / worktree path", max_len=400),
                 "isolation": _str("Worktree isolation mode for exec (auto/shared/worktree)", max_len=32),
                 "priority": _int(minimum=1, maximum=9),
                 "ttlMin": _int(minimum=1, maximum=480),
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
        Tool("evidence_chain_verify", "Verify Evidence Chain", "workflow",
             "Verify the tamper-evident verification ledger; operators may omit taskId for a full check, project credentials must supply taskId.",
             _schema({"taskId": _int(minimum=1)}),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/evidence/verify")),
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
                 "cwd": _str(max_len=400), "projectKey": _str(max_len=80),
                 "model": _str(max_len=128),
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
                 "projectKey": _str(max_len=80),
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
        Tool("context_pack", "Repository Context Pack", "context",
             "Build a token-budgeted (<=2k tokens) repository context pack with ranked code entrypoints, doc line ranges, and live Board scope conflict warnings.",
             _schema({
                 "q": _str(min_len=1, max_len=200),
                 "project": _str(max_len=64),
                 "budgetTokens": _int(minimum=300, maximum=8000),
                 "filesOnly": _bool(),
             }, "q"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/context/pack")),

        # ── worktrees ──
        Tool("worktree_list", "List Worktrees", "worktrees",
             "List git worktrees managed in the repository.",
             _schema({}), W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/worktrees")),
        Tool("worktree_diff", "Worktree Diff", "worktrees",
             "Inspect git diff of a worktree by path or taskId.",
             _schema({"path": _str(max_len=400), "taskId": _int(minimum=1), "baseRef": _str(max_len=120)}),
             W, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/worktrees/diff")),
        Tool("worktree_create", "Create Task Worktree", "worktrees",
             "Create or reuse an isolated git worktree for a Board taskId.",
             _schema({
                 "taskId": _int(minimum=1),
                 "name": _str(max_len=80),
                 "branch": _str(max_len=120),
                 "baseRef": _str(max_len=120),
             }, "taskId"),
             W, _ann(idempotent=True), ("board", "POST", "/_board/api/worktrees/create")),
        Tool("worktree_integrate", "Integrate Task Worktree", "worktrees",
             "Smartly integrate a task worktree back into the main repository (defaults to mode='auto': exact patch -> 3-way merge -> recount patch), optionally cleaning up.",
             _schema({
                 "taskId": _int(minimum=1),
                 "path": _str(max_len=400),
                 "mode": _str(enum=["auto", "patch", "merge"]),
                 "baseRef": _str(max_len=120),
                 "cleanup": _bool(),
                 "dryRun": _bool(),
             }, "taskId"),
             W, _ann(open_world=False), ("board", "POST", "/_board/api/worktrees/integrate")),
        Tool("worktree_remove", "Remove Task Worktree", "worktrees",
             "Remove a task's isolated git worktree and optionally delete its branch.",
             _schema({
                 "taskId": _int(minimum=1),
                 "path": _str(max_len=400),
                 "force": _bool(),
                 "deleteBranch": _bool(),
             }, "taskId"),
             W, _ann(destructive=True), ("board", "POST", "/_board/api/worktrees/remove")),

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
        Tool("managed_deploy_status", "Managed Deploy Status", "deploy",
             "Read universal managed deploy profiles list (omit projectKey) or full pipeline status, stages, and logs for a project.",
             _schema({"projectKey": _str(max_len=80)}),
             W, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: _exec_managed_deploy("status", a, c))),
        Tool("managed_deploy_configure", "Configure Managed Deploy", "deploy",
             "Create or update a project's universal managed deploy profile (upstream, healthPath, optional proxyPort, commands, deployScript).",
             _schema({
                 "projectKey": _str(min_len=1, max_len=80),
                 "displayName": _str(max_len=80),
                 "rootPath": _str(max_len=400),
                 "upstreamHost": _str(max_len=120),
                 "upstreamPort": _int(minimum=0, maximum=65535),
                 "healthPath": _str(max_len=160),
                 "proxyPort": _int(minimum=0, maximum=65535),
                 "returnUrl": _str(max_len=240),
                 "deployScript": _str(max_len=240),
                 "buildCmd": _str(max_len=500),
                 "stopCmd": _str(max_len=500),
                 "startCmd": _str(max_len=500),
                 "restartCmd": _str(max_len=500),
                 "enabled": _bool(),
             }, "projectKey"),
             W, _ann(idempotent=True), ("custom", lambda a, c: _exec_managed_deploy("configure", a, c))),
        Tool("managed_deploy_inject", "Inject Managed Deploy Scripts", "deploy",
             "Inject universal AllHarness gateway deploy scripts (.allharness/gateway_deploy.py, scripts/gateway-deploy.ps1/.sh) into a project.",
             _schema({
                 "projectKey": _str(min_len=1, max_len=80),
                 "displayName": _str(max_len=80),
                 "gateway": _str(max_len=200),
                 "upstreamHost": _str(max_len=120),
                 "upstreamPort": _int(minimum=0, maximum=65535),
                 "healthPath": _str(max_len=160),
                 "proxyPort": _int(minimum=0, maximum=65535),
                 "buildCmd": _str(max_len=500),
                 "stopCmd": _str(max_len=500),
                 "startCmd": _str(max_len=500),
                 "restartCmd": _str(max_len=500),
             }, "projectKey"),
             W, _ann(), ("custom", lambda a, c: _exec_managed_deploy("inject", a, c))),
        Tool("managed_deploy_trigger", "Trigger Managed Deploy", "deploy",
             "Trigger one-click managed deploy or restart for a project, optionally linked to a Board taskId.",
             _schema({
                 "projectKey": _str(min_len=1, max_len=80),
                 "mode": _str(enum=["deploy", "restart"]),
                 "taskId": _int(minimum=1),
                 "note": _str(max_len=240),
                 "dryRun": _bool(),
             }, "projectKey"),
             W, _ann(open_world=True), ("custom", lambda a, c: _exec_managed_deploy("trigger", a, c))),

        # ── fs (sandboxed project files, git & remote development) ──
        Tool("project_info", "Project Remote-Dev Info", "fs",
             "Inspect an authorized project's root, detected tech stack, git state, writable policy, and available project_check actions in one call.",
             _schema({"project": _str(max_len=80)}),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_project_info(a, c)), not bool(r.get("ok"))))),
        Tool("fs_list", "List Project Files", "fs",
             "List files and directories inside an authorized project root (secret/build dirs excluded).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(max_len=300),
                 "depth": _int(minimum=1, maximum=4),
                 "limit": _int(minimum=1, maximum=500),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_list(a, c)), not bool(r.get("ok"))))),
        Tool("fs_find", "Find Project Files by Name/Glob", "fs",
             "Recursively find files or directories by glob or substring pattern inside an authorized project (secret/build dirs excluded).",
             _schema({
                 "project": _str(max_len=80),
                 "pattern": _str(min_len=1, max_len=160),
                 "path": _str(max_len=300),
                 "type": _str(enum=["file", "dir", "all"]),
                 "limit": _int(minimum=1, maximum=500),
             }, "pattern"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_find(a, c)), not bool(r.get("ok"))))),
        Tool("fs_read", "Read Project File", "fs",
             "Read numbered text lines + sha256 digest from an authorized project file (max 400 lines / 128KB per call).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
                 "startLine": _int(minimum=1),
                 "endLine": _int(minimum=1),
             }, "path"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_read(a, c)), not bool(r.get("ok"))))),
        Tool("fs_search", "Search Project Code", "fs",
             "Search text or regex across an authorized project directory.",
             _schema({
                 "project": _str(max_len=80),
                 "query": _str(min_len=1, max_len=240),
                 "path": _str(max_len=300),
                 "glob": _str(max_len=120),
                 "isRegex": _bool(),
                 "maxResults": _int(minimum=1, maximum=150),
             }, "query"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_search(a, c)), not bool(r.get("ok"))))),
        Tool("fs_edit", "Edit Project File", "fs",
             "Replace exact target text using required expectedSha256 compare-and-swap (preserves CRLF/LF; returns sha256 + diff).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
                 "target": _str(min_len=1, max_len=200000),
                 "replacement": _str(max_len=200000),
                 "replaceAll": _bool(),
                 "expectedSha256": _str(max_len=64),
             }, "path", "target", "replacement", "expectedSha256"),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_edit(a, c)), not bool(r.get("ok"))))),
        Tool("fs_multi_edit", "Multi-Edit Project File Atomically", "fs",
             "Apply 1..30 exact replacements using required expectedSha256 compare-and-swap (all-or-nothing; returns sha256 + diff).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
                 "edits": _arr(
                     _schema({
                         "target": _str(min_len=1, max_len=200000),
                         "replacement": _str(max_len=200000),
                         "replaceAll": _bool(),
                     }, "target", "replacement"),
                     min_items=1,
                     max_items=30,
                 ),
                 "expectedSha256": _str(max_len=64),
             }, "path", "edits", "expectedSha256"),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_multi_edit(a, c)), not bool(r.get("ok"))))),
        Tool("fs_write", "Write Project File", "fs",
             "Create or overwrite with required expectedSha256 compare-and-swap; use 'absent' only when creating a new file (max 512KB).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
                 "content": _str(max_len=524288),
                 "createOnly": _bool(),
                 "expectedSha256": _str(max_len=64),
             }, "path", "content", "expectedSha256"),
             W, _ann(idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_write(a, c)), not bool(r.get("ok"))))),
        Tool("fs_move", "Move / Rename Project File", "fs",
             "Safely move or rename a single file inside the same authorized project root (requires writable project + operator role).",
             _schema({
                 "project": _str(max_len=80),
                 "fromPath": _str(min_len=1, max_len=300),
                 "toPath": _str(min_len=1, max_len=300),
                 "overwrite": _bool(),
             }, "fromPath", "toPath"),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_move(a, c)), not bool(r.get("ok"))))),
        Tool("fs_mkdir", "Create Project Directory", "fs",
             "Create a directory inside an authorized project root (requires writable project + operator role).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
             }, "path"),
             W, _ann(idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_mkdir(a, c)), not bool(r.get("ok"))))),
        Tool("fs_delete", "Delete Project File", "fs",
             "Delete a single file in a project (requires writable project + operator role).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(min_len=1, max_len=300),
             }, "path"),
             W, _ann(destructive=True), ("custom", lambda a, c: ((r := mcp_fs.exec_fs_delete(a, c)), not bool(r.get("ok"))))),
        Tool("git_status", "Project Git Status", "fs",
             "Read git working tree status and current branch for an authorized project.",
             _schema({"project": _str(max_len=80)}),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_git_status(a, c)), not bool(r.get("ok"))))),
        Tool("git_diff", "Project Git Diff", "fs",
             "Read git diff for an authorized project or file.",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(max_len=300),
                 "staged": _bool(),
                 "maxChars": _int(minimum=1000, maximum=60000),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_git_diff(a, c)), not bool(r.get("ok"))))),
        Tool("git_log", "Project Git Log", "fs",
             "Read recent git commit history for an authorized project or relative path.",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(max_len=300),
                 "ref": _str(max_len=120),
                 "limit": _int(minimum=1, maximum=50),
                 "stat": _bool(),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_git_log(a, c)), not bool(r.get("ok"))))),
        Tool("git_show", "Show Git Commit", "fs",
             "Inspect a git commit summary and patch by commit hash or ref.",
             _schema({
                 "project": _str(max_len=80),
                 "ref": _str(min_len=1, max_len=120),
                 "statOnly": _bool(),
                 "maxChars": _int(minimum=1000, maximum=60000),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_fs.exec_git_show(a, c)), not bool(r.get("ok"))))),
        Tool("git_branch", "List or Switch Git Branch", "fs",
             "List branches, or create an isolated task worktree for a remote agent (local operators may create/checkout branches). Remote checkout is refused in the shared worktree.",
             _schema({
                 "project": _str(max_len=80),
                 "action": _str(enum=["list", "create", "checkout"]),
                 "branch": _str(max_len=120),
                 "baseRef": _str(max_len=120),
                 "taskId": _int(minimum=1),
             }),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := mcp_fs.exec_git_branch(a, c)), not bool(r.get("ok"))))),
        Tool("git_restore", "Restore Unstaged File Changes", "fs",
             "Safely discard unstaged working-tree edits on explicit relative file paths (requires writable project + operator role).",
             _schema({
                 "project": _str(max_len=80),
                 "paths": _arr(_str(min_len=1, max_len=300), min_items=1, max_items=20),
             }, "paths"),
             W, _ann(destructive=True), ("custom", lambda a, c: ((r := mcp_fs.exec_git_restore(a, c)), not bool(r.get("ok"))))),
        Tool("git_commit", "Stage & Commit Specific Files", "fs",
             "Explicitly stage and commit ONLY validated relative file paths (never git add -A; enforces secret denylist; requires writable project + operator role).",
             _schema({
                 "project": _str(max_len=80),
                 "paths": _arr(_str(min_len=1, max_len=300), min_items=1, max_items=50),
                 "message": _str(min_len=1, max_len=2000),
             }, "paths", "message"),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := mcp_fs.exec_git_commit(a, c)), not bool(r.get("ok"))))),
        Tool("project_check", "Run Project Check", "fs",
             "Run a whitelisted verification or code-intelligence command (unittest, pytest, py_compile, node_check, npm_test/build/lint, mvn_compile/test, audit_gate, line_budget, cockpit_selftest, ctx, meta_find/file/impact, findex). No arbitrary shell execution.",
             _schema({
                 "project": _str(max_len=80),
                 "action": _str(enum=list(mcp_fs.ALLOWED_CHECK_ACTIONS)),
                 "targets": _arr(_str(min_len=1, max_len=300), max_items=20),
                 "path": _str(min_len=1, max_len=300),
                 "cwd": _str(max_len=300),
                 "module": _str(max_len=80),
                 "scope": _arr(_str(min_len=1, max_len=300), max_items=20),
                 "keyword": _str(min_len=1, max_len=120),
                 "query": _str(min_len=1, max_len=200),
                 "withTests": _bool(),
                 "timeoutSec": _int(minimum=5, maximum=180),
                 "maxChars": _int(minimum=1000, maximum=40000),
             }, "action"),
             W, _ann(read_only=False, idempotent=False, open_world=True), ("custom", lambda a, c: ((r := mcp_fs.exec_project_check(a, c)), not bool(r.get("ok"))))),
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
        if role == "project" and t.exec[0] == "board":
            if t.exec[1] == "GET" and not project_access.read_allowed(t.exec[2]):
                continue
            if t.exec[1] != "GET" and t.exec[2] not in board_api._PROJECT_WRITE_ROUTES:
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
    # Every executor failure must become a structured tool error, never an
    # uncaught exception that escapes the JSON-RPC layer as a bare HTTP 500.
    try:
        kind = tool.exec[0]
        if kind == "board":
            return _call_board(tool.exec[1], tool.exec[2], args, ctx)
        if kind == "deploy":
            return _call_deploy(tool.exec[1], tool.exec[2], args, ctx)
        if kind == "custom":
            fn: Callable[[dict[str, Any], Any], tuple[dict[str, Any], bool]] = tool.exec[1]
            return fn(args, ctx)
        return {"ok": False, "error": "Unsupported tool executor"}, True
    except Exception as exc:
        return {"ok": False, "error": f"Tool execution failed: {type(exc).__name__}: {exc}"}, True


def format_tool_result(obj: Any, *, is_error: bool = False, protocol_version: str = "2025-11-25") -> dict[str, Any]:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    truncated = False
    if len(text) > MAX_RESULT_CHARS:
        # Never emit broken JSON: rewrap an oversized payload into a valid
        # envelope so clients can still parse it and agents know how to narrow.
        head = max(1024, MAX_RESULT_CHARS - 512)
        obj = {
            "truncated": True,
            "originalBytes": len(text),
            "preview": text[:head],
            "hint": "Result exceeded the size limit; narrow filters, pick one item, or paginate instead of fetching everything.",
        }
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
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
    {"uri": "allharness://gateway/overview", "name": "Gateway Overview", "description": "Live gateway, board, and deploy status", "mimeType": "application/json", "roles": R},
    {"uri": "allharness://gateway/notices", "name": "Gateway Notices", "description": "Active time-limited broadcast notices for all harnesses and agents", "mimeType": "application/json", "roles": R},
    {"uri": "allharness://board/summary", "name": "Board Summary", "description": "Active tasks and agents summary", "mimeType": "application/json", "roles": R},
    {"uri": "allharness://board/locks", "name": "Board Locks", "description": "Active exclusive locks and queue", "mimeType": "application/json", "roles": R},
    {"uri": "allharness://deploy/guide", "name": "Deploy Guide", "description": "Current deploy queue guide", "mimeType": "application/json", "roles": W},
    {"uri": "allharness://rules/gateway", "name": "Gateway Rules", "description": ".flowops/gateway-rules.md", "mimeType": "text/markdown", "roles": R},
    {"uri": "allharness://rules/agents", "name": "AGENTS.md", "description": "Repository AGENTS.md entry rules", "mimeType": "text/markdown", "roles": R},
]

RESOURCE_TEMPLATES = [
    {"uriTemplate": "allharness://task/{id}", "name": "Task Detail", "description": "Read a Board task by numeric id", "mimeType": "application/json"},
    {"uriTemplate": "allharness://run/{id}/log", "name": "Run Log", "description": "Read tail/slice of a run log", "mimeType": "application/json"},
    {"uriTemplate": "allharness://skill/{id}", "name": "Skill Detail", "description": "Read skill metadata and SKILL.md", "mimeType": "application/json"},
    {"uriTemplate": "allharness://project/{project}/file/{path}", "name": "Project File", "description": "Read a sandboxed file inside an authorized local project", "mimeType": "text/plain"},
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
    if uri == "allharness://gateway/overview":
        obj, _ = _exec_gateway_overview({}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "allharness://gateway/notices":
        obj, _ = _call_board("GET", "/_board/api/notices", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "allharness://board/summary":
        obj, _ = _call_board("GET", "/_board/api/summary", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "allharness://board/locks":
        obj, _ = _call_board("GET", "/_board/api/locks", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    if uri == "allharness://deploy/guide":
        if ctx.role != "operator":
            return None
        obj, _ = _call_deploy("GET", "/_deploy/api/guide", {}, ctx)
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    repo_root = Path(getattr(ctx.board, "repo_root", ".")).resolve()
    if uri == "allharness://rules/gateway":
        p = repo_root / ".flowops" / "gateway-rules.md"
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "# Gateway rules not found"
        return {"uri": uri, "mimeType": "text/markdown", "text": text}
    if uri == "allharness://rules/agents":
        p = repo_root / "AGENTS.md"
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "# AGENTS.md not found"
        return {"uri": uri, "mimeType": "text/markdown", "text": text}

    m_task = re.fullmatch(r"allharness://task/(\d+)", uri)
    if m_task:
        obj, err = _call_board("GET", "/_board/api/task", {"id": int(m_task.group(1))}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    m_run = re.fullmatch(r"allharness://run/([A-Za-z0-9_.-]+)/log", uri)
    if m_run:
        obj, err = _call_board("GET", "/_board/api/runs/log", {"id": m_run.group(1), "offset": 0, "limit": 32768}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    m_skill = re.fullmatch(r"allharness://skill/([^/]+)", uri)
    if m_skill:
        obj, err = _call_board("GET", "/_board/api/skills/detail", {"id": m_skill.group(1)}, ctx)
        if err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}

    m_proj_file = re.fullmatch(r"allharness://project/([^/]+)/file/(.+)", uri)
    if m_proj_file:
        res = mcp_fs.exec_fs_read({"project": unquote(m_proj_file.group(1)), "path": unquote(m_proj_file.group(2))}, ctx)
        if not res.get("ok"):
            return None
        return {"uri": uri, "mimeType": "text/plain", "text": str(res.get("content") or "")}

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
        "name": "remote_develop",
        "description": "End-to-end workflow for remotely developing a local project over AllHarness MCP.",
        "arguments": [
            {"name": "project", "description": "Registered project key (optional; defaults to token scope)", "required": False},
            {"name": "goal", "description": "Feature or bugfix goal", "required": True},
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


def paginate_items(
    items: list[dict[str, Any]],
    cursor: str | None,
    page_size: int = 100,
) -> tuple[list[dict[str, Any]], str | None]:
    """Optional opaque cursor pagination (returns full list when cursor is None/empty)."""
    if cursor is None or cursor == "":
        return items, None
    if not isinstance(cursor, str):
        raise ValueError("Invalid cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        if not decoded.startswith("off:"):
            raise ValueError("Invalid cursor")
        offset = int(decoded[4:])
        if offset < 0:
            raise ValueError("Invalid cursor")
    except Exception as exc:
        raise ValueError("Invalid cursor") from exc
    size = max(1, min(int(page_size or 100), 200))
    page = items[offset : offset + size]
    if offset + size < len(items):
        next_raw = f"off:{offset + size}".encode("utf-8")
        next_cur = base64.urlsafe_b64encode(next_raw).decode("ascii").rstrip("=")
        return page, next_cur
    return page, None


def complete_argument(
    ref_type: str,
    ref_name: str,
    arg_name: str,
    arg_value: str,
    ctx,
) -> dict[str, Any]:
    """Contextual completion for prompt arguments and resource template variables."""
    q = str(arg_value or "").strip().lower()
    candidates: list[str] = []

    try:
        if arg_name == "project" or (
            ref_type == "ref/prompt" and ref_name == "remote_develop" and arg_name == "project"
        ) or (
            ref_type == "ref/resource" and "project" in ref_name and arg_name == "project"
        ):
            for p in mcp_fs._list_registered_projects(ctx.board):
                key = str(p.get("key") or "").strip()
                if key:
                    candidates.append(key)
        elif (
            (ref_type == "ref/prompt" and ref_name == "review_handoff" and arg_name == "taskId")
            or (ref_type == "ref/resource" and "task/" in ref_name and arg_name == "id")
        ):
            obj, err = _call_board("GET", "/_board/api/tasks", {"page": 1, "size": 30}, ctx)
            if not err and isinstance(obj, dict):
                rows = obj.get("items") or obj.get("tasks") or []
                for row in rows:
                    if isinstance(row, dict) and row.get("id") is not None:
                        candidates.append(str(row["id"]))
        elif ref_type == "ref/prompt" and ref_name in ("start_task", "safe_deploy") and arg_name == "scope":
            repo_root = Path(getattr(ctx.board, "repo_root", ".")).resolve()
            if repo_root.is_dir():
                for child in sorted(repo_root.iterdir(), key=lambda x: x.name.lower()):
                    name = child.name
                    if name.startswith(".") or name in ("node_modules", "target", "__pycache__", "backups", "logs", "var"):
                        continue
                    candidates.append(name + ("/" if child.is_dir() else ""))
                    if len(candidates) >= 80:
                        break
    except Exception:
        candidates = []

    if q:
        prefixed = [c for c in candidates if c.lower().startswith(q)]
        substr = [c for c in candidates if q in c.lower() and not c.lower().startswith(q)]
        filtered = prefixed + substr
    else:
        filtered = candidates

    total = len(filtered)
    values = filtered[:50]
    return {"values": values, "total": total, "hasMore": total > 50}


def get_prompt(name: str, arguments: dict[str, Any], _role: str) -> dict[str, Any] | None:
    args = arguments or {}
    if name == "start_task":
        title = str(args.get("title") or "<task title>")
        scope = str(args.get("scope") or "<path1,path2>")
        text = (
            f"Follow the AllHarness Board workflow for '{title}' (scope: {scope}):\n"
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
    if name == "remote_develop":
        proj = str(args.get("project") or "<project>")
        goal = str(args.get("goal") or "<goal>")
        text = (
            f"Remotely develop local project '{proj}' for goal: {goal}\n"
            "1. Call `project_info` to confirm root, tech stack, git branch, writable policy, and available checks.\n"
            "2. Call `task_claim` with the files/dirs you plan to modify (respect board scopes).\n"
            "3. Locate targets with `fs_find`, `fs_search`, and `fs_read` (record `sha256` from `fs_read`).\n"
            "4. Apply surgical edits via `fs_edit` or atomic `fs_multi_edit` (pass `expectedSha256` to prevent clobbering); use `fs_write` / `fs_move` / `fs_mkdir` as needed.\n"
            "5. Run verification via `project_check` (e.g. `pytest`, `unittest`, `node_check`, `npm_test`, `mvn_test`, `audit_gate`).\n"
            "6. Inspect `git_status` and `git_diff`; optionally commit ONLY your changed paths with `git_commit` (or revert a mistake with `git_restore`).\n"
            "7. Call `task_verify` and `task_release` when done."
        )
        return {"description": "Remote local-project development workflow", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    if name == "diagnose_gateway":
        text = (
            "Diagnose AllHarness Gateway state:\n"
            "1. Call `gateway_overview`.\n"
            "2. Call `locks_list`, `recovery_report`, and `events_query`.\n"
            "3. Call `mcp_errors_list` to check recent MCP issues."
        )
        return {"description": "Gateway diagnosis", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    return None
