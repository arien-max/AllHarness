"""Compact dispatcher for AllHarness P0-P2 feature endpoints.

Keeps ``api.py`` well under the 2200-line ceiling while routing hooks,
turn snapshots, diff review comments, PR bridge, remote approval management,
and integration guides cleanly.
"""
from __future__ import annotations

from typing import Any


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    if route == "/_board/api/liveness":
        from . import liveness
        return liveness.dispatch(method, route, query, body, auth, is_local, board)
    if route.startswith("/_board/api/hooks"):
        from . import hooks
        return hooks.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/snapshots" or route.startswith("/_board/api/snapshots/"):
        from . import turn_snapshots
        return turn_snapshots.dispatch(method, route, query, body, auth, is_local, board)
    if route.startswith("/_board/api/diff-comments") or route.startswith("/_board/api/pr/"):
        from . import pr_bridge
        return pr_bridge.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/remote-approval" or route.startswith("/_board/api/remote-approval/"):
        from . import remote_approval
        return remote_approval.dispatch(method, route, query, body, auth, is_local, board)
    if route.startswith("/_board/api/integrations/"):
        from . import integrations
        return integrations.dispatch(method, route, query, body, auth, is_local, board)
    if (
        route == "/_board/api/ops-logs"
        or route.startswith("/_board/api/ops-logs/")
        or route == "/_board/api/release-intel"
        or route.startswith("/_board/api/release-intel/")
    ):
        from . import ops_journal
        return ops_journal.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/usage" or route.startswith("/_board/api/usage/"):
        from . import usage_api
        return usage_api.dispatch(method, route, query, None, body, auth, is_local, board)
    if route == "/_board/api/receipts":
        from . import mutation_receipts
        return mutation_receipts.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/runtime-requests" or route.startswith("/_board/api/runtime-requests/"):
        from . import runtime_requests
        return runtime_requests.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/worktrees/ports":
        from . import worktree_ports
        return worktree_ports.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/pairing/stream-ticket":
        from . import pairing
        return pairing.dispatch_ticket_route(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/automations" or route.startswith("/_board/api/automations/"):
        from . import automations
        return automations.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/extensions/kill":
        from . import extensions
        return extensions.dispatch_kill_route(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/autonomy" or route.startswith("/_board/api/autonomy/"):
        from . import autonomy_api
        return autonomy_api.dispatch(method, route, query, body, auth, is_local, board)
    if route == "/_board/api/chat/messages" and method in ("GET", "HEAD"):
        from .api_auth import _json

        if str(auth.get("role") or "") != "operator":
            return _json(403, {"ok": False, "error": "查看 CLI 聊天消息需要 operator 权限"})

        def _qint(key: str, default: int = 0) -> int:
            try:
                return int((query.get(key) or [str(default)])[0] or default)
            except (TypeError, ValueError):
                return default

        cid = _qint("id", 0) or _qint("chatId", 0)
        res = board.get_acp_chat_messages(
            cid,
            before_id=_qint("beforeId", 0),
            after_id=_qint("afterId", 0),
            around_id=_qint("aroundId", 0),
            limit=max(1, min(200, _qint("limit", 80) or 80)),
        )
        return _json(200 if res.get("ok") else 404, res)
    if route.startswith("/_board/api/mesh/"):
        import json as _json
        from . import agent_mesh
        payload = {}
        if method not in ("GET", "HEAD") and body:
            try:
                parsed = _json.loads(body)
            except Exception:
                err_b = _json.dumps({"ok": False, "error": "invalid JSON object"}).encode("utf-8")
                return 400, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err_b))}, err_b
            if not isinstance(parsed, dict):
                err_b = _json.dumps({"ok": False, "error": "JSON object required"}).encode("utf-8")
                return 400, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err_b))}, err_b
            payload = parsed
        return agent_mesh.dispatch_http(method, route, query, payload, auth, is_local, board)
    return None
