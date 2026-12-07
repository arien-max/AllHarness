"""HTTP API dispatcher for Universal Multi-Project Agent Traces (/_board/api/traces*)."""
from __future__ import annotations

import json
from typing import Any

from . import env_compat, trace_store


def _reply(status: int, data: dict[str, Any]):
    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return (
        status,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
        },
        encoded,
    )


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _q_int(query: dict[str, list[str]], key: str, default: int, lo: int, hi: int) -> int:
    try:
        val = int(_q(query, key, str(default)))
        return max(lo, min(hi, val))
    except (TypeError, ValueError):
        return default


def _parse_json(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _build_guide(project: str, gateway: str = env_compat.DEFAULT_STANDALONE_URL) -> dict[str, Any]:
    proj = trace_store.norm_project_key(project or "my-project")
    ingest_url = f"{gateway}/_board/api/traces/ingest"
    sample = {
        "project": proj,
        "traceId": "tr_demo_001",
        "scope": "assistant",
        "model": "gpt-4o",
        "status": "completed",
        "actor": {
            "userId": "1001",
            "username": "alice",
            "displayName": "Alice",
            "role": "operator",
        },
        "message": "Summarize today's deployment logs",
        "answer": "All 3 services are healthy.",
        "durationMs": 1240,
        "metrics": {"rounds": 2, "calls": 1, "failed": 0, "coercions": 0},
    }
    sample_json = json.dumps(sample, ensure_ascii=False, indent=2)
    curl = (
        f'curl -X POST "{ingest_url}" \\\n'
        f'  -H "Content-Type: application/json" \\\n'
        f'  -H "X-AllHarness-Project: {proj}" \\\n'
        f'  -H "X-AllHarness-Project-Token: $(cat .allharness/gateway-token)" \\\n'
        f"  -d '{json.dumps(sample, ensure_ascii=False)}'"
    )
    py_snippet = (
        "import json, urllib.request\n"
        f"url = {ingest_url!r}\n"
        "token = open('.allharness/gateway-token', encoding='utf-8').read().strip()\n"
        f"payload = {sample_json}\n"
        "req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), method='POST')\n"
        "req.add_header('Content-Type', 'application/json')\n"
        f"req.add_header('X-AllHarness-Project', {proj!r})\n"
        "req.add_header('X-AllHarness-Project-Token', token)\n"
        "with urllib.request.urlopen(req, timeout=2) as resp:\n"
        "    print(resp.read().decode('utf-8'))"
    )
    node_snippet = (
        "import fs from 'node:fs';\n"
        "const token = fs.readFileSync('.allharness/gateway-token', 'utf8').trim();\n"
        f"await fetch({ingest_url!r}, {{\n"
        "  method: 'POST',\n"
        f"  headers: {{ 'Content-Type': 'application/json', 'X-AllHarness-Project': {proj!r}, 'X-AllHarness-Project-Token': token }},\n"
        f"  body: JSON.stringify({sample_json}),\n"
        "});"
    )
    java_snippet = (
        "// Add GatewayTraceReporter or POST JSON to /_board/api/traces/ingest\n"
        f"// Headers: X-AllHarness-Project: {proj}, X-AllHarness-Project-Token: <token from .allharness/gateway-token>\n"
        "// Fields: project, traceId, actor{userId, username, displayName, role}, scope, model, status, message, durationMs, metrics"
    )
    return {
        "ok": True,
        "project": proj,
        "ingestUrl": ingest_url,
        "queryUrl": f"{gateway}/_board/api/traces?project={proj}&page=1&pageSize=20",
        "authHeader": "X-AllHarness-Project + X-AllHarness-Project-Token (from .allharness/gateway-token) or X-Maintenance-Key (local operator)",
        "samplePayload": sample,
        "snippets": {
            "curl": curl,
            "python": py_snippet,
            "node": node_snippet,
            "java": java_snippet,
        },
    }


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    headers: Any,
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    role = str(auth.get("role") or "")
    token_project = trace_store.norm_project_key(str(auth.get("project") or ""), default="")
    is_project = role == "project"
    is_operator = role == "operator" and is_local
    storage = board.storage

    try:
        if method in ("GET", "HEAD"):
            if not is_project and role not in ("operator", "viewer"):
                return _reply(403, {"ok": False, "error": "需要有效身份认证才能读取智能体链路"})

            if route == "/_board/api/traces":
                req_proj = _q(query, "project", "").strip()
                if is_project:
                    if req_proj and req_proj.lower() != "all" and trace_store.norm_project_key(req_proj) != token_project:
                        return _reply(403, {"ok": False, "error": f"项目令牌只能读取 {token_project} 的链路"})
                    proj = token_project
                else:
                    proj = req_proj
                res = trace_store.query_traces(
                    storage,
                    project=proj,
                    status=_q(query, "status", ""),
                    actor=_q(query, "actor", ""),
                    q=_q(query, "q", ""),
                    scope=_q(query, "scope", ""),
                    page=_q_int(query, "page", 1, 1, 10000),
                    page_size=_q_int(query, "pageSize", 10, 1, 100),
                )
                return _reply(200, res)

            if route == "/_board/api/traces/detail":
                trace_id = _q(query, "traceId", "").strip()
                if not trace_id:
                    return _reply(400, {"ok": False, "error": "缺少 traceId 参数"})
                req_proj = _q(query, "project", "").strip()
                if is_project:
                    if req_proj and trace_store.norm_project_key(req_proj) != token_project:
                        return _reply(403, {"ok": False, "error": f"项目令牌只能读取 {token_project} 的链路"})
                    proj = token_project
                else:
                    proj = req_proj
                detail = trace_store.get_trace(storage, trace_id, project=proj)
                if detail is None:
                    return _reply(404, {"ok": False, "error": "链路记录不存在"})
                return _reply(200, {"ok": True, "trace": detail})

            if route == "/_board/api/traces/adapters":
                if is_project:
                    return _reply(403, {"ok": False, "error": "项目令牌无权读取全局适配器配置"})
                return _reply(200, trace_store.list_adapters(storage))

            if route == "/_board/api/traces/guide":
                req_proj = _q(query, "project", "").strip()
                if is_project:
                    proj = token_project
                else:
                    proj = req_proj or str(getattr(board, "default_project", "") or "default")
                host = ""
                if hasattr(headers, "get"):
                    host = str(headers.get("Host") or "").strip()
                gw = f"http://{host}" if host and not host.startswith("http") else str(getattr(board, "gateway_url", "") or env_compat.DEFAULT_STANDALONE_URL)
                return _reply(200, _build_guide(proj, gateway=gw))

            return _reply(404, {"ok": False, "error": "unknown traces endpoint"})

        if method == "POST":
            payload = _parse_json(body)

            if route == "/_board/api/traces/ingest":
                if not (is_operator or is_project):
                    return _reply(403, {"ok": False, "error": "需要本机 operator 会话或有效项目令牌才能上报链路"})

                raw_items = payload.get("items") if isinstance(payload.get("items"), list) else None
                if is_project:
                    supplied_top = str(payload.get("project") or "").strip()
                    if supplied_top and trace_store.norm_project_key(supplied_top) != token_project:
                        return _reply(403, {"ok": False, "error": f"项目令牌只能为 {token_project} 上报链路"})
                    if raw_items is not None:
                        for item in raw_items:
                            if isinstance(item, dict):
                                item_proj = str(item.get("project") or "").strip()
                                if item_proj and trace_store.norm_project_key(item_proj) != token_project:
                                    return _reply(403, {"ok": False, "error": f"项目令牌只能为 {token_project} 上报链路"})
                                item["project"] = token_project
                    proj = token_project
                else:
                    proj = str(payload.get("project") or getattr(board, "default_project", "") or "default")

                if raw_items is not None:
                    res = trace_store.ingest_batch(storage, proj, raw_items)
                    return _reply(200, res)
                saved = trace_store.upsert_trace(storage, proj, payload)
                return _reply(200, {"ok": True, "ingested": 1, "trace": saved})

            if not is_operator:
                return _reply(403, {"ok": False, "error": "需要本机 operator 会话才能管理适配器"})

            if route == "/_board/api/traces/adapters":
                action = str(payload.get("action") or "save").strip().lower()
                if action == "delete":
                    return _reply(200, trace_store.delete_adapter(storage, str(payload.get("project") or "")))
                return _reply(200, trace_store.upsert_adapter(storage, payload))

            if route == "/_board/api/traces/adapters/sync":
                proj = str(payload.get("project") or getattr(board, "default_project", "") or "").strip()
                limit = int(payload.get("limit") or 50)
                fwd: dict[str, str] = {}
                if hasattr(headers, "get"):
                    auth_fwd = str(headers.get("X-Adapter-Authorization") or "").strip()
                    if auth_fwd:
                        fwd["Authorization"] = auth_fwd
                res = trace_store.sync_pull_adapter(storage, proj, forward_headers=fwd, limit=limit)
                return _reply(200 if res.get("ok") else 502, res)

            return _reply(404, {"ok": False, "error": "unknown traces endpoint"})

        return _reply(405, {"ok": False, "error": "method not allowed"})
    except ValueError as exc:
        return _reply(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        return _reply(500, {"ok": False, "error": f"链路接口异常: {type(exc).__name__}"})
