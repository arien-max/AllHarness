"""HTTP API dispatcher and MCP tool definitions for AllHarness Autonomy Engine."""
from __future__ import annotations

import json
from typing import Any

from . import autonomy_engine, autonomy_store


def _json_resp(status: int, obj: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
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


_VIEWER_MISSION_KEYS = frozenset({
    "id", "title", "project", "status", "strategy", "generation", "metrics",
    "summary", "createdAt", "updatedAt", "startedAt", "finishedAt",
})
_VIEWER_NODE_KEYS = frozenset({
    "id", "missionId", "key", "title", "role", "dispatchMode", "harness",
    "isolation", "priority", "dependsOn", "scope", "status", "assignedAgent",
    "attempt", "reworkRound", "outputSummary", "createdAt", "updatedAt",
    "startedAt", "finishedAt",
})
_VIEWER_BB_KEYS = frozenset({
    "id", "missionId", "nodeKey", "author", "entryType", "topic",
    "confidence", "body", "provenance", "createdAt",
})
_VIEWER_EVENT_KEYS = frozenset({
    "id", "missionId", "nodeKey", "eventType", "actor", "createdAt",
})


def _redact_mission_for_viewer(mission: dict[str, Any], nodes: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    m_view = {k: v for k, v in mission.items() if k in _VIEWER_MISSION_KEYS}
    n_views = [{k: v for k, v in n.items() if k in _VIEWER_NODE_KEYS} for n in nodes]
    return m_view, n_views


def _redact_bb_for_viewer(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in x.items() if k in _VIEWER_BB_KEYS} for x in items]


def _redact_events_for_viewer(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in x.items() if k in _VIEWER_EVENT_KEYS} for x in items]


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    storage = board.storage
    if not auth or auth.get("role") not in ("operator", "viewer"):
        return _json_resp(403, {"ok": False, "error": "authenticated session required"})

    is_local_op = bool(is_local and auth.get("role") == "operator")
    actor = str(auth.get("actor") or auth.get("role") or "operator")

    try:
        # ── Missions collection ──
        if route == "/_board/api/autonomy/missions" and method in ("GET", "HEAD"):
            st = str((query.get("status") or [""])[0] or "").strip()
            proj = str((query.get("project") or [""])[0] or "").strip()
            lim = int((query.get("limit") or ["30"])[0] or 30)
            off = int((query.get("offset") or ["0"])[0] or 0)
            items = autonomy_store.list_missions(storage, status=st, project=proj, limit=lim, offset=off)
            if not is_local_op:
                items = [{k: v for k, v in m.items() if k in _VIEWER_MISSION_KEYS} for m in items]
            return _json_resp(200, {"ok": True, "items": items, "total": len(items)})

        if route == "/_board/api/autonomy/missions" and method == "POST":
            if not is_local_op:
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            title = str(data.get("title") or "").strip()
            goal = str(data.get("goal") or title).strip()
            if not title and not goal:
                return _json_resp(400, {"ok": False, "error": "title 或 goal 不能为空"})
            nodes = data.get("nodes")
            if not isinstance(nodes, list) or not nodes:
                return _json_resp(400, {"ok": False, "error": "nodes 必须为非空数组"})
            project = str(data.get("project") or getattr(board, "default_project", "") or "default").strip()
            mission, created_nodes = autonomy_store.create_mission(
                storage,
                title=title or goal[:100],
                goal=goal,
                project=project,
                nodes=nodes,
                strategy=str(data.get("strategy") or "hybrid_dag"),
                created_by=str(data.get("actor") or actor),
                budget=data.get("budget") if isinstance(data.get("budget"), dict) else None,
                policy=data.get("policy") if isinstance(data.get("policy"), dict) else None,
                auto_start=bool(data.get("autoStart", True)),
            )
            mgr = autonomy_engine.autonomy_manager(board)
            mgr._publish("autonomy.mission_created", mission["id"], {"status": mission["status"]})
            return _json_resp(201, {"ok": True, "mission": mission, "nodes": created_nodes})

        # ── Pull worker endpoints ──
        if route == "/_board/api/autonomy/work/claim" and method == "POST":
            if not is_local_op:
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            mgr = autonomy_engine.autonomy_manager(board)
            res = mgr.claim_next_work(
                str(data.get("agent") or data.get("agentName") or actor),
                mission_id=str(data.get("missionId") or ""),
                roles=data.get("roles") if isinstance(data.get("roles"), list) else None,
                lease_sec=float(data.get("leaseSec") or 300.0),
            )
            return _json_resp(200, res)

        if route == "/_board/api/autonomy/work/heartbeat" and method == "POST":
            if not is_local_op:
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            mgr = autonomy_engine.autonomy_manager(board)
            res = mgr.heartbeat_work(
                str(data.get("nodeId") or ""),
                int(data.get("fenceToken") or 0),
                lease_sec=float(data.get("leaseSec") or 300.0),
            )
            return _json_resp(200, res)

        if route == "/_board/api/autonomy/work/submit" and method == "POST":
            if not is_local_op:
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            mgr = autonomy_engine.autonomy_manager(board)
            res = mgr.submit_work(
                str(data.get("nodeId") or ""),
                int(data.get("fenceToken") or 0),
                actor=str(data.get("actor") or data.get("agent") or actor),
                status=str(data.get("status") or "completed"),
                summary=str(data.get("summary") or ""),
                output=data.get("output") if isinstance(data.get("output"), dict) else None,
                findings=data.get("findings") if isinstance(data.get("findings"), list) else None,
                verdict=str(data.get("verdict") or ""),
                error=str(data.get("error") or ""),
            )
            return _json_resp(200, res)

        # ── Mission-scoped routes: /_board/api/autonomy/missions/<id>[/sub] ──
        if route.startswith("/_board/api/autonomy/missions/"):
            rest = route[len("/_board/api/autonomy/missions/"):]
            parts = [p for p in rest.split("/") if p]
            if not parts:
                return _json_resp(404, {"ok": False, "error": "mission id required"})
            mid = parts[0]
            sub = parts[1] if len(parts) > 1 else ""

            if not sub and method in ("GET", "HEAD"):
                m = autonomy_store.get_mission(storage, mid)
                if not m:
                    return _json_resp(404, {"ok": False, "error": f"mission {mid} not found"})
                ns = autonomy_store.list_nodes(storage, mid)
                bb = autonomy_store.query_blackboard(storage, mid, limit=20)
                if not is_local_op:
                    m, ns = _redact_mission_for_viewer(m, ns)
                    bb = _redact_bb_for_viewer(bb)
                return _json_resp(200, {"ok": True, "mission": m, "nodes": ns, "blackboard": bb})

            if sub == "control" and method == "POST":
                if not is_local_op:
                    return _json_resp(403, {"ok": False, "error": "local operator required"})
                data = json.loads(body or b"{}") if body else {}
                if not isinstance(data, dict):
                    return _json_resp(400, {"ok": False, "error": "JSON object required"})
                mgr = autonomy_engine.autonomy_manager(board)
                res = mgr.control_mission(
                    mid, str(data.get("action") or ""), data, actor=str(data.get("actor") or actor)
                )
                return _json_resp(200, res)

            if sub == "wait" and method == "POST":
                if not is_local_op:
                    return _json_resp(403, {"ok": False, "error": "local operator required"})
                data = json.loads(body or b"{}") if body else {}
                if not isinstance(data, dict):
                    return _json_resp(400, {"ok": False, "error": "JSON object required"})
                mgr = autonomy_engine.autonomy_manager(board)
                res = mgr.wait_mission(
                    mid,
                    node_keys=data.get("nodeKeys") if isinstance(data.get("nodeKeys"), list) else None,
                    wait_mode=str(data.get("waitMode") or "mission"),
                    timeout_sec=float(data.get("timeoutSec") or 30.0),
                )
                return _json_resp(200, res)

            if sub == "blackboard" and method in ("GET", "HEAD"):
                etype = str((query.get("entryType") or [""])[0] or "").strip()
                before_id = int((query.get("beforeId") or ["0"])[0] or 0)
                lim = int((query.get("limit") or ["40"])[0] or 40)
                items = autonomy_store.query_blackboard(storage, mid, entry_type=etype, before_id=before_id, limit=lim)
                if not is_local_op:
                    items = _redact_bb_for_viewer(items)
                return _json_resp(200, {"ok": True, "items": items, "total": len(items)})

            if sub == "blackboard" and method == "POST":
                if not is_local_op:
                    return _json_resp(403, {"ok": False, "error": "local operator required"})
                data = json.loads(body or b"{}") if body else {}
                if not isinstance(data, dict):
                    return _json_resp(400, {"ok": False, "error": "JSON object required"})
                entry = autonomy_store.append_blackboard(
                    storage,
                    mission_id=mid,
                    node_key=str(data.get("nodeKey") or ""),
                    author=str(data.get("author") or actor),
                    entry_type=str(data.get("entryType") or "finding"),
                    topic=str(data.get("topic") or ""),
                    confidence=str(data.get("confidence") or "verified"),
                    body=str(data.get("body") or data.get("text") or ""),
                    refs=data.get("refs") if isinstance(data.get("refs"), list) else None,
                    provenance=str(data.get("provenance") or "agent"),
                )
                autonomy_engine.autonomy_manager(board)._publish(
                    "autonomy.blackboard", mid, {"entryId": entry["id"], "entryType": entry["entryType"]}
                )
                return _json_resp(201, {"ok": True, "entry": entry})

            if sub == "events" and method in ("GET", "HEAD"):
                before_id = int((query.get("beforeId") or ["0"])[0] or 0)
                lim = int((query.get("limit") or ["50"])[0] or 50)
                items = autonomy_store.query_events(storage, mid, before_id=before_id, limit=lim)
                if not is_local_op:
                    items = _redact_events_for_viewer(items)
                return _json_resp(200, {"ok": True, "items": items, "total": len(items)})

    except PermissionError as exc:
        return _json_resp(409, {"ok": False, "code": "stale_fence_token", "error": str(exc)})
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return _json_resp(400, {"ok": False, "error": str(exc)})
    return _json_resp(404, {"ok": False, "error": "unknown autonomy endpoint"})


