from __future__ import annotations

import json

from .collaboration import manager
from .collaboration_store import Conflict


def dispatch(method, route, query, body, auth, is_local, board):
    def reply(status, data):
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Content-Length": str(len(encoded))}, encoded

    if not is_local or auth.get("role") != "operator":
        return reply(403, {"ok": False, "error": "专家配置和群聊执行仅允许本机 operator"})
    try:
        service = manager(board)
        if method in ("GET", "HEAD"):
            include_archived = str(query.get("includeArchived", [""])[0]).lower() in ("1", "true", "yes")
            if route == "/_board/api/collaboration":
                lite = str(query.get("lite", [""])[0]).lower() in ("1", "true", "yes")
                room_id = str(query.get("roomId", [""])[0] or "")
                limit = max(1, min(200, int(query.get("limit", [100])[0]))) if lite else 100
                return reply(200, dict(ok=True, **service.catalog(lite=lite, room_id=room_id, include_archived=include_archived, limit=limit)))
            if route == "/_board/api/collaboration/options":
                return reply(200, dict(ok=True, **service.options()))
            if route == "/_board/api/collaboration/room":
                after = max(0, int(query.get("after", [0])[0]))
                before = max(0, int(query.get("before", [0])[0]))
                tail = str(query.get("tail", [""])[0]).lower() in ("1", "true", "yes")
                limit = max(1, min(200, int(query.get("limit", [100])[0])))
                return reply(200, dict(ok=True, **service.detail(
                    query.get("id", [""])[0], after=after, before=before, tail=tail, limit=limit, include_archived=include_archived)))
            if route == "/_board/api/collaboration/runs":
                room_id = str(query.get("roomId", [""])[0] or "")
                offset = max(0, int(query.get("offset", [0])[0]))
                limit = max(1, min(100, int(query.get("limit", [20])[0])))
                return reply(200, dict(ok=True, **service.list_runs(room_id, offset=offset, limit=limit, include_archived=include_archived)))
            if route == "/_board/api/collaboration/run":
                return reply(200, dict(ok=True, run=service.run_detail(query.get("id", [""])[0])))
            if route == "/_board/api/collaboration/run-context":
                return reply(200, dict(ok=True, context=service.get_run_context(
                    query.get("runId", [""])[0] or query.get("id", [""])[0],
                    room_id=str(query.get("roomId", [""])[0] or ""),
                )))
            if route == "/_board/api/collaboration/memory":
                return reply(200, dict(ok=True, **service.get_memory(query.get("roomId", [""])[0])))
        if method != "POST":
            return reply(405, {"ok": False, "error": "method not allowed"})
        if len(body) > 65536:
            return reply(413, {"ok": False, "error": "请求不能超过 64KB"})
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("请求必须为 JSON 对象")
        operations = {
            "/_board/api/collaboration/expert": ("expert", service.save_expert),
            "/_board/api/collaboration/experts/sync-harnesses": ("sync", service.sync_local_harnesses),
            "/_board/api/collaboration/expert/generate-prompt": ("generated", service.generate_expert_prompt),
            "/_board/api/collaboration/room": ("room", service.save_room),
            "/_board/api/collaboration/room/project": ("room", service.bind_room_project),
            "/_board/api/collaboration/room/generate-instructions": ("generated", service.generate_room_instructions),
            "/_board/api/collaboration/send": ("run", service.submit),
            "/_board/api/collaboration/resend": ("run", service.resend),
            "/_board/api/collaboration/control": ("run", service.control),
            "/_board/api/collaboration/archive": ("item", service.archive),
            "/_board/api/collaboration/memory/compress": ("result", service.compress_memory),
            "/_board/api/collaboration/memory/update": ("result", service.update_memory),
            "/_board/api/collaboration/context/preview": ("preview", service.preview_context),
            "/_board/api/collaboration/review/write-back": ("writeBack", service.write_back_review),
        }
        operation = operations.get(route)
        if operation:
            key, fn = operation
            return reply(200, {"ok": True, key: fn(payload)})
        return reply(404, {"ok": False, "error": "unknown collaboration endpoint"})
    except Conflict as exc:
        return reply(409, {"ok": False, "error": str(exc)})
    except (ValueError, TypeError, KeyError) as exc:
        return reply(400, {"ok": False, "error": str(exc)})
    except RuntimeError as exc:
        return reply(502, {"ok": False, "error": str(exc)})
