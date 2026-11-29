"""Streamable HTTP, legacy HTTP+SSE, and admin transport for ScopeBaton MCP."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import gzip
import hashlib
import json
from pathlib import Path
import queue
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import api as board_api
from . import mcp_catalog, mcp_tokens, security

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_STATELESS_PROTOCOL = "2025-03-26"
SERVER_INFO = {"name": "scopebaton-gateway", "title": "ScopeBaton Gateway", "version": "1.0.0"}
INSTRUCTIONS = (
    "ScopeBaton Gateway MCP. Call `gateway_overview` first. "
    "Before editing files, call `task_check` and `task_claim`; when done, call `task_release`. "
    "For builds/deployments, always use `deploy_request` (never bypass audit_gate)."
)

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_BATCH_ITEMS = 50
GZIP_THRESHOLD_BYTES = 8192
MAX_SESSIONS = 512
SESSION_TTL_SEC = 7200.0
MAX_SSE_CLIENTS = 32

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, "Session"] = {}

_SSE_LOCK = threading.Lock()
_ACTIVE_SSE = 0

_VIEWER_TICKET_LOCK = threading.Lock()
_VIEWER_TICKET_CACHE: dict[str, Any] = {"ticket": "", "exp": 0}

_TOOLS_CACHE_LOCK = threading.Lock()
_TOOLS_LIST_CACHE: dict[tuple[str, tuple[str, ...], bool], list[dict[str, Any]]] = {}

_METRICS_LOCK = threading.Lock()
_METRICS_TOTAL = 0
_METRICS_ERRORS = 0
_METRICS_BY_TOOL: dict[str, dict[str, Any]] = {}
_RECENT_CALLS: deque[dict[str, Any]] = deque(maxlen=200)


class _CIHeaders(dict):
    """Case-insensitive header mapping for internal board_api/deploy_api dispatch."""

    def __init__(self, initial: dict[str, str] | None = None):
        super().__init__()
        self._lower: dict[str, str] = {}
        if initial:
            for k, v in initial.items():
                self[k] = v

    def __setitem__(self, key: str, value: str) -> None:
        super().__setitem__(key, value)
        self._lower[str(key).lower()] = value

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            return super().get(key, default)
        return self._lower.get(str(key).lower(), default)


def _header(headers, name: str) -> str:
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return str(val)
    return security.header_value(headers, name)


def _bearer_token(headers) -> str:
    auth = _header(headers, "Authorization").strip()
    if len(auth) >= 7 and auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return ""


def _origin_allowed(headers) -> tuple[bool, str]:
    origin = _header(headers, "Origin").strip()
    if not origin:
        return True, ""
    if origin.lower() == "null":
        return False, ""
    try:
        parsed = urlsplit(origin)
    except Exception:
        return False, ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, ""
    origin_host = parsed.hostname
    if security.is_loopback_host(origin_host):
        return True, origin
    req_host_raw = _header(headers, "Host").strip()
    authority = security.split_host_authority(req_host_raw)
    if authority and authority[0].lower() == origin_host.lower():
        return True, origin
    return False, ""


def _cors_headers(origin: str) -> dict[str, str]:
    hdrs: dict[str, str] = {
        "Access-Control-Expose-Headers": "Mcp-Session-Id",
    }
    if origin and security.is_loopback_host(urlsplit(origin).hostname or ""):
        hdrs["Access-Control-Allow-Origin"] = origin
        hdrs["Vary"] = "Origin"
    return hdrs


def _cached_viewer_ticket() -> str:
    now = int(time.time())
    with _VIEWER_TICKET_LOCK:
        if _VIEWER_TICKET_CACHE["ticket"] and _VIEWER_TICKET_CACHE["exp"] - now > 300:
            return str(_VIEWER_TICKET_CACHE["ticket"])
        exp = now + 3600
        ticket = board_api._session(exp, "viewer")
        if ticket:
            _VIEWER_TICKET_CACHE["ticket"] = ticket
            _VIEWER_TICKET_CACHE["exp"] = exp
        return ticket


@dataclass
class AuthContext:
    role: str
    project: str
    internal_headers: _CIHeaders
    fingerprint: str
    is_local: bool


def resolve_auth(headers, is_local: bool, board) -> tuple[AuthContext | None, int, str]:
    bearer = _bearer_token(headers)
    maint = _header(headers, "X-Maintenance-Key").strip()
    cred = bearer or maint
    proj_hdr = _header(headers, "X-FlowOps-Project").strip()
    proj_tok = _header(headers, "X-FlowOps-Project-Token").strip()

    matched_token_role = ""
    internal: _CIHeaders

    if cred and board is not None and getattr(board, "dir", None):
        try:
            rec = mcp_tokens.get_store(board).match(cred)
        except Exception:
            rec = None
        if rec is not None:
            matched_token_role = str(rec.get("role") or "")
            if matched_token_role == "operator":
                internal = _CIHeaders({"X-Maintenance-Key": board_api.TOKEN})
                fp_raw = f"mcp-op:{rec.get('id')}"
            else:
                ticket = _cached_viewer_ticket()
                internal = _CIHeaders({"X-Maintenance-Key": ticket}) if ticket else _CIHeaders()
                fp_raw = f"mcp-vw:{rec.get('id')}"
        elif proj_hdr:
            internal = _CIHeaders({
                "X-FlowOps-Project": proj_hdr,
                "X-FlowOps-Project-Token": proj_tok or cred,
            })
            fp_raw = f"proj:{proj_hdr}:{proj_tok or cred}"
        else:
            internal = _CIHeaders({"X-Maintenance-Key": cred})
            fp_raw = f"raw:{cred}"
    elif proj_hdr and proj_tok:
        internal = _CIHeaders({
            "X-FlowOps-Project": proj_hdr,
            "X-FlowOps-Project-Token": proj_tok,
        })
        fp_raw = f"proj:{proj_hdr}:{proj_tok}"
    else:
        return None, 401, "Missing MCP bearer token or maintenance key"

    ctx = board_api.auth_context(internal, is_local, False, board=board)
    role = str((ctx or {}).get("role") or "")
    if not role:
        is_raw_op = bool(cred and security.token_equal(cred, board_api.TOKEN))
        if (matched_token_role == "operator" or is_raw_op) and not is_local:
            return None, 403, "读写令牌仅限本机直连，远程请用只读令牌"
        return None, 401, "Invalid or expired MCP credentials"

    fp = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:24]
    return AuthContext(
        role=role,
        project=str(ctx.get("project") or ""),
        internal_headers=internal,
        fingerprint=fp,
        is_local=is_local,
    ), 200, ""


@dataclass
class Session:
    id: str
    version: str
    client_name: str
    client_version: str
    role: str
    auth_fp: str
    internal_headers: _CIHeaders
    agent: str
    toolsets: set[str]
    readonly: bool
    is_local: bool
    subscriptions: set[str] = field(default_factory=set)
    queue: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=1000))
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    calls: int = 0
    ready: bool = False


@dataclass
class ExecContext:
    board: Any
    queue: Any
    deploy_dispatch: Any
    internal_headers: _CIHeaders
    is_local: bool
    role: str
    agent: str
    client_name: str
    version: str
    toolsets: set[str]
    readonly: bool
    session: Session | None

    def notify(self, method: str, params: dict[str, Any]) -> None:
        if self.session is None:
            return
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            self.session.queue.put_nowait(msg)
        except queue.Full:
            pass


def _parse_toolsets(query: dict) -> tuple[set[str], bool]:
    raw_ts = (query.get("toolsets") or [""])[0] if isinstance(query, dict) else ""
    raw_ro = (query.get("readonly") or [""])[0] if isinstance(query, dict) else ""
    readonly = str(raw_ro).lower() in ("1", "true", "yes")
    val = str(raw_ts or "").strip().lower()
    if not val or val == "all":
        return set(mcp_catalog.ALL_TOOLSETS), readonly
    if val == "lite":
        return set(mcp_catalog.LITE_TOOLSETS), readonly
    chosen = {part.strip() for part in val.split(",") if part.strip() in mcp_catalog.ALL_TOOLSETS}
    return chosen or set(mcp_catalog.ALL_TOOLSETS), readonly


def _derive_agent(headers, client_name: str) -> str:
    explicit = _header(headers, "X-Agent-Name").strip()
    if explicit:
        return re.sub(r"[^A-Za-z0-9_.-]", "-", explicit)[:40] or "mcp-client"
    clean = re.sub(r"[^A-Za-z0-9_.-]", "-", str(client_name or "")).strip("-")
    if clean:
        return f"{clean[:30]}-mcp"
    return "mcp-client"


def _evict_sessions_locked(now: float) -> None:
    expired = [sid for sid, s in _SESSIONS.items() if now - s.last_seen > SESSION_TTL_SEC]
    for sid in expired:
        _SESSIONS.pop(sid, None)
    while len(_SESSIONS) >= MAX_SESSIONS:
        oldest_sid = min(_SESSIONS.items(), key=lambda item: item[1].last_seen)[0]
        _SESSIONS.pop(oldest_sid, None)


def _create_session(auth: AuthContext, version: str, client_name: str, client_version: str,
                    headers, query: dict) -> Session:
    now = time.time()
    toolsets, readonly = _parse_toolsets(query)
    sid = secrets.token_urlsafe(24)
    sess = Session(
        id=sid,
        version=version,
        client_name=client_name,
        client_version=client_version,
        role=auth.role,
        auth_fp=auth.fingerprint,
        internal_headers=auth.internal_headers,
        agent=_derive_agent(headers, client_name),
        toolsets=toolsets,
        readonly=readonly,
        is_local=auth.is_local,
    )
    with _SESSIONS_LOCK:
        _evict_sessions_locked(now)
        _SESSIONS[sid] = sess
    return sess


def _get_session(sid: str) -> Session | None:
    now = time.time()
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(sid)
        if sess is None:
            return None
        if now - sess.last_seen > SESSION_TTL_SEC:
            _SESSIONS.pop(sid, None)
            return None
        sess.last_seen = now
        return sess


def _cached_tools_list(role: str, toolsets: set[str], readonly: bool) -> list[dict[str, Any]]:
    key = (role, tuple(sorted(toolsets)), readonly)
    with _TOOLS_CACHE_LOCK:
        cached = _TOOLS_LIST_CACHE.get(key)
        if cached is not None:
            return cached
        items = [mcp_catalog.tool_to_mcp(t) for t in mcp_catalog.visible_tools(role, toolsets, readonly)]
        _TOOLS_LIST_CACHE[key] = items
        return items


def _record_metric(tool_name: str, elapsed_ms: float, is_err: bool, client_name: str) -> None:
    global _METRICS_TOTAL, _METRICS_ERRORS
    with _METRICS_LOCK:
        _METRICS_TOTAL += 1
        if is_err:
            _METRICS_ERRORS += 1
        entry = _METRICS_BY_TOOL.get(tool_name)
        if entry is None:
            entry = {"calls": 0, "errors": 0, "totalMs": 0.0, "maxMs": 0.0}
            _METRICS_BY_TOOL[tool_name] = entry
        entry["calls"] += 1
        if is_err:
            entry["errors"] += 1
        entry["totalMs"] += elapsed_ms
        if elapsed_ms > entry["maxMs"]:
            entry["maxMs"] = elapsed_ms
        _RECENT_CALLS.appendleft({
            "ts": time.strftime("%H:%M:%S"),
            "tool": tool_name,
            "ms": round(elapsed_ms, 2),
            "ok": not is_err,
            "client": client_name or "mcp",
        })


def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    resp: dict[str, Any] = {"jsonrpc": "2.0", "error": err}
    if req_id is not None:
        resp["id"] = req_id
    return resp


def _handle_rpc_item(item: Any, *, auth: AuthContext, session: Session | None, headers, query: dict,
                     board, queue_obj, deploy_dispatch, protocol_hint: str) -> tuple[dict[str, Any] | None, Session | None]:
    if not isinstance(item, dict):
        return _rpc_error(None, -32600, "Invalid Request"), None

    req_id = item.get("id")
    has_id = "id" in item
    if item.get("jsonrpc") != "2.0" or not isinstance(item.get("method"), str):
        return (_rpc_error(req_id if isinstance(req_id, (int, str)) else None, -32600, "Invalid Request") if has_id else None), None

    method = item["method"]
    params = item.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return (_rpc_error(req_id, -32602, "Invalid params") if has_id else None), None

    # Notifications (no id) and client responses (no method handled above)
    if not has_id:
        if method == "notifications/initialized" and session is not None:
            session.ready = True
        return None, None

    if not isinstance(req_id, (int, str)) or isinstance(req_id, bool):
        return _rpc_error(None, -32600, "Invalid Request"), None

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "").strip()
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        cinfo = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        cname = str(cinfo.get("name") or "mcp-client")[:80]
        cver = str(cinfo.get("version") or "")[:40]
        new_sess = _create_session(auth, version, cname, cver, headers, query)
        result = {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": True},
                "resources": {"subscribe": True, "listChanged": False},
                "prompts": {"listChanged": False},
                "logging": {},
            },
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}, new_sess

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "completion/complete":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"completion": {"values": [], "hasMore": False}}}, None

    if session is not None:
        session.calls += 1
        version = session.version
        toolsets = session.toolsets
        readonly = session.readonly
        agent = session.agent
        cname = session.client_name
    else:
        version = protocol_hint or DEFAULT_STATELESS_PROTOCOL
        toolsets, readonly = _parse_toolsets(query)
        agent = _derive_agent(headers, "")
        cname = "stateless"

    ctx = ExecContext(
        board=board,
        queue=queue_obj,
        deploy_dispatch=deploy_dispatch,
        internal_headers=auth.internal_headers,
        is_local=auth.is_local,
        role=auth.role,
        agent=agent,
        client_name=cname,
        version=version,
        toolsets=toolsets,
        readonly=readonly,
        session=session,
    )

    if method == "tools/list":
        tools = _cached_tools_list(auth.role, toolsets, readonly)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}, None

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _rpc_error(req_id, -32602, "Invalid tool call params"), None
        tool = mcp_catalog.TOOLS_BY_NAME.get(name)
        if tool is None:
            return _rpc_error(req_id, -32602, f"Unknown tool: {name}"), None
        visible = {t.name for t in mcp_catalog.visible_tools(auth.role, toolsets, readonly)}
        if name not in visible:
            return _rpc_error(req_id, -32602, f"Tool '{name}' is not enabled for role '{auth.role}'"), None

        err = mcp_catalog.validate_schema(arguments, tool.schema)
        if err:
            if version == "2025-11-25":
                res = mcp_catalog.format_tool_result({"ok": False, "error": err}, is_error=True, protocol_version=version)
                return {"jsonrpc": "2.0", "id": req_id, "result": res}, None
            return _rpc_error(req_id, -32602, f"Invalid tool arguments: {err}"), None

        t0 = time.perf_counter()
        obj, is_err = mcp_catalog.execute_tool(tool, arguments, ctx)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _record_metric(name, elapsed_ms, is_err, cname)
        res = mcp_catalog.format_tool_result(obj, is_error=is_err, protocol_version=version)
        return {"jsonrpc": "2.0", "id": req_id, "result": res}, None

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": mcp_catalog.list_resources(auth.role)}}, None

    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": mcp_catalog.list_resource_templates(auth.role)}}, None

    if method == "resources/read":
        uri = str(params.get("uri") or "").strip()
        if not uri:
            return _rpc_error(req_id, -32602, "Missing resource uri"), None
        content = mcp_catalog.read_resource(uri, ctx)
        if content is None:
            return _rpc_error(req_id, -32002, f"Resource not found: {uri}"), None
        return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [content]}}, None

    if method == "resources/subscribe":
        uri = str(params.get("uri") or "").strip()
        if session is not None and mcp_catalog.is_subscribable(uri):
            session.subscriptions.add(uri)
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "resources/unsubscribe":
        uri = str(params.get("uri") or "").strip()
        if session is not None:
            session.subscriptions.discard(uri)
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": mcp_catalog.list_prompts(auth.role)}}, None

    if method == "prompts/get":
        pname = str(params.get("name") or "").strip()
        pargs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        res = mcp_catalog.get_prompt(pname, pargs, auth.role)
        if res is None:
            return _rpc_error(req_id, -32602, f"Unknown prompt: {pname}"), None
        return {"jsonrpc": "2.0", "id": req_id, "result": res}, None

    return _rpc_error(req_id, -32601, f"Method not found: {method}"), None


def _json_response(status: int, obj: Any, *, extra_headers: dict[str, str] | None = None,
                   accept_encoding: str = "") -> tuple[int, dict[str, str], bytes]:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    hdrs: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
    }
    if extra_headers:
        hdrs.update(extra_headers)
    if len(raw) > GZIP_THRESHOLD_BYTES and "gzip" in accept_encoding.lower():
        raw = gzip.compress(raw, compresslevel=5)
        hdrs["Content-Encoding"] = "gzip"
        vary = hdrs.get("Vary", "")
        hdrs["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
    hdrs["Content-Length"] = str(len(raw))
    return status, hdrs, raw


def _manifest_payload() -> dict[str, Any]:
    return {
        "name": "ScopeBaton Gateway",
        "version": SERVER_INFO["version"],
        "protocolVersions": list(SUPPORTED_PROTOCOLS),
        "transports": {
            "streamableHttp": "/_board/mcp",
            "legacySse": "/_board/mcp/sse",
        },
        "auth": {"type": "bearer"},
        "toolsets": list(mcp_catalog.ALL_TOOLSETS),
    }


def handle_post(headers, body: bytes, query: dict, is_local: bool, board, queue_obj=None,
                deploy_dispatch=None) -> tuple[int, dict[str, str], bytes]:
    """Pure testable handler for POST /_board/mcp."""
    origin_ok, origin = _origin_allowed(headers)
    cors = _cors_headers(origin)
    if not origin_ok:
        return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Forbidden Origin"}}, extra_headers=cors)

    if len(body) > MAX_BODY_BYTES:
        return _json_response(413, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Payload too large"}}, extra_headers=cors)

    proto_hdr = _header(headers, "MCP-Protocol-Version").strip()
    if proto_hdr and proto_hdr not in SUPPORTED_PROTOCOLS:
        return _json_response(400, {"jsonrpc": "2.0", "error": {"code": -32600, "message": f"Unsupported MCP-Protocol-Version: {proto_hdr}"}}, extra_headers=cors)

    auth, auth_status, auth_msg = resolve_auth(headers, is_local, board)
    if auth is None:
        hdrs = dict(cors)
        if auth_status == 401:
            hdrs["WWW-Authenticate"] = 'Bearer realm="ScopeBaton"'
        return _json_response(auth_status, {"jsonrpc": "2.0", "error": {"code": -32001, "message": auth_msg}}, extra_headers=hdrs)

    sid = _header(headers, "Mcp-Session-Id").strip()
    session: Session | None = None
    if sid:
        session = _get_session(sid)
        if session is None:
            return _json_response(404, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Unknown or expired Mcp-Session-Id"}}, extra_headers=cors)
        if session.auth_fp != auth.fingerprint:
            return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Session credential mismatch"}}, extra_headers=cors)

    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception:
        return _json_response(400, _rpc_error(None, -32700, "Parse error"), extra_headers=cors)

    accept_enc = _header(headers, "Accept-Encoding")

    if isinstance(parsed, list):
        if len(parsed) > MAX_BATCH_ITEMS or len(parsed) == 0:
            return _json_response(400, _rpc_error(None, -32600, "Invalid batch size"), extra_headers=cors)
        responses: list[dict[str, Any]] = []
        created_sid = ""
        for item in parsed:
            resp, new_sess = _handle_rpc_item(
                item, auth=auth, session=session, headers=headers, query=query,
                board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
                protocol_hint=proto_hdr,
            )
            if new_sess is not None:
                created_sid = new_sess.id
                session = new_sess
            if resp is not None:
                responses.append(resp)
        if not responses:
            return 202, {**cors, "Content-Length": "0"}, b""
        extra = dict(cors)
        if created_sid:
            extra["Mcp-Session-Id"] = created_sid
        return _json_response(200, responses, extra_headers=extra, accept_encoding=accept_enc)

    resp, new_sess = _handle_rpc_item(
        parsed, auth=auth, session=session, headers=headers, query=query,
        board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
        protocol_hint=proto_hdr,
    )
    if resp is None:
        return 202, {**cors, "Content-Length": "0"}, b""
    extra = dict(cors)
    if new_sess is not None:
        extra["Mcp-Session-Id"] = new_sess.id
    return _json_response(200, resp, extra_headers=extra, accept_encoding=accept_enc)


def _admin_status(headers, is_local: bool, board) -> tuple[int, dict[str, str], bytes]:
    auth = board_api.auth_context(headers, is_local, False, board=board)
    role = str((auth or {}).get("role") or "")
    if role not in ("operator", "viewer"):
        return _json_response(403, {"ok": False, "error": "需要看板 operator 或 viewer 凭证"})

    now = time.time()
    with _SESSIONS_LOCK:
        _evict_sessions_locked(now)
        sessions_list = [
            {
                "id": s.id[:8],
                "client": s.client_name,
                "version": s.version,
                "role": s.role,
                "agent": s.agent,
                "created": time.strftime("%H:%M:%S", time.localtime(s.created)),
                "lastSeen": time.strftime("%H:%M:%S", time.localtime(s.last_seen)),
                "calls": s.calls,
            }
            for s in sorted(_SESSIONS.values(), key=lambda x: x.last_seen, reverse=True)
        ]

    with _METRICS_LOCK:
        by_tool = {}
        for k, v in _METRICS_BY_TOOL.items():
            calls = v["calls"]
            by_tool[k] = {
                "calls": calls,
                "errors": v["errors"],
                "avgMs": round(v["totalMs"] / calls, 2) if calls else 0.0,
                "maxMs": round(v["maxMs"], 2),
            }
        metrics_data = {
            "totalCalls": _METRICS_TOTAL,
            "errors": _METRICS_ERRORS,
            "byTool": by_tool,
        }
        recent_list = list(_RECENT_CALLS)[:50]

    tools_meta = [
        {
            "name": t.name,
            "title": t.title,
            "toolset": t.toolset,
            "description": t.description,
            "readOnly": bool(t.annotations.get("readOnlyHint")),
            "destructive": bool(t.annotations.get("destructiveHint")),
            "roles": sorted(t.roles),
        }
        for t in mcp_catalog.TOOLS
    ]

    payload: dict[str, Any] = {
        "ok": True,
        "role": role,
        "isLocal": is_local,
        "endpoints": _manifest_payload()["transports"],
        "sessions": sessions_list,
        "metrics": metrics_data,
        "recent": recent_list,
        "tools": tools_meta,
        "resourcesCount": len(mcp_catalog.RESOURCES) + len(mcp_catalog.RESOURCE_TEMPLATES),
        "promptsCount": len(mcp_catalog.PROMPTS),
    }
    if is_local and role == "operator":
        try:
            payload["tokens"] = mcp_tokens.get_store(board).list()
        except Exception:
            payload["tokens"] = []
        payload["repoRoot"] = str(Path(getattr(board, "repo_root", ".")).resolve())
    return _json_response(200, payload)


def _send_tuple(handler, status: int, hdrs: dict[str, str], payload: bytes, *, head_only: bool = False) -> None:
    handler.send_response(status)
    for k, v in hdrs.items():
        handler.send_header(k, v)
    handler.end_headers()
    if not head_only and payload:
        handler.wfile.write(payload)


def _stream_sse_loop(handler, session: Session, board, *, legacy_endpoint: bool = False) -> None:
    global _ACTIVE_SSE
    with _SSE_LOCK:
        if _ACTIVE_SSE >= MAX_SSE_CLIENTS:
            status, hdrs, body = _json_response(429, {"ok": False, "error": "Too many SSE connections"})
            _send_tuple(handler, status, hdrs, body)
            return
        _ACTIVE_SSE += 1

    try:
        handler.close_connection = True
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()

        if legacy_endpoint:
            endpoint_line = f"event: endpoint\ndata: /_board/mcp/messages?sessionId={session.id}\n\n"
            handler.wfile.write(endpoint_line.encode("utf-8"))
            handler.wfile.flush()

        last_rev = getattr(board, "revision", 0) if board is not None else 0
        last_keepalive = time.monotonic()

        while True:
            try:
                msg = session.queue.get(timeout=1.0)
                data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                handler.wfile.write(b"event: message\ndata: " + data + b"\n\n")
                handler.wfile.flush()
                last_keepalive = time.monotonic()
            except queue.Empty:
                pass

            if board is not None and session.subscriptions:
                cur_rev = getattr(board, "revision", 0)
                if cur_rev != last_rev:
                    last_rev = cur_rev
                    for uri in list(session.subscriptions):
                        note = json.dumps({"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": {"uri": uri}}, ensure_ascii=False)
                        handler.wfile.write(b"event: message\ndata: " + note.encode("utf-8") + b"\n\n")
                    handler.wfile.flush()
                    last_keepalive = time.monotonic()

            now = time.monotonic()
            if now - last_keepalive >= 15.0:
                handler.wfile.write(b": keepalive\n\n")
                handler.wfile.flush()
                last_keepalive = now
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return
    finally:
        with _SSE_LOCK:
            _ACTIVE_SSE = max(0, _ACTIVE_SSE - 1)


def serve(handler, *, method: str, route: str, query: dict, body: bytes,
          is_local: bool, board, queue=None, deploy_dispatch=None) -> None:
    """Handle all /_board/mcp* HTTP requests on the gateway handler."""
    method = method.upper()
    origin_ok, origin = _origin_allowed(handler.headers)
    cors = _cors_headers(origin)

    if method == "OPTIONS":
        if not origin_ok:
            _send_tuple(handler, 403, {"Content-Length": "0"}, b"")
            return
        hdrs = {
            **cors,
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": (
                "Authorization, Content-Type, Mcp-Session-Id, MCP-Protocol-Version, "
                "Last-Event-ID, X-Maintenance-Key, X-FlowOps-Project, X-FlowOps-Project-Token, X-Agent-Name"
            ),
            "Access-Control-Max-Age": "600",
            "Content-Length": "0",
        }
        _send_tuple(handler, 204, hdrs, b"")
        return

    if route == "/_board/mcp/manifest" and method in ("GET", "HEAD"):
        status, hdrs, payload = _json_response(200, _manifest_payload(), extra_headers=cors)
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route == "/_board/mcp/admin/status" and method in ("GET", "HEAD"):
        status, hdrs, payload = _admin_status(handler.headers, is_local, board)
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route == "/_board/mcp/admin/tokens" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "创建 MCP 令牌需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            rec, plaintext = mcp_tokens.get_store(board).create(req.get("label", ""), req.get("role", "viewer"))
        except Exception as exc:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": str(exc)})
            _send_tuple(handler, status, hdrs, payload)
            return
        status, hdrs, payload = _json_response(200, {"ok": True, "token": plaintext, "record": rec})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/tokens/revoke" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "吊销 MCP 令牌需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            removed = mcp_tokens.get_store(board).revoke(str(req.get("id") or ""))
        except Exception:
            removed = False
        status, hdrs, payload = _json_response(200 if removed else 404, {"ok": removed})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp":
        if method == "POST":
            status, hdrs, payload = handle_post(
                handler.headers, body, query, is_local, board, queue, deploy_dispatch
            )
            _send_tuple(handler, status, hdrs, payload)
            return
        if method == "DELETE":
            if not origin_ok:
                status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board)
            if auth is None:
                status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            sid = _header(handler.headers, "Mcp-Session-Id").strip()
            if not sid:
                status, hdrs, payload = _json_response(400, {"ok": False, "error": "Missing Mcp-Session-Id"}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            with _SESSIONS_LOCK:
                sess = _SESSIONS.get(sid)
                if sess is None:
                    status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown Mcp-Session-Id"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                if sess.auth_fp != auth.fingerprint:
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                _SESSIONS.pop(sid, None)
            _send_tuple(handler, 204, {**cors, "Content-Length": "0"}, b"")
            return
        if method in ("GET", "HEAD"):
            accept = _header(handler.headers, "Accept").lower()
            if "text/event-stream" in accept and method == "GET":
                if not origin_ok:
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board)
                if auth is None:
                    status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                sid = _header(handler.headers, "Mcp-Session-Id").strip()
                sess = _get_session(sid) if sid else _create_session(auth, DEFAULT_STATELESS_PROTOCOL, "sse-listener", "", handler.headers, query)
                if sess is None:
                    status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown Mcp-Session-Id"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                _stream_sse_loop(handler, sess, board, legacy_endpoint=False)
                return
            status, hdrs, payload = _json_response(200, _manifest_payload(), extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return

    if route == "/_board/mcp/sse" and method == "GET":
        if not origin_ok:
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board)
        if auth is None:
            status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        sess = _create_session(auth, "2024-11-05", "legacy-sse", "", handler.headers, query)
        _stream_sse_loop(handler, sess, board, legacy_endpoint=True)
        return

    if route == "/_board/mcp/messages" and method == "POST":
        if not origin_ok:
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        sid = (query.get("sessionId") or [""])[0].strip()
        sess = _get_session(sid) if sid else None
        if sess is None:
            status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown sessionId"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        has_cred = bool(_bearer_token(handler.headers) or _header(handler.headers, "X-Maintenance-Key") or _header(handler.headers, "X-FlowOps-Project"))
        if has_cred:
            auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board)
            if auth is None:
                status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            if auth.fingerprint != sess.auth_fp:
                status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
        else:
            auth = AuthContext(role=sess.role, project="", internal_headers=sess.internal_headers,
                               fingerprint=sess.auth_fp, is_local=sess.is_local)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            status, hdrs, payload = _json_response(400, _rpc_error(None, -32700, "Parse error"), extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items[:MAX_BATCH_ITEMS]:
            resp, _ = _handle_rpc_item(
                item, auth=auth, session=sess, headers=handler.headers, query=query,
                board=board, queue_obj=queue, deploy_dispatch=deploy_dispatch,
                protocol_hint=sess.version,
            )
            if resp is not None:
                try:
                    sess.queue.put_nowait(resp)
                except queue.Full:
                    pass
        _send_tuple(handler, 202, {**cors, "Content-Length": "0"}, b"")
        return

    status, hdrs, payload = _json_response(404, {"ok": False, "error": f"Unknown MCP route: {route}"}, extra_headers=cors)
    _send_tuple(handler, status, hdrs, payload)