def build_mcp_tools(Tool, R, W, _schema, _str, _int, _bool, _arr, _ann) -> list[Any]:
    """Build Mesh & Autonomy MCP tool entries under the `mesh` toolset."""
    return [
        Tool("mesh_ask", "Ask Mesh Worker & Wait Reply", "mesh",
             "Send a blocking question to a specific Mesh target (dispatch:<id> / chat:<id> / agent:<name>) and wait zero-polling for a reply.",
             _schema({
                 "to": _str(min_len=1, max_len=120),
                 "body": _str(min_len=1, max_len=16000),
                 "subject": _str(max_len=160),
                 "timeoutSec": _int(minimum=1, maximum=300),
             }, "to", "body"),
             W, _ann(), ("board", "POST", "/_board/api/mesh/ask")),
        Tool("mesh_cancel", "Cancel Mesh Dispatch", "mesh",
             "Cancel a queued, running, or interrupted Mesh dispatch and stop its bound chat session.",
             _schema({
                 "dispatchId": _str(min_len=1, max_len=64),
                 "reason": _str(max_len=300),
             }, "dispatchId"),
             W, _ann(destructive=True), ("board", "POST", "/_board/api/mesh/cancel")),
        Tool("autonomy_mission_create", "Create Autonomous Multi-Agent Mission", "mesh",
             "Create and optionally start a durable hybrid Push+Pull DAG mission with scope isolation, verifyCmds, and independent review gates.",
             _schema({
                 "title": _str(min_len=1, max_len=160),
                 "goal": _str(min_len=1, max_len=8000),
                 "project": _str(max_len=120),
                 "nodes": _arr({"type": "object"}, min_items=1, max_items=64),
                 "budget": {"type": "object"},
                 "policy": {"type": "object"},
                 "autoStart": _bool(),
             }, "title", "nodes"),
             W, _ann(open_world=True), ("board", "POST", "/_board/api/autonomy/missions")),
        Tool("autonomy_mission_list", "List Autonomous Missions", "mesh",
             "List autonomous multi-agent missions with status/project filters and pagination.",
             _schema({
                 "status": _str(max_len=32),
                 "project": _str(max_len=120),
                 "limit": _int(minimum=1, maximum=100),
                 "offset": _int(minimum=0),
             }),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/autonomy/missions")),
        Tool("autonomy_mission_get", "Get Autonomous Mission Detail", "mesh",
             "Inspect an autonomous mission, all DAG node states, and recent Blackboard entries.",
             _schema({"missionId": _str(min_len=1, max_len=64)}, "missionId"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/autonomy/missions/{missionId}")),
        Tool("autonomy_mission_control", "Control Autonomous Mission", "mesh",
             "Start, pause, resume, cancel, steer, add_node, retry_node, skip_node, or approve_gate on an autonomous mission.",
             _schema({
                 "missionId": _str(min_len=1, max_len=64),
                 "action": _str(enum=["start", "resume", "pause", "cancel", "steer", "add_node", "retry_node", "skip_node", "approve_gate"]),
                 "nodeKey": _str(max_len=64),
                 "text": _str(max_len=8000),
                 "decision": _str(enum=["approve", "retry", "skip", "reject"]),
                 "node": {"type": "object"},
             }, "missionId", "action"),
             W, _ann(idempotent=False), ("board", "POST", "/_board/api/autonomy/missions/{missionId}/control")),
        Tool("autonomy_mission_wait", "Wait for Autonomous Mission", "mesh",
             "Zero-polling Condition wait until an autonomous mission or target nodes settle or open a human gate.",
             _schema({
                 "missionId": _str(min_len=1, max_len=64),
                 "nodeKeys": _arr(_str(min_len=1, max_len=64), max_items=32),
                 "waitMode": _str(enum=["mission", "all", "any"]),
                 "timeoutSec": _int(minimum=1, maximum=300),
             }, "missionId"),
             W, _ann(read_only=True), ("board", "POST", "/_board/api/autonomy/missions/{missionId}/wait")),
        Tool("autonomy_blackboard_post", "Post to Mission Blackboard", "mesh",
             "Append a secret-redacted finding, decision, artifact, or steering note to a mission's shared Blackboard.",
             _schema({
                 "missionId": _str(min_len=1, max_len=64),
                 "nodeKey": _str(max_len=64),
                 "entryType": _str(enum=["finding", "decision", "artifact", "steering", "question"]),
                 "topic": _str(max_len=160),
                 "body": _str(min_len=1, max_len=8000),
             }, "missionId", "body"),
             W, _ann(), ("board", "POST", "/_board/api/autonomy/missions/{missionId}/blackboard")),
        Tool("autonomy_blackboard_read", "Read Mission Blackboard", "mesh",
             "Read paginated shared Blackboard entries for an autonomous mission.",
             _schema({
                 "missionId": _str(min_len=1, max_len=64),
                 "entryType": _str(max_len=32),
                 "beforeId": _int(minimum=0),
                 "limit": _int(minimum=1, maximum=100),
             }, "missionId"),
             R, _ann(read_only=True, idempotent=True), ("board", "GET", "/_board/api/autonomy/missions/{missionId}/blackboard")),
        Tool("autonomy_work_claim", "Claim Next Autonomous Pull Node", "mesh",
             "Atomically claim the highest-priority conflict-free ready node for a connected pull-mode agent, returning a fencing token and lease.",
             _schema({
                 "agent": _str(min_len=1, max_len=80),
                 "missionId": _str(max_len=64),
                 "roles": _arr(_str(max_len=32), max_items=8),
                 "leaseSec": _int(minimum=30, maximum=1800),
             }, "agent"),
             W, _ann(), ("board", "POST", "/_board/api/autonomy/work/claim")),
        Tool("autonomy_work_heartbeat", "Heartbeat Autonomous Pull Lease", "mesh",
             "Extend the lease on a claimed autonomous node using its monotonic fenceToken.",
             _schema({
                 "nodeId": _str(min_len=1, max_len=64),
                 "fenceToken": _int(minimum=1),
                 "leaseSec": _int(minimum=30, maximum=1800),
             }, "nodeId", "fenceToken"),
             W, _ann(idempotent=True), ("board", "POST", "/_board/api/autonomy/work/heartbeat")),
        Tool("autonomy_work_submit", "Submit Autonomous Pull Node Result", "mesh",
             "Submit a claimed pull node's output/verdict with fenceToken to trigger gateway verification, review, and downstream DAG unlocking.",
             _schema({
                 "nodeId": _str(min_len=1, max_len=64),
                 "fenceToken": _int(minimum=1),
                 "status": _str(enum=["completed", "failed"]),
                 "summary": _str(max_len=8000),
                 "verdict": _str(enum=["APPROVE", "REQUEST_CHANGES", "ESCALATE"]),
                 "findings": _arr(_str(max_len=500), max_items=15),
                 "error": _str(max_len=1000),
             }, "nodeId", "fenceToken"),
             W, _ann(), ("board", "POST", "/_board/api/autonomy/work/submit")),
    ]
