"""MCP 2025-11-25+ (Roots, Tasks, Elicitation) & Linux Foundation A2A protocol bridges.

Pure Python 3.11+ stdlib implementation:
- MCP ``roots/list``: exposes active Board task scopes & worktrees as ``file:///`` roots.
- MCP ``tasks/create|get|list|cancel``: async task lifecycle (working, input_required, completed, failed, cancelled).
- MCP ``elicitation/create``: supports ``mode="form"`` and ``mode="url"`` user-in-the-loop prompts.
- A2A (Agent2Agent): ``build_a2a_agent_card`` and ``handle_a2a_rpc`` (``tasks/send``, ``tasks/get``, ``tasks/cancel``).
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import uuid
from typing import Any
from urllib.parse import quote

from . import env_compat

_TASKS_LOCK = threading.RLock()
_MCP_TASKS: dict[str, dict[str, Any]] = {}
_A2A_TASKS: dict[str, dict[str, Any]] = {}


def _to_file_uri(path: Path) -> str:
    posix = path.resolve().as_posix()
    if not posix.startswith("/"):
        posix = "/" + posix
    return "file://" + quote(posix, safe="/:")


def list_mcp_roots(board: Any = None, workspace_root: str | Path = ".") -> list[dict[str, str]]:
    """Map workspace root, active task scopes, and worktrees to MCP Root URIs."""
    root = Path(getattr(board, "repo_root", None) or workspace_root).resolve()
    roots: list[dict[str, str]] = [{"uri": _to_file_uri(root), "name": root.name or "workspace"}]
    seen = {roots[0]["uri"]}

    if board is not None and hasattr(board, "storage"):
        try:
            active_tasks = board.storage.list_tasks(status="active", limit=40)
        except Exception:
            active_tasks = []
        for t in active_tasks:
            wt = str(t.get("worktree") or "").strip()
            if wt:
                wt_path = Path(wt)
                if wt_path.exists():
                    uri = _to_file_uri(wt_path)
                    if uri not in seen:
                        seen.add(uri)
                        roots.append({"uri": uri, "name": f"task-{t.get('id')}-worktree"})
            for sc in (t.get("scope") or ())[:10]:
                sc_str = str(sc or "").strip()
                if not sc_str:
                    continue
                cand = (root / sc_str).resolve()
                try:
                    cand.relative_to(root)
                except ValueError:
                    continue
                if cand.exists():
                    uri = _to_file_uri(cand)
                    if uri not in seen:
                        seen.add(uri)
                        roots.append({"uri": uri, "name": f"task-{t.get('id')}:{sc_str}"})
    return roots


def mcp_task_create(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    executor_fn: Any = None,
) -> dict[str, Any]:
    """Create and optionally execute an async MCP Task."""
    tid = "mcptask-" + uuid.uuid4().hex[:12]
    now = time.time()
    rec: dict[str, Any] = {
        "taskId": tid,
        "name": str(name or "task"),
        "status": "working",
        "createdAt": now,
        "updatedAt": now,
        "result": None,
        "error": "",
    }
    with _TASKS_LOCK:
        _MCP_TASKS[tid] = rec

    if callable(executor_fn):
        def _run() -> None:
            try:
                res = executor_fn(name, arguments or {})
                with _TASKS_LOCK:
                    cur = _MCP_TASKS.get(tid)
                    if cur and cur["status"] == "working":
                        cur["status"] = "completed"
                        cur["result"] = res
                        cur["updatedAt"] = time.time()
            except Exception as exc:
                with _TASKS_LOCK:
                    cur = _MCP_TASKS.get(tid)
                    if cur and cur["status"] == "working":
                        cur["status"] = "failed"
                        cur["error"] = str(exc)
                        cur["updatedAt"] = time.time()

        threading.Thread(target=_run, name=f"mcp-task-{tid}", daemon=True).start()
    return dict(rec)


def mcp_task_get(task_id: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        rec = _MCP_TASKS.get(str(task_id or ""))
        return dict(rec) if rec else None


def mcp_task_list() -> list[dict[str, Any]]:
    with _TASKS_LOCK:
        return [dict(v) for v in sorted(_MCP_TASKS.values(), key=lambda x: x["createdAt"], reverse=True)[:50]]


def mcp_task_cancel(task_id: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        rec = _MCP_TASKS.get(str(task_id or ""))
        if not rec:
            return None
        if rec["status"] in ("working", "input_required"):
            rec["status"] = "cancelled"
            rec["updatedAt"] = time.time()
        return dict(rec)


def create_elicitation(
    params: dict[str, Any],
    *,
    board: Any = None,
    base_url: str = "http://127.0.0.1:8790",
) -> dict[str, Any]:
    """Handle MCP 2025-11-25 ``elicitation/create`` (form or URL mode)."""
    mode = str(params.get("mode") or "form").strip().lower()
    message = str(params.get("message") or "Additional input required").strip()
    if mode not in ("form", "url"):
        raise ValueError(f"Unsupported elicitation mode: {mode}")

    elicitation_id = "elicit-" + uuid.uuid4().hex[:12]
    if mode == "url":
        target_url = str(params.get("url") or "").strip()
        if not target_url:
            target_url = f"{str(base_url).rstrip('/')}/_board/approve/{elicitation_id}"
        if board is not None and hasattr(board, "storage"):
            try:
                from . import runtime_requests
                runtime_requests.create_request(
                    board.storage,
                    kind="elicitation_url",
                    title=message[:120],
                    payload={"elicitationId": elicitation_id, "url": target_url},
                )
            except Exception:
                pass
        return {
            "elicitationId": elicitation_id,
            "mode": "url",
            "status": "input_required",
            "url": target_url,
            "message": message,
        }

    schema = params.get("requestedSchema")
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    if board is not None and hasattr(board, "storage"):
        try:
            from . import runtime_requests
            runtime_requests.create_request(
                board.storage,
                kind="elicitation_form",
                title=message[:120],
                payload={"elicitationId": elicitation_id, "requestedSchema": schema},
            )
        except Exception:
            pass
    return {
        "elicitationId": elicitation_id,
        "mode": "form",
        "status": "input_required",
        "message": message,
        "requestedSchema": schema,
    }


def build_a2a_agent_card(base_url: str = "http://127.0.0.1:8790", board: Any = None) -> dict[str, Any]:
    """Build a Linux Foundation A2A-compliant Agent Card for AllHarness."""
    root_url = str(base_url or "http://127.0.0.1:8790").rstrip("/")
    return {
        "name": "AllHarness Coordination Control Plane",
        "description": "Zero-dependency local multi-agent coordination, token-budgeted context packing, tamper-evident verification ledger, and Git-native provenance.",
        "url": f"{root_url}/_board/api/a2a/rpc",
        "version": env_compat.VERSION,
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": "context-pack",
                "name": "4D Code Graph Context Pack",
                "description": "Token-budgeted repository context pack with co-change coupling, blast radius, and active lock conflicts.",
                "tags": ["context", "ast", "co-change", "pagerank"],
            },
            {
                "id": "scope-claim",
                "name": "Advisory & Exclusive Scope Arbitration",
                "description": "Declare file scopes or acquire exclusive coordination locks before editing.",
                "tags": ["coordination", "locks", "worktree"],
            },
            {
                "id": "independent-review",
                "name": "Cross-Model Independent Review Gate",
                "description": "Enforce gateway_verified checks and distinct-reviewer acceptance before merge.",
                "tags": ["review", "anti-hallucination", "evidence"],
            },
            {
                "id": "provenance-verify",
                "name": "Git-Native Provenance Verification",
                "description": "Verify cryptographic attestations anchored in refs/notes/allharness.",
                "tags": ["provenance", "git-notes", "ci-gate"],
            },
        ],
    }


def handle_a2a_rpc(payload: dict[str, Any], board: Any = None, auth: dict[str, Any] | None = None, is_local: bool = True) -> tuple[int, dict[str, Any]]:
    """Handle A2A JSON-RPC 2.0 requests (``tasks/send``, ``tasks/get``, ``tasks/cancel``)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

    req_id = payload.get("id")
    method = payload["method"]
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    if method == "tasks/send":
        if not is_local or (auth or {}).get("role") != "operator":
            return 403, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "A2A tasks/send requires direct-local operator"}}
        tid = str(params.get("id") or f"a2a-{uuid.uuid4().hex[:10]}")
        skill = str(params.get("skill") or "context-pack")
        msg = params.get("message") if isinstance(params.get("message"), dict) else {}
        parts = msg.get("parts") if isinstance(msg.get("parts"), list) else []
        text_input = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip() or str(params.get("query") or "")

        output_data: dict[str, Any] = {"skill": skill}
        if skill == "context-pack" and board is not None:
            from . import repo_context
            output_data = repo_context.build_context_pack(Path(board.repo_root), text_input or "overview", board=board)
        elif skill == "provenance-verify" and board is not None:
            from . import git_provenance
            output_data = git_provenance.verify_git_provenance(Path(board.repo_root), commit_range="HEAD")
        else:
            output_data = {"ok": True, "echo": text_input, "skill": skill}

        task_obj = {
            "id": tid,
            "status": {"state": "completed", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            "artifacts": [{"parts": [{"type": "data", "data": output_data}]}],
        }
        with _TASKS_LOCK:
            _A2A_TASKS[tid] = task_obj
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": task_obj}

    if method == "tasks/get":
        tid = str(params.get("id") or "")
        with _TASKS_LOCK:
            task_obj = _A2A_TASKS.get(tid)
        if not task_obj:
            return 404, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32004, "message": f"Task not found: {tid}"}}
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": dict(task_obj)}

    if method == "tasks/cancel":
        if not is_local or (auth or {}).get("role") != "operator":
            return 403, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "A2A tasks/cancel requires direct-local operator"}}
        tid = str(params.get("id") or "")
        with _TASKS_LOCK:
            task_obj = _A2A_TASKS.get(tid)
            if not task_obj:
                return 404, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32004, "message": f"Task not found: {tid}"}}
            task_obj["status"] = {"state": "canceled", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            res = dict(task_obj)
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": res}

    return 404, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
