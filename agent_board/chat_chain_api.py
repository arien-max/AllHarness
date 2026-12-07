"""HTTP API dispatcher for Durable Conversational Chain & Wait-State Orchestrator."""
from __future__ import annotations

import json
import threading
from typing import Any

from . import chat_chain_agent_ops, chat_chain_store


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


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _qint(query: dict[str, list[str]], key: str, default: int = 0) -> int:
    try:
        return int(_q(query, key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    chains = getattr(board, "chains", None)
    if chains is None:
        return _json(503, {"ok": False, "error": "链路任务管理器未初始化"})

    if method in ("GET", "HEAD"):
        if route == "/_board/api/chat/chains/templates":
            return _json(200, chains.templates_payload())
        if route == "/_board/api/chat/chains/targets":
            return _json(200, chat_chain_agent_ops.list_waitable_targets(board))
        if route == "/_board/api/chat/chains/detail":
            rid = _qint(query, "id", 0)
            run = chains.get_run(rid)
            if not run:
                return _json(404, {"ok": False, "error": f"链路 #{rid} 不存在"})
            return _json(200, {"ok": True, "chain": run})
        if route == "/_board/api/chat/chains":
            cid = _qint(query, "chatId", 0)
            active_only = _q(query, "activeOnly", "0").lower() in ("1", "true", "yes")
            limit = max(1, min(100, _qint(query, "limit", 30)))
            items = chains.list_runs(chat_id=cid, active_only=active_only, limit=limit)
            active_run = chains.get_active_run(cid) if cid > 0 else None
            return _json(200, {"ok": True, "items": items, "activeChain": active_run})
        return _json(404, {"ok": False, "error": "未知链路查询接口"})

    if method != "POST":
        return _json(405, {"ok": False, "error": "不支持的请求方法"})

    role = str(auth.get("role") or "")
    if not is_local or role != "operator":
        return _json(403, {"ok": False, "error": "操控链路任务需要本机 operator 权限"})

    payload = _parse_json(body)
    actor = str(payload.get("actor") or payload.get("agent") or "operator").strip()[:80] or "operator"
    rid = int(payload.get("runId") or payload.get("id") or 0)

    try:
        if route == "/_board/api/chat/chains/create":
            run = chains.create_run(
                chat_id=int(payload.get("chatId") or 0),
                title=str(payload.get("title") or ""),
                steps=payload.get("steps") if isinstance(payload.get("steps"), list) else [],
                actor=actor,
                auto_start=bool(payload.get("autoStart", True)),
                harness=str(payload.get("harness") or ""),
                cwd=str(payload.get("cwd") or ""),
                project_key=str(payload.get("projectKey") or ""),
                model=str(payload.get("model") or ""),
            )
            return _json(200, {"ok": True, "chain": run})

        if route == "/_board/api/chat/chains/quick":
            run = chains.quick_wait_and_send(
                chat_id=int(payload.get("chatId") or 0),
                wait_step=payload.get("waitStep") if isinstance(payload.get("waitStep"), dict) else {},
                next_prompt=str(payload.get("nextPrompt") or payload.get("prompt") or ""),
                title=str(payload.get("title") or ""),
                actor=actor,
                harness=str(payload.get("harness") or ""),
                cwd=str(payload.get("cwd") or ""),
                project_key=str(payload.get("projectKey") or ""),
                model=str(payload.get("model") or ""),
            )
            return _json(200, {"ok": True, "chain": run})

        if route == "/_board/api/chat/chains/start":
            return _json(200, {"ok": True, "chain": chains.start_run(rid, actor=actor)})
        if route == "/_board/api/chat/chains/pause":
            return _json(200, {"ok": True, "chain": chains.pause_run(rid, actor=actor)})
        if route == "/_board/api/chat/chains/resume":
            return _json(200, {"ok": True, "chain": chains.resume_run(rid, actor=actor)})
        if route == "/_board/api/chat/chains/skip":
            return _json(200, {"ok": True, "chain": chains.skip_current_step(rid, reason=str(payload.get("reason") or ""), actor=actor)})
        if route == "/_board/api/chat/chains/retry":
            return _json(200, {"ok": True, "chain": chains.retry_step(rid, step_id=int(payload.get("stepId") or 0), actor=actor)})
        if route == "/_board/api/chat/chains/approve":
            return _json(200, {
                "ok": True,
                "chain": chains.approve_gate(
                    rid,
                    decision=str(payload.get("decision") or "approve"),
                    note=str(payload.get("note") or ""),
                    override_next_prompt=str(payload.get("overrideNextPrompt") or ""),
                    actor=actor,
                ),
            })
        if route == "/_board/api/chat/chains/cancel":
            return _json(200, {"ok": True, "chain": chains.cancel_run(rid, actor=actor)})

        if route == "/_board/api/chat/chains/step/add":
            step_spec = payload.get("step") if isinstance(payload.get("step"), dict) else payload
            return _json(200, {"ok": True, "chain": chains.append_step(rid, step_spec)})
        if route == "/_board/api/chat/chains/step/update":
            sid = int(payload.get("stepId") or 0)
            patch = payload.get("patch") if isinstance(payload.get("patch"), dict) else payload
            return _json(200, {"ok": True, "chain": chains.update_step(rid, sid, patch)})
        if route == "/_board/api/chat/chains/step/delete":
            sid = int(payload.get("stepId") or 0)
            return _json(200, {"ok": True, "chain": chains.delete_step(rid, sid)})
        if route == "/_board/api/chat/chains/step/reorder":
            order = payload.get("orderedStepIds") if isinstance(payload.get("orderedStepIds"), list) else []
            return _json(200, {"ok": True, "chain": chains.reorder_steps(rid, [int(x) for x in order])})

        if route == "/_board/api/chat/chains/wait-agent":
            cfg = dict(payload)
            cfg["timeoutSec"] = max(0.2, min(120.0, float(cfg.get("timeoutSec") or 30.0)))
            res = chat_chain_agent_ops.wait_agent_targets(
                {"id": 0, "kind": "wait_agent", "config": cfg},
                {"board": board, "actor": actor},
                cancel_event=threading.Event(),
            )
            return _json(200, res)

        return _json(404, {"ok": False, "error": "未知链路操作接口"})
    except ValueError as exc:
        return _json(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        return _json(500, {"ok": False, "error": chat_chain_store.redact_text(str(exc)) or type(exc).__name__})
