"""Agent Client Protocol (ACP v1) JSON-RPC 2.0 stdio server for AllHarness.

Allows any ACP-compatible editor (Zed, JetBrains, Neovim) to connect directly
to AllHarness via ``allharness acp-serve`` without editor-specific plugins.
Supports ``initialize``, ``authenticate``, ``session/new``, ``session/load``,
``session/set_mode`` (``plan`` | ``code`` | ``review``), ``session/prompt``,
``session/cancel``, and ``session/close``, streaming ``session/update`` notices.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import uuid
from typing import Any, Callable

from . import env_compat, evidence_ledger, git_provenance, repo_context

ACP_PROTOCOL_VERSION = 1
VALID_MODES = ("plan", "code", "review")


def _extract_prompt_text(params: dict[str, Any]) -> str:
    prompt = params.get("prompt")
    if isinstance(prompt, str):
        return prompt.strip()
    if isinstance(prompt, list):
        parts: list[str] = []
        for blk in prompt:
            if isinstance(blk, dict) and blk.get("type") == "text":
                parts.append(str(blk.get("text") or ""))
            elif isinstance(blk, str):
                parts.append(blk)
        return "\n".join(parts).strip()
    return str(params.get("text") or "").strip()


class AcpServerSession:
    """In-process ACP v1 JSON-RPC 2.0 server dispatcher."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        board: Any = None,
        emit_fn: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.workspace_root = Path(workspace_root).resolve()
        self.board = board
        self._emit = emit_fn
        self.initialized = False
        self.sessions: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def _notify(self, session_id: str, update: dict[str, Any]) -> None:
        if callable(self._emit):
            self._emit({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": session_id, "update": update},
            })

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def handle_request(self, raw: bytes | str | dict[str, Any]) -> dict[str, Any] | None:
        if isinstance(raw, (bytes, str)):
            try:
                req = json.loads(raw)
            except Exception:
                return self._err(None, -32700, "Parse error")
        else:
            req = raw
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            return self._err(req.get("id") if isinstance(req, dict) else None, -32600, "Invalid Request")

        method = req["method"]
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        has_id = "id" in req
        req_id = req.get("id")

        if not has_id:
            if method == "session/cancel":
                sid = str(params.get("sessionId") or "")
                with self._lock:
                    ev = self._cancel_events.get(sid)
                if ev:
                    ev.set()
            return None

        if method == "initialize":
            self.initialized = True
            return self._ok(req_id, {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "agentInfo": {
                    "name": "allharness-acp-server",
                    "title": "AllHarness Control Plane",
                    "version": env_compat.VERSION,
                },
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {"image": False, "embeddedContext": True},
                    "modes": {
                        "availableModes": [
                            {"id": "plan", "name": "Plan & Context Pack"},
                            {"id": "code", "name": "Coordinated Code & Claim"},
                            {"id": "review", "name": "Independent Review & Provenance"},
                        ]
                    },
                },
                "authMethods": [],
            })

        if method == "authenticate":
            return self._ok(req_id, {"authenticated": True})

        if not self.initialized:
            return self._err(req_id, -32002, "Server not initialized")

        if method == "session/new":
            cwd = Path(str(params.get("cwd") or self.workspace_root)).resolve()
            mode = str(params.get("mode") or "plan").strip().lower()
            if mode not in VALID_MODES:
                mode = "plan"
            sid = "acp-" + uuid.uuid4().hex[:12]
            with self._lock:
                self.sessions[sid] = {
                    "id": sid,
                    "cwd": str(cwd),
                    "mode": mode,
                    "history": [],
                }
                self._cancel_events[sid] = threading.Event()
            return self._ok(req_id, {
                "sessionId": sid,
                "modes": {"currentModeId": mode, "availableModes": [{"id": m, "name": m.title()} for m in VALID_MODES]},
            })

        if method == "session/load":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                sess = self.sessions.get(sid)
            if not sess:
                return self._err(req_id, -32004, f"Unknown session: {sid}")
            return self._ok(req_id, {"sessionId": sid, "modes": {"currentModeId": sess["mode"]}})

        if method == "session/set_mode":
            sid = str(params.get("sessionId") or "")
            mode = str(params.get("modeId") or params.get("mode") or "").strip().lower()
            if mode not in VALID_MODES:
                return self._err(req_id, -32602, f"Unsupported mode: {mode}")
            with self._lock:
                sess = self.sessions.get(sid)
                if not sess:
                    return self._err(req_id, -32004, f"Unknown session: {sid}")
                sess["mode"] = mode
            self._notify(sid, {"sessionUpdate": "current_mode_update", "currentModeId": mode})
            return self._ok(req_id, {"currentModeId": mode})

        if method == "session/cancel":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                ev = self._cancel_events.get(sid)
            if ev:
                ev.set()
            return self._ok(req_id, {"cancelled": True})

        if method == "session/close":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                self.sessions.pop(sid, None)
                self._cancel_events.pop(sid, None)
            return self._ok(req_id, {"closed": True})

        if method == "session/prompt":
            sid = str(params.get("sessionId") or "")
            with self._lock:
                sess = self.sessions.get(sid)
                ev = self._cancel_events.get(sid)
            if not sess:
                return self._err(req_id, -32004, f"Unknown session: {sid}")
            if ev:
                ev.clear()

            prompt_text = _extract_prompt_text(params)
            if not prompt_text:
                return self._err(req_id, -32602, "Prompt text is required")

            mode = sess["mode"]
            cwd = Path(sess["cwd"])
            self._notify(sid, {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": f"[AllHarness:{mode}] Packing context and checking coordination state..."},
            })
            if ev and ev.is_set():
                return self._ok(req_id, {"stopReason": "cancelled"})

            tool_id = "tc-" + uuid.uuid4().hex[:8]
            self._notify(sid, {
                "sessionUpdate": "tool_call",
                "toolCallId": tool_id,
                "title": "allharness_context_pack",
                "status": "in_progress",
            })
            pack = repo_context.build_context_pack(cwd, prompt_text, budget_tokens=1800, board=self.board)
            self._notify(sid, {
                "sessionUpdate": "tool_call_update",
                "toolCallId": tool_id,
                "status": "completed",
            })
            if ev and ev.is_set():
                return self._ok(req_id, {"stopReason": "cancelled"})

            reply_parts: list[str] = []
            if pack.get("ok"):
                reply_parts.append(str(pack.get("markdown") or ""))
            else:
                reply_parts.append(f"Context pack error: {pack.get('error')}")

            if mode == "code" and self.board is not None and pack.get("suggestedScope"):
                claim_res = self.board.claim(
                    agent="acp-editor",
                    title=prompt_text[:80],
                    scope=list(pack.get("suggestedScope") or [])[:4],
                )
                reply_parts.append("\n## Coordination Claim\n" + json.dumps(claim_res, ensure_ascii=False))
            elif mode == "review":
                prov = git_provenance.verify_git_provenance(cwd, commit_range="HEAD")
                chain_info = evidence_ledger.verify_chain(self.board.storage) if (self.board is not None and hasattr(self.board, "storage")) else {"valid": True, "empty": True}
                reply_parts.append(
                    "\n## Independent Review & Provenance\n"
                    + f"- Git Provenance (`refs/notes/allharness`): `valid={prov.get('valid')}`\n"
                    + f"- Local Evidence Chain: `valid={chain_info.get('valid')}`"
                )

            final_text = "\n".join(reply_parts).strip()
            sess["history"].append({"prompt": prompt_text, "mode": mode, "reply": final_text})
            self._notify(sid, {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": final_text},
            })
            return self._ok(req_id, {"stopReason": "end_turn"})

        return self._err(req_id, -32601, f"Method not found: {method}")


def serve_stdio(workspace_root: str | Path = ".", *, board: Any = None) -> int:
    """Run the ACP v1 stdio JSON-RPC server loop."""
    write_lock = threading.Lock()

    def _emit(msg: dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False) + "\n"
        with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    srv = AcpServerSession(workspace_root, board=board, emit_fn=_emit)
    for raw_line in sys.stdin:
        text = raw_line.strip()
        if not text:
            continue
        resp = srv.handle_request(text)
        if resp is not None:
            _emit(resp)
    return 0
