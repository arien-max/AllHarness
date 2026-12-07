"""Streamable HTTP, legacy HTTP+SSE, and admin transport for AllHarness MCP."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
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
from . import env_compat, gui_client_bridge, http_fast, liveness, mcp_audit, mcp_catalog, mcp_federation, mcp_fs, mcp_fs_cache, mcp_guide, mcp_io_http, mcp_media, mcp_oauth, mcp_runtime, mcp_session_store, mcp_settings, mcp_tokens, mcp_tool_ergonomics, mcp_upstream_pool, notices_store, security

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_STATELESS_PROTOCOL = "2025-03-26"
SERVER_INFO = {"name": "allharness-gateway", "title": "AllHarness Gateway", "version": env_compat.VERSION}
INSTRUCTIONS = (
    "AllHarness Gateway MCP. Call `gateway_overview` first. "
    "Before editing files, call `task_check` and `task_claim`; low-impact single-file edits write directly with no branch, "
    "while high-impact or overlapping edits auto-isolate into a worktree and finish via `git_commit` + `worktree_integrate(mode='auto', cleanup=True)` + `task_close`. "
    "For builds/deployments, always use `deploy_request` (never bypass audit_gate)."
)

MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_BATCH_ITEMS = 100
GZIP_THRESHOLD_BYTES = 2048
MAX_SESSIONS = 2048
SESSION_TTL_SEC = mcp_session_store.SESSION_TTL_SEC
REMOTE_SESSION_IDLE_GRACE_SEC = mcp_session_store.REMOTE_SESSION_IDLE_GRACE_SEC
SSE_KEEPALIVE_SEC = mcp_session_store.SSE_KEEPALIVE_SEC
SESSION_TOUCH_PERSIST_SEC = mcp_session_store.SESSION_TOUCH_PERSIST_SEC
MAX_SSE_CLIENTS = 128

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, "Session"] = {}
_SOFT_CLOSED_SESSIONS: dict[str, "Session"] = {}

_SSE_LOCK = threading.Lock()
_ACTIVE_SSE = 0

_VIEWER_TICKET_LOCK = threading.Lock()
_VIEWER_TICKET_CACHE: dict[str, Any] = {"ticket": "", "exp": 0}

_TOOLS_CACHE_LOCK = threading.Lock()
_TOOLS_LIST_CACHE: dict[tuple[str, tuple[str, ...], bool], list[dict[str, Any]]] = {}
_TOOLS_VISIBLE_CACHE: dict[tuple[str, tuple[str, ...], bool], frozenset[str]] = {}

_VALID_LOG_LEVELS = frozenset({
    "debug", "info", "notice", "warning", "error", "critical", "alert", "emergency",
})

_METRICS_LOCK = threading.Lock()
_ACTIVE_TOOL_LOCK = threading.Lock()
_ACTIVE_TOOL_CALLS = 0
_ACTIVE_HTTP_POSTS = 0
_METRICS_TOTAL = 0
_METRICS_ERRORS = 0
_METRICS_RATE_LIMITED = 0
_METRICS_BY_TOOL: dict[str, dict[str, Any]] = {}
_METRICS_BY_PROTOCOL: dict[str, int] = {}
_RECENT_CALLS: deque[dict[str, Any]] = deque(maxlen=200)


def active_tool_calls() -> int:
    with _ACTIVE_TOOL_LOCK:
        return max(_ACTIVE_TOOL_CALLS, _ACTIVE_HTTP_POSTS)


@contextmanager
def _count_http_post():
    global _ACTIVE_HTTP_POSTS
    with _ACTIVE_TOOL_LOCK:
        _ACTIVE_HTTP_POSTS += 1
    try:
        yield
    finally:
        with _ACTIVE_TOOL_LOCK:
            _ACTIVE_HTTP_POSTS -= 1


def _execute_counted_tool(tool, arguments, ctx):
    global _ACTIVE_TOOL_CALLS
    with _ACTIVE_TOOL_LOCK:
        _ACTIVE_TOOL_CALLS += 1
    try:
        return mcp_catalog.execute_tool(tool, arguments, ctx)
    finally:
        with _ACTIVE_TOOL_LOCK:
            _ACTIVE_TOOL_CALLS -= 1


_SlidingRateLimiter = mcp_runtime.SlidingRateLimiter
_RATE_LIMITER = _SlidingRateLimiter()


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


def _load_settings(board) -> dict[str, Any]:
    if board is not None and getattr(board, "dir", None):
        try:
            return mcp_settings.get_store(board).get()
        except Exception:
            pass
    return mcp_settings._default_config()


def _origin_allowed(headers, settings: dict[str, Any] | None = None) -> tuple[bool, str]:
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
    allowed_list = (settings or {}).get("allowedOrigins") or []
    origin_norm = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    if "*" in allowed_list or origin_norm in allowed_list:
        return True, origin
    return False, ""


def _cors_headers(origin: str, settings: dict[str, Any] | None = None) -> dict[str, str]:
    hdrs: dict[str, str] = {
        "Access-Control-Expose-Headers": "Mcp-Session-Id, MCP-Protocol-Version, X-Request-Id, X-MCP-Session-Renewed",
    }
    if origin:
        try:
            parsed = urlsplit(origin)
            origin_host = parsed.hostname or ""
            origin_norm = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        except Exception:
            origin_host, origin_norm = "", ""
        allowed_list = (settings or {}).get("allowedOrigins") or []
        if security.is_loopback_host(origin_host) or "*" in allowed_list or origin_norm in allowed_list:
            hdrs["Access-Control-Allow-Origin"] = origin
            hdrs["Vary"] = "Origin"
    return hdrs


def _cached_viewer_ticket() -> str:
    now = int(time.time())
    with _VIEWER_TICKET_LOCK:
        cached = str(_VIEWER_TICKET_CACHE.get("ticket") or "")
        if cached and _VIEWER_TICKET_CACHE["exp"] - now > 300 and board_api.valid_session(cached) == "viewer":
            return cached
        exp = now + 3600
        ticket = board_api._session(exp, "viewer")
        if ticket:
            _VIEWER_TICKET_CACHE["ticket"] = ticket
            _VIEWER_TICKET_CACHE["exp"] = exp
        return ticket


def _internal_headers_for_role(role: str) -> "_CIHeaders":
    """Delegated board credential for an MCP token role (single source of truth)."""
    if role == "operator":
        return _CIHeaders({"X-Maintenance-Key": board_api.TOKEN})
    ticket = _cached_viewer_ticket()
    return _CIHeaders({"X-Maintenance-Key": ticket}) if ticket else _CIHeaders()


@dataclass
class AuthContext:
    role: str
    project: str
    internal_headers: _CIHeaders
    fingerprint: str
    is_local: bool
    token_meta: dict[str, Any] = field(default_factory=dict)
    client_ip: str = ""
    client_origin: str = ""
    client_host: str = ""


_EDGE_TOKEN_CACHE: dict[str, Any] = {"loaded": False, "token": ""}


def _edge_token() -> str:
    """Shared edge secret used to decide whether forwarded client-IP headers are trustworthy."""
    if _EDGE_TOKEN_CACHE["loaded"]:
        return str(_EDGE_TOKEN_CACHE["token"])
    token = ""
    try:
        token = env_compat.env_str(env_compat.EDGE_TOKEN_ENV, env_compat.LEGACY_EDGE_TOKEN_ENV, default="")
        if not token:
            for name in (".edge-token", "edge.token"):
                try:
                    value = Path(name).read_text(encoding="utf-8").strip()
                    if value:
                        token = value
                        break
                except OSError:
                    continue
    except Exception:
        token = ""
    _EDGE_TOKEN_CACHE["loaded"] = True
    _EDGE_TOKEN_CACHE["token"] = token
    return token


def _client_net_info(headers, peer_ip: str = "") -> tuple[str, str, str]:
    # Forwarded client-IP headers are attacker-controlled unless the edge shared
    # secret validates; otherwise fall back to the TCP peer so rate-limit keys
    # and audit records cannot be forged by rotating XFF.
    ip = ""
    supplied_edge = (_header(headers, env_compat.EDGE_HEADER) or _header(headers, env_compat.LEGACY_EDGE_HEADER)).strip()
    edge_token = _edge_token()
    if supplied_edge and edge_token and security.token_equal(supplied_edge, edge_token):
        cf_ip = _header(headers, "CF-Connecting-IP").strip()
        real_ip = _header(headers, "X-Real-IP").strip()
        xff = _header(headers, "X-Forwarded-For").strip()
        xff_first = xff.split(",")[0].strip() if xff else ""
        ip = cf_ip or xff_first or real_ip or ""
    if not ip:
        ip = str(peer_ip or "").strip()
    origin = _header(headers, "Origin").strip()
    if not origin:
        ref = _header(headers, "Referer").strip()
        if ref:
            try:
                p = urlsplit(ref)
                if p.scheme and p.netloc:
                    origin = f"{p.scheme}://{p.netloc}"
            except Exception:
                pass
    host = (_header(headers, "X-Forwarded-Host").strip() or _header(headers, "Host").strip())
    return ip[:64], origin[:160], host[:120]


def resolve_auth(headers, is_local: bool, board, query: dict | None = None, peer_ip: str = "") -> tuple[AuthContext | None, int, str]:
    settings = _load_settings(board)
    bearer = _bearer_token(headers)
    maint = _header(headers, "X-Maintenance-Key").strip()
    q_tok = ""
    if not bearer and not maint and settings.get("allowQueryToken") and isinstance(query, dict):
        q_tok = str((query.get("token") or query.get("access_token") or [""])[0] or "").strip()
    cred = bearer or maint or q_tok
    proj_hdr = (_header(headers, env_compat.PROJECT_HEADER) or _header(headers, env_compat.LEGACY_PROJECT_HEADER)).strip()
    proj_tok = (_header(headers, env_compat.PROJECT_TOKEN_HEADER) or _header(headers, env_compat.LEGACY_PROJECT_TOKEN_HEADER)).strip()

    matched_token_role = ""
    matched_rec: dict[str, Any] = {}
    internal: _CIHeaders

    if cred and board is not None and getattr(board, "dir", None):
        try:
            rec = mcp_tokens.get_store(board).match(cred)
        except Exception:
            rec = None
        if rec is not None:
            matched_rec = dict(rec)
            matched_token_role = str(rec.get("role") or "")
            if not is_local:
                if not settings.get("allowRemote"):
                    return None, 403, "网关未开启远程 MCP 访问，请在本地 Cockpit 开启「允许远程访问」"
                if not rec.get("allowRemote"):
                    return None, 403, "该 MCP 密钥未授权远程使用，请使用勾选「允许远程」的密钥"
            if matched_token_role == "operator":
                internal = _CIHeaders({"X-Maintenance-Key": board_api.TOKEN})
                fp_raw = f"mcp-op:{rec.get('id')}"
            else:
                ticket = _cached_viewer_ticket()
                internal = _CIHeaders({"X-Maintenance-Key": ticket}) if ticket else _CIHeaders()
                fp_raw = f"mcp-vw:{rec.get('id')}"
        elif proj_hdr:
            internal = _CIHeaders({
                env_compat.PROJECT_HEADER: proj_hdr,
                env_compat.PROJECT_TOKEN_HEADER: proj_tok or cred,
            })
            fp_raw = f"proj:{proj_hdr}:{proj_tok or cred}"
        else:
            internal = _CIHeaders({"X-Maintenance-Key": cred})
            fp_raw = f"raw:{cred}"
    elif proj_hdr and proj_tok:
        internal = _CIHeaders({
            env_compat.PROJECT_HEADER: proj_hdr,
            env_compat.PROJECT_TOKEN_HEADER: proj_tok,
        })
        fp_raw = f"proj:{proj_hdr}:{proj_tok}"
    else:
        return None, 401, "Missing MCP bearer token or maintenance key"

    if matched_rec and not is_local and matched_rec.get("allowRemote") and settings.get("allowRemote"):
        effective_role = "operator" if (matched_token_role == "operator" and settings.get("allowRemoteWrite")) else "viewer"
        if effective_role == "viewer":
            ticket = _cached_viewer_ticket()
            internal = _CIHeaders({"X-Maintenance-Key": ticket}) if ticket else _CIHeaders()
        fp = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:24]
        cip, corg, chost = _client_net_info(headers, peer_ip)
        return AuthContext(
            role=effective_role,
            project="",
            internal_headers=internal,
            fingerprint=fp,
            is_local=is_local,
            token_meta=matched_rec,
            client_ip=cip,
            client_origin=corg,
            client_host=chost,
        ), 200, ""

    ctx = board_api.auth_context(internal, is_local, False, board=board)
    role = str((ctx or {}).get("role") or "")
    if not role:
        is_raw_op = bool(cred and security.token_equal(cred, board_api.TOKEN))
        if (matched_token_role == "operator" or is_raw_op) and not is_local:
            return None, 403, "读写令牌仅限本机直连，远程请用只读令牌"
        return None, 401, "Invalid or expired MCP credentials"

    fp = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:24]
    cip, corg, chost = _client_net_info(headers, peer_ip)
    return AuthContext(
        role=role,
        project=str(ctx.get("project") or ""),
        internal_headers=internal,
        fingerprint=fp,
        is_local=is_local,
        token_meta=matched_rec,
        client_ip=cip,
        client_origin=corg,
        client_host=chost,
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
    project: str = ""
    token_meta: dict[str, Any] = field(default_factory=dict)
    client_ip: str = ""
    client_origin: str = ""
    client_host: str = ""
    board_dir: str = ""
    log_level: str = "info"
    closed: bool = False
    event_seq: int = 0
    event_log: deque[tuple[int, str, dict[str, Any]]] = field(default_factory=lambda: deque(maxlen=200))
    cancelled_ids: deque[Any] = field(default_factory=lambda: deque(maxlen=64))
    subscriptions: set[str] = field(default_factory=set)
    queue: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=1000))
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    soft_closed_at: float = 0.0
    last_persisted: float = 0.0
    calls: int = 0
    ready: bool = False
    _event_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def enqueue(self, msg: dict[str, Any]) -> str:
        with self._event_lock:
            self.event_seq += 1
            seq = self.event_seq
            eid = f"{self.id[:8]}-{seq}"
            self.event_log.append((seq, eid, msg))
        try:
            self.queue.put_nowait(msg)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(msg)
            except queue.Full:
                pass
        return eid

    def event_id_for(self, msg: dict[str, Any]) -> str:
        with self._event_lock:
            for _, eid, logged_msg in reversed(self.event_log):
                if logged_msg is msg:
                    return eid
        return ""

    def replay_after(self, last_event_id: str) -> list[tuple[str, dict[str, Any]]]:
        raw = str(last_event_id or "").strip()
        if "-" not in raw:
            return []
        prefix, seq_str = raw.rsplit("-", 1)
        if prefix != self.id[:8]:
            return []
        try:
            last_seq = int(seq_str)
        except ValueError:
            return []
        with self._event_lock:
            return [(eid, msg) for seq, eid, msg in self.event_log if seq > last_seq]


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
    project: str = ""
    token_meta: dict[str, Any] = field(default_factory=dict)
    client_ip: str = ""
    client_origin: str = ""
    client_host: str = ""
    step_recorder: Any = None
    task_id: int = 0
    parent_agent: str = ""
    subagent_id: str = ""
    request_id: Any = None
    idempotency_key: str = ""
    cancel_event: threading.Event | None = None
    cancel_token: Any = None

    def register_canceller(self, fn) -> None:
        if self.cancel_token is not None:
            self.cancel_token.add_canceller(fn)

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def notify(self, method: str, params: dict[str, Any]) -> None:
        if self.session is None:
            return
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        self.session.enqueue(msg)

    def record_step(
        self,
        phase: str,
        title: str = "",
        *,
        target: str = "",
        status: str = "ok",
        duration_ms: float = 0.0,
        detail: str = "",
    ) -> None:
        if self.step_recorder is not None:
            self.step_recorder.add(phase, title, target=target, status=status, duration_ms=duration_ms, detail=detail)

    def step_span(self, phase: str, title: str = "", *, target: str = ""):
        if self.step_recorder is not None:
            return self.step_recorder.span(phase, title, target=target)
        from contextlib import nullcontext
        return nullcontext({})


def _first_query_val(query: dict, key: str) -> str:
    if not isinstance(query, dict):
        return ""
    raw = query.get(key)
    if isinstance(raw, (list, tuple)):
        return str(raw[0] if raw else "")
    return str(raw or "")


def _resolve_toolset_spec(val: str) -> set[str]:
    if val == "all":
        return set(mcp_catalog.ALL_TOOLSETS)
    if val == "lite":
        return set(mcp_catalog.LITE_TOOLSETS)
    if val in ("dev", "remote_dev", "remote-dev"):
        return set(mcp_catalog.DEV_TOOLSETS)
    return {part.strip() for part in val.split(",") if part.strip() in mcp_catalog.ALL_TOOLSETS}


def _parse_toolsets(
    query: dict,
    settings: dict[str, Any] | None = None,
    *,
    is_local: bool | None = None,
) -> tuple[set[str], bool]:
    raw_ts = _first_query_val(query, "toolsets").strip() or _first_query_val(query, "preset").strip()
    readonly = _first_query_val(query, "readonly").strip().lower() in ("1", "true", "yes")
    val = raw_ts.lower()
    if val:
        return _resolve_toolset_spec(val) or set(mcp_catalog.ALL_TOOLSETS), readonly
    is_remote = (not is_local) if is_local is not None else (settings is not None)
    if is_remote and isinstance(settings, dict):
        raw_remote = settings.get("defaultRemoteToolsets")
        if isinstance(raw_remote, (list, tuple, set)) and raw_remote:
            remote_sets: set[str] = set()
            for item in raw_remote:
                tok = str(item or "").strip().lower()
                if tok:
                    remote_sets.update(_resolve_toolset_spec(tok))
            if remote_sets:
                return remote_sets, readonly
        elif isinstance(raw_remote, str) and raw_remote.strip():
            remote_sets = _resolve_toolset_spec(raw_remote.strip().lower())
            if remote_sets:
                return remote_sets, readonly
    return set(mcp_catalog.ALL_TOOLSETS), readonly


def _derive_agent(headers, client_name: str) -> str:
    explicit = (_header(headers, "X-AllHarness-Agent") or _header(headers, "X-Agent-Name") or _header(headers, env_compat.LEGACY_PROJECT_HEADER.replace("-Project", "-Agent"))).strip()
    if explicit:
        return re.sub(r"[^A-Za-z0-9_.-]", "-", explicit)[:40] or "mcp-client"
    clean = re.sub(r"[^A-Za-z0-9_.-]", "-", str(client_name or "")).strip("-")
    if clean:
        return f"{clean[:30]}-mcp"
    return "mcp-client"


def _sessions_file(board) -> Path | None:
    return mcp_session_store.sessions_file(board)


def _board_dir_key(board) -> str:
    return mcp_session_store.board_dir_key(board)


def _save_sessions_locked(board) -> None:
    mcp_session_store.save_sessions_locked(
        _SESSIONS,
        _SOFT_CLOSED_SESSIONS,
        board,
        ttl_sec=SESSION_TTL_SEC,
        grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
    )


def _restore_session_from_disk_locked(sid: str, board, auth: AuthContext | None, now: float, *, allow_grace: bool = False) -> Session | None:
    sess, _ = mcp_session_store.restore_session_from_disk_locked(
        sid,
        board,
        auth,
        now,
        session_cls=Session,
        sessions=_SESSIONS,
        soft_closed=_SOFT_CLOSED_SESSIONS,
        ttl_sec=SESSION_TTL_SEC,
        grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
        max_sessions=MAX_SESSIONS,
        default_proto=DEFAULT_STATELESS_PROTOCOL,
        allow_grace=allow_grace,
    )
    return sess


def _evict_sessions_locked(now: float) -> None:
    mcp_session_store.evict_sessions_locked(
        _SESSIONS,
        _SOFT_CLOSED_SESSIONS,
        now,
        ttl_sec=SESSION_TTL_SEC,
        grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
        max_sessions=MAX_SESSIONS,
    )


def _create_session(auth: AuthContext, version: str, client_name: str, client_version: str,
                    headers, query: dict, board=None) -> Session:
    now = time.time()
    toolsets, readonly = _parse_toolsets(query, settings=_load_settings(board), is_local=auth.is_local)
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
        project=auth.project,
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        board_dir=_board_dir_key(board),
        last_persisted=now,
    )
    with _SESSIONS_LOCK:
        _evict_sessions_locked(now)
        _SESSIONS[sid] = sess
        _save_sessions_locked(board)
    return sess


def _get_session_with_renewal(sid: str, board=None, auth: AuthContext | None = None, *, allow_renew: bool = False) -> tuple[Session | None, bool]:
    return mcp_session_store.get_or_renew_session(
        sid,
        board=board,
        auth=auth,
        sessions=_SESSIONS,
        soft_closed=_SOFT_CLOSED_SESSIONS,
        lock=_SESSIONS_LOCK,
        session_cls=Session,
        ttl_sec=SESSION_TTL_SEC,
        grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
        max_sessions=MAX_SESSIONS,
        default_proto=DEFAULT_STATELESS_PROTOCOL,
        touch_persist_sec=SESSION_TOUCH_PERSIST_SEC,
        allow_renew=allow_renew,
    )


def _get_session(sid: str, board=None, auth: AuthContext | None = None) -> Session | None:
    sess, _ = _get_session_with_renewal(sid, board=board, auth=auth, allow_renew=False)
    return sess


def _resume_remote_session_for_auth(auth: AuthContext, board=None, **kwargs) -> tuple[Session | None, bool]:
    return mcp_session_store.resume_latest_remote_session_for_auth(
        auth,
        board=board,
        sessions=_SESSIONS,
        soft_closed=_SOFT_CLOSED_SESSIONS,
        lock=_SESSIONS_LOCK,
        session_cls=Session,
        ttl_sec=SESSION_TTL_SEC,
        grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
        max_sessions=MAX_SESSIONS,
        default_proto=DEFAULT_STATELESS_PROTOCOL,
        **kwargs,
    )


def _cached_tools_list(role: str, toolsets: set[str], readonly: bool) -> list[dict[str, Any]]:
    key = (role, tuple(sorted(toolsets)), readonly)
    with _TOOLS_CACHE_LOCK:
        cached = _TOOLS_LIST_CACHE.get(key)
        if cached is not None:
            return cached
        visible = mcp_catalog.visible_tools(role, toolsets, readonly)
        items = [mcp_catalog.tool_to_mcp(t) for t in visible]
        _TOOLS_LIST_CACHE[key] = items
        _TOOLS_VISIBLE_CACHE[key] = frozenset(t.name for t in visible)
        return items


def _cached_visible_names(role: str, toolsets: set[str], readonly: bool) -> frozenset[str]:
    key = (role, tuple(sorted(toolsets)), readonly)
    with _TOOLS_CACHE_LOCK:
        names = _TOOLS_VISIBLE_CACHE.get(key)
        if names is not None:
            return names
    _cached_tools_list(role, toolsets, readonly)
    with _TOOLS_CACHE_LOCK:
        return _TOOLS_VISIBLE_CACHE.get(key, frozenset())


def notify_tools_list_changed(*, token_id: str = "") -> int:
    """Push `notifications/tools/list_changed` to active MCP sessions."""
    msg = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed", "params": {}}
    target_id = str(token_id or "").strip()
    notified = 0
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.values())
    for sess in sessions:
        if target_id and str((sess.token_meta or {}).get("id") or "") != target_id:
            continue
        sess.enqueue(msg)
        notified += 1
    return notified


def notify_resources_updated(uri: str) -> int:
    """Push `notifications/resources/updated` to subscribed sessions (or all if empty)."""
    target_uri = str(uri or "").strip()
    if not target_uri:
        return 0
    msg = {"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": {"uri": target_uri}}
    notified = 0
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.values())
    for sess in sessions:
        if target_uri in sess.subscriptions:
            sess.enqueue(msg)
            notified += 1
    return notified


def notify_notices_changed(notice: dict[str, Any] | None = None, *, action: str = "published") -> int:
    """Broadcast active notice updates to all active MCP sessions via logging & resource notifications."""
    mcp_fs_cache.BOARD_CACHE.invalidate_notices()
    item = dict(notice or {})
    level_raw = str(item.get("level") or "warn").lower()
    mcp_level = {"critical": "error", "warn": "warning", "info": "notice"}.get(level_raw, "warning")
    notice_proj = str(item.get("project") or "")
    msg = {
        "jsonrpc": "2.0",
        "method": "notifications/message",
        "params": {
            "level": mcp_level,
            "logger": "allharness.notice",
            "data": {
                "action": action,
                "notice": item,
            },
        },
    }
    notified = 0
    with _SESSIONS_LOCK:
        sessions = list(_SESSIONS.values())
    for sess in sessions:
        if notice_proj and sess.project and sess.project != notice_proj:
            continue
        sess.enqueue(msg)
        notified += 1
    notify_resources_updated("allharness://gateway/notices")
    return notified


def _build_instructions(
    board: Any,
    *,
    role: str = "operator",
    is_local: bool = True,
    toolsets: set[str] | tuple[str, ...] | list[str] | None = None,
    readonly: bool = False,
    project: str = "",
    token_meta: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> str:
    try:
        return mcp_guide.build_initialize_instructions(
            board,
            role=role,
            is_local=is_local,
            toolsets=toolsets,
            readonly=readonly,
            project=project,
            token_meta=token_meta,
            settings=settings,
        )
    except Exception:
        return INSTRUCTIONS


def evict_sessions_by_token(token_id: str, board=None) -> int:
    """Immediately close and remove active sessions bound to a revoked token."""
    tid = str(token_id or "").strip()
    if not tid:
        return 0
    removed = 0
    with _SESSIONS_LOCK:
        sids = [
            sid for sid, sess in _SESSIONS.items()
            if str((sess.token_meta or {}).get("id") or "") == tid
        ]
        for sid in sids:
            sess = _SESSIONS.pop(sid, None)
            if sess is not None:
                sess.closed = True
                removed += 1
        sc_sids = [
            sid for sid, sess in _SOFT_CLOSED_SESSIONS.items()
            if str((sess.token_meta or {}).get("id") or "") == tid
        ]
        for sid in sc_sids:
            sc_sess = _SOFT_CLOSED_SESSIONS.pop(sid, None)
            if sc_sess is not None:
                sc_sess.closed = True
        if board is not None:
            mcp_session_store.purge_disk_sessions_locked(board, token_id=tid)
            _save_sessions_locked(board)
    return removed


def update_sessions_for_token(token_id: str, updated_rec: dict[str, Any], settings: dict[str, Any], board=None) -> tuple[int, int]:
    """Propagate token permission updates to active sessions; evict remote sessions if remote access revoked."""
    tid = str(token_id or "").strip()
    if not tid:
        return 0, 0
    updated_count = 0
    evicted_count = 0
    new_role = str(updated_rec.get("role") or "viewer")
    allow_remote = bool(updated_rec.get("allowRemote"))
    allow_remote_write = bool(settings.get("allowRemoteWrite"))
    with _SESSIONS_LOCK:
        sids = [
            sid for sid, sess in _SESSIONS.items()
            if str((sess.token_meta or {}).get("id") or "") == tid
        ]
        for sid in sids:
            sess = _SESSIONS.get(sid)
            if sess is None:
                continue
            if not sess.is_local and not allow_remote:
                _SESSIONS.pop(sid, None)
                _SOFT_CLOSED_SESSIONS.pop(sid, None)
                sess.closed = True
                evicted_count += 1
                continue
            sess.token_meta = dict(updated_rec)
            if not sess.is_local:
                sess.role = "operator" if (new_role == "operator" and allow_remote_write) else "viewer"
            else:
                sess.role = new_role
            # Re-derive the delegated board credential from the NEW role: a session
            # downgraded to viewer must not keep the operator maintenance key, and an
            # upgraded session must not keep the viewer ticket.
            sess.internal_headers = _internal_headers_for_role(sess.role)
            updated_count += 1
        mcp_session_store.sync_soft_closed_for_token_locked(
            _SOFT_CLOSED_SESSIONS, tid, updated_rec, allow_remote, allow_remote_write, _internal_headers_for_role, board
        )
        if board is not None:
            _save_sessions_locked(board)
    return updated_count, evicted_count


def _record_metric(tool_name: str, elapsed_ms: float, is_err: bool, client_name: str) -> None:
    global _METRICS_TOTAL, _METRICS_ERRORS
    with _METRICS_LOCK:
        _METRICS_TOTAL += 1
        if is_err:
            _METRICS_ERRORS += 1
        entry = _METRICS_BY_TOOL.get(tool_name)
        if entry is None:
            entry = {"calls": 0, "errors": 0, "totalMs": 0.0, "maxMs": 0.0, "durations": deque(maxlen=100)}
            _METRICS_BY_TOOL[tool_name] = entry
        entry["calls"] += 1
        if is_err:
            entry["errors"] += 1
        entry["totalMs"] += elapsed_ms
        if elapsed_ms > entry["maxMs"]:
            entry["maxMs"] = elapsed_ms
        entry["durations"].append(elapsed_ms)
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
        elif method == "notifications/cancelled" and session is not None:
            cid = params.get("requestId")
            if cid is not None:
                session.cancelled_ids.append(cid)
                mcp_runtime.CANCEL_REGISTRY.cancel(session.id, cid)
        _audit_remote_http(board, auth.is_local, method="NOTIFY", status=202, detail=method, headers=headers, peer_ip=auth.client_ip)
        return None, None

    if not isinstance(req_id, (int, str)) or isinstance(req_id, bool):
        return _rpc_error(None, -32600, "Invalid Request"), None

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "").strip()
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        cinfo = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        cname = str(cinfo.get("name") or "mcp-client")[:80]
        cver = str(cinfo.get("version") or "")[:40]
        new_sess = _create_session(auth, version, cname, cver, headers, query, board=board)
        with _METRICS_LOCK:
            _METRICS_BY_PROTOCOL[version] = int(_METRICS_BY_PROTOCOL.get(version) or 0) + 1
        _audit_remote_http(board, auth.is_local, method="RPC", status=200, detail=f"initialize proto={version} client={cname}", headers=headers, peer_ip=auth.client_ip)
        result = {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": True},
                "resources": {"subscribe": True, "listChanged": True},
                "prompts": {"listChanged": True},
                "logging": {},
                "completions": {},
            },
            "serverInfo": SERVER_INFO,
            "instructions": _build_instructions(
                board,
                role=new_sess.role,
                is_local=auth.is_local,
                toolsets=new_sess.toolsets,
                readonly=new_sess.readonly,
                project=auth.project,
                token_meta=auth.token_meta,
                settings=_load_settings(board),
            ),
        }
        liveness.on_mcp_rpc(board, session_id=new_sess.id, agent=new_sess.agent, client_name=new_sess.client_name, method=method, project=auth.project)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}, new_sess

    if method == "ping":
        liveness.on_mcp_rpc(board, session_id=session.id if session else "", agent=session.agent if session else _derive_agent(headers, ""), client_name=session.client_name if session else "", method=method, project=auth.project)
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    # MCP lifecycle: initialization MUST be the first interaction. Apart from
    # ping, every method requires a session created by `initialize` so protocol
    # version, role, and toolsets are negotiated before use.
    if session is None:
        return _rpc_error(req_id, -32002, "Initialization required: send an initialize request before other MCP methods"), None

    if method == "logging/setLevel":
        lvl = str(params.get("level") or "").strip().lower()
        if lvl not in _VALID_LOG_LEVELS:
            return _rpc_error(req_id, -32602, f"Invalid log level: {lvl}"), None
        if session is not None:
            session.log_level = lvl
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None

    if method == "completion/complete":
        ref = params.get("ref")
        arg = params.get("argument")
        if not isinstance(ref, dict) or not isinstance(arg, dict):
            return _rpc_error(req_id, -32602, "Invalid completion params: ref and argument objects required"), None
        ref_type = str(ref.get("type") or "").strip()
        if ref_type not in ("ref/prompt", "ref/resource"):
            return _rpc_error(req_id, -32602, f"Unsupported completion ref type: {ref_type}"), None
        ref_name = str(ref.get("name") if ref_type == "ref/prompt" else (ref.get("uri") or "")).strip()
        arg_name = str(arg.get("name") or "").strip()
        arg_val = str(arg.get("value") or "")
        if not ref_name or not arg_name:
            return _rpc_error(req_id, -32602, "Missing completion ref name/uri or argument name"), None
        comp_ts, comp_ro = (
            (session.toolsets, session.readonly)
            if session
            else _parse_toolsets(query, settings=_load_settings(board), is_local=auth.is_local)
        )
        comp_ctx = ExecContext(
            board=board,
            queue=queue_obj,
            deploy_dispatch=deploy_dispatch,
            internal_headers=auth.internal_headers,
            is_local=auth.is_local,
            role=auth.role,
            agent=_derive_agent(headers, session.client_name if session else ""),
            client_name=session.client_name if session else "stateless",
            version=session.version if session else (protocol_hint or DEFAULT_STATELESS_PROTOCOL),
            toolsets=comp_ts,
            readonly=comp_ro,
            session=session,
            project=auth.project,
            token_meta=dict(auth.token_meta or {}),
        )
        comp_res = mcp_catalog.complete_argument(ref_type, ref_name, arg_name, arg_val, comp_ctx)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"completion": comp_res}}, None

    if session is not None:
        session.calls += 1
        version = session.version
        toolsets = session.toolsets
        readonly = session.readonly
        agent = session.agent
        cname = session.client_name
    else:
        version = protocol_hint or DEFAULT_STATELESS_PROTOCOL
        toolsets, readonly = _parse_toolsets(query, settings=_load_settings(board), is_local=auth.is_local)
        agent = _derive_agent(headers, "")
        cname = "stateless"

    try:
        hdr_tid = int(_header(headers, "X-Task-Id") or 0)
    except ValueError:
        hdr_tid = 0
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
        project=auth.project,
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        task_id=max(0, hdr_tid),
        parent_agent=_header(headers, "X-Parent-Agent").strip()[:40],
        subagent_id=_header(headers, "X-Subagent-Id").strip()[:64],
        request_id=req_id,
        idempotency_key=_header(headers, "X-Idempotency-Key").strip()[:120],
    )
    liveness.on_mcp_rpc(board, session_id=session.id if session else "", agent=agent, client_name=cname, method=method, project=ctx.project)

    if method == "tools/list":
        tools = _cached_tools_list(auth.role, toolsets, readonly)
        fed_tools = mcp_federation.visible_federated_tools(
            board, role=auth.role, toolsets=toolsets, readonly=readonly, is_local=auth.is_local, settings=_load_settings(board)
        )
        if fed_tools:
            tools = tools + fed_tools
        try:
            page, next_cur = mcp_catalog.paginate_items(tools, params.get("cursor"))
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc)), None
        _audit_remote_http(board, auth.is_local, method="RPC", status=200, detail=f"tools/list count={len(page)} role={auth.role}", headers=headers, peer_ip=auth.client_ip)
        res_obj: dict[str, Any] = {"tools": page}
        if next_cur is not None:
            res_obj["nextCursor"] = next_cur
        return {"jsonrpc": "2.0", "id": req_id, "result": res_obj}, None

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _rpc_error(req_id, -32602, "Invalid tool call params"), None
        tool = mcp_catalog.TOOLS_BY_NAME.get(name)
        if tool is None:
            fed_spec = mcp_federation.resolve_tool(board, name)
            if fed_spec is not None:
                return mcp_federation.handle_federated_tool_call(
                    spec=fed_spec, req_id=req_id, name=name, arguments=arguments, params=params,
                    ctx=ctx, session=session, version=version, auth=auth, cname=cname, board=board,
                ), None
            return _rpc_error(req_id, -32602, f"Unknown tool: {name}"), None

        def _persist_op_log(rec: mcp_audit.StepRecorder, *, ok_flag: bool, elapsed_ms: float, detail_msg: str) -> None:
            if board is None or not getattr(board, "dir", None):
                return
            try:
                tmeta = ctx.token_meta or {}
                mcp_audit.get_store(board).record_operation(
                    {
                        "opId": rec.op_id,
                        "tsEpoch": rec.started_at,
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec.started_at)),
                        "category": mcp_audit.infer_category(name, tool.toolset),
                        "toolset": tool.toolset,
                        "tool": name,
                        "action": rec.action or tool.toolset,
                        "project": rec.project or ctx.project or "",
                        "path": rec.path or str(arguments.get("path") or ""),
                        "workspaceMode": rec.workspace_mode or str(arguments.get("workspace") or ""),
                        "actor": ctx.agent or "",
                        "clientName": cname,
                        "sessionId": session.id[:12] if session is not None else "",
                        "tokenLabel": tmeta.get("label") or ctx.agent or "",
                        "tokenPrefix": tmeta.get("prefix") or "",
                        "role": ctx.role,
                        "isLocal": ctx.is_local,
                        "clientIp": ctx.client_ip,
                        "clientOrigin": ctx.client_origin,
                        "clientHost": ctx.client_host,
                        "ok": ok_flag,
                        "durationMs": elapsed_ms,
                        "argsSummary": mcp_audit.summarize_args(arguments),
                        "detail": detail_msg,
                        "meta": rec.meta,
                    },
                    rec.snapshot_steps(),
                )
            except Exception:
                pass

        rec = mcp_audit.StepRecorder(
            tool=name,
            toolset=tool.toolset,
            project=str(arguments.get("project") or ctx.project or "").strip(),
            path=str(arguments.get("path") or "").strip(),
            workspace_mode=str(arguments.get("workspace") or "").strip(),
        )
        ctx.step_recorder = rec

        visible_names = _cached_visible_names(auth.role, toolsets, readonly)
        if name not in visible_names:
            err_msg = f"Tool '{name}' is not enabled for role '{auth.role}'"
            rec.add("auth_guard", "权限校验", target=name, status="err", detail=err_msg)
            _persist_op_log(rec, ok_flag=False, elapsed_ms=0.0, detail_msg=err_msg)
            return _rpc_error(req_id, -32602, err_msg), None

        arguments, _ = mcp_tool_ergonomics.normalize_tool_arguments(name, arguments, tool.schema)
        err = mcp_catalog.validate_schema(arguments, tool.schema)
        if err:
            rec.add("validate", "参数校验", target=name, status="err", detail=err)
            _persist_op_log(rec, ok_flag=False, elapsed_ms=0.0, detail_msg=err)
            if version == "2025-11-25":
                enriched = mcp_tool_ergonomics.enrich_schema_error(err, arguments, tool.schema)
                res = mcp_catalog.format_tool_result(enriched, is_error=True, protocol_version=version)
                return {"jsonrpc": "2.0", "id": req_id, "result": res}, None
            return _rpc_error(req_id, -32602, f"Invalid tool arguments: {err}"), None

        rec.add("validate", "参数校验通过", target=name, status="ok", detail=mcp_audit.summarize_args(arguments))
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        prog_token = meta.get("progressToken") if isinstance(meta.get("progressToken"), (str, int)) else None
        if prog_token is not None and session is not None:
            ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 0, "total": 1})

        if not ctx.task_id and arguments.get("taskId"):
            try:
                ctx.task_id = max(0, int(arguments.get("taskId") or 0))
            except (TypeError, ValueError):
                pass
        idem_key = (
            ctx.idempotency_key
            or str(meta.get("idempotencyKey") or "").strip()
            or str(arguments.get("idempotencyKey") or "").strip()
        )[:120]
        ctx.idempotency_key = idem_key
        rt_store = mcp_runtime.get_runtime_store(board) if idem_key else None
        idem_scope = f"{auth.fingerprint}:{name}"
        if rt_store is not None and idem_key:
            state, cached_obj, cached_err = rt_store.check_or_begin_idempotency(idem_key, idem_scope, name)
            if state == "hit":
                res = mcp_catalog.format_tool_result(cached_obj, is_error=cached_err, protocol_version=version)
                return {"jsonrpc": "2.0", "id": req_id, "result": res}, None
            if state == "in_progress":
                return _rpc_error(req_id, -32000, f"Idempotent request '{idem_key}' is currently in progress"), None

        sid_str = session.id if session else ""
        cancel_tok = mcp_runtime.CANCEL_REGISTRY.register(sid_str, req_id)
        ctx.cancel_token = cancel_tok
        ctx.cancel_event = cancel_tok.event

        _lv_cid = liveness.on_mcp_call_start(board, session_id=sid_str, agent=agent, client_name=cname, tool=name, arguments=arguments, project=rec.project or ctx.project)
        t0 = time.perf_counter()
        try:
            obj, is_err = _execute_counted_tool(tool, arguments, ctx)
            if rt_store is not None and idem_key:
                rt_store.complete_idempotency(idem_key, idem_scope, obj, is_err)
        except Exception:
            if rt_store is not None and idem_key:
                rt_store.abort_idempotency(idem_key, idem_scope)
            raise
        finally:
            mcp_runtime.CANCEL_REGISTRY.unregister(sid_str, req_id)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        liveness.on_mcp_call_end(board, _lv_cid, ok=not is_err, duration_ms=elapsed_ms)
        _record_metric(name, elapsed_ms, is_err, cname)
        if prog_token is not None and session is not None:
            ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 1, "total": 1})
        res_detail = ""
        if isinstance(obj, dict):
            if obj.get("project") and not rec.project:
                rec.set_context(project=str(obj.get("project") or ""))
            res_detail = str(obj.get("error") or obj.get("message") or obj.get("stage") or obj.get("shortHash") or "")
        rec.add(
            "complete",
            "执行完成" if not is_err else "执行失败",
            target=rec.path or rec.project or name,
            status="ok" if not is_err else "err",
            duration_ms=elapsed_ms,
            detail=res_detail or ("ok" if not is_err else "error"),
        )
        _persist_op_log(rec, ok_flag=not is_err, elapsed_ms=elapsed_ms, detail_msg=res_detail or ("ok" if not is_err else "error"))
        if isinstance(obj, dict) and not is_err and name != "gateway_notices" and "activeNotices" not in obj:
            try:
                active = mcp_fs_cache.BOARD_CACHE.get_active_notices(
                    board, ctx.project, lambda: notices_store.list_active_notices(board.storage, project=ctx.project)
                )
                if active:
                    obj = dict(obj)
                    obj["activeNotices"] = notices_store.compact_notices(active)
            except Exception:
                pass
        if isinstance(obj, dict) and not is_err and ("_image" in obj or "_images" in obj) and "media" not in obj and "inlineImage" not in obj:
            obj = mcp_media.auto_publish_tool_images(board, ctx, name, obj)
        res = mcp_catalog.format_tool_result(obj, is_error=is_err, protocol_version=version)
        return {"jsonrpc": "2.0", "id": req_id, "result": res}, None

    if method == "resources/list":
        all_res = mcp_catalog.list_resources(auth.role) + mcp_federation.list_federated_resources(
            board, is_local=auth.is_local, settings=_load_settings(board)
        )
        try:
            page, next_cur = mcp_catalog.paginate_items(all_res, params.get("cursor"))
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc)), None
        res_obj = {"resources": page}
        if next_cur is not None:
            res_obj["nextCursor"] = next_cur
        return {"jsonrpc": "2.0", "id": req_id, "result": res_obj}, None

    if method == "resources/templates/list":
        try:
            page, next_cur = mcp_catalog.paginate_items(mcp_catalog.list_resource_templates(auth.role), params.get("cursor"))
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc)), None
        res_obj = {"resourceTemplates": page}
        if next_cur is not None:
            res_obj["nextCursor"] = next_cur
        return {"jsonrpc": "2.0", "id": req_id, "result": res_obj}, None

    if method == "resources/read":
        uri = str(params.get("uri") or "").strip()
        if not uri:
            return _rpc_error(req_id, -32602, "Missing resource uri"), None
        content = mcp_catalog.read_resource(uri, ctx)
        if content is None and uri.startswith("mcp://"):
            content = mcp_federation.read_federated_resource(board, uri, ctx)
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
        all_prompts = mcp_catalog.list_prompts(auth.role) + mcp_federation.list_federated_prompts(
            board, is_local=auth.is_local, settings=_load_settings(board)
        )
        try:
            page, next_cur = mcp_catalog.paginate_items(all_prompts, params.get("cursor"))
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc)), None
        res_obj = {"prompts": page}
        if next_cur is not None:
            res_obj["nextCursor"] = next_cur
        return {"jsonrpc": "2.0", "id": req_id, "result": res_obj}, None

    if method == "prompts/get":
        pname = str(params.get("name") or "").strip()
        pargs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        res = mcp_catalog.get_prompt(pname, pargs, auth.role)
        if res is None:
            res = mcp_federation.get_federated_prompt(board, pname, pargs, ctx)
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
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Request-Id": secrets.token_hex(6),
    }
    if extra_headers:
        hdrs.update(extra_headers)
    if len(raw) > GZIP_THRESHOLD_BYTES and "gzip" in accept_encoding.lower():
        raw = gzip.compress(raw, compresslevel=1)
        hdrs["Content-Encoding"] = "gzip"
        vary = hdrs.get("Vary", "")
        hdrs["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
    hdrs["Content-Length"] = str(len(raw))
    return status, hdrs, raw


def _manifest_payload() -> dict[str, Any]:
    return mcp_runtime.build_manifest_payload(
        version=SERVER_INFO["version"],
        supported_protocols=SUPPORTED_PROTOCOLS,
        max_body_bytes=MAX_BODY_BYTES,
        max_batch_items=MAX_BATCH_ITEMS,
        max_sessions=MAX_SESSIONS,
        session_ttl_sec=SESSION_TTL_SEC,
        max_sse_clients=MAX_SSE_CLIENTS,
    )


def _audit_remote_http(board, is_local: bool, *, method: str, status: int, detail: str = "", headers=None, peer_ip: str = "") -> None:
    if is_local or board is None or not getattr(board, "dir", None):
        return
    try:
        cip, corg, chost = _client_net_info(headers, peer_ip) if (headers is not None or peer_ip) else ("", "", "")
        mcp_settings.get_store(board).record_audit({
            "tool": "mcp_http",
            "project": "",
            "path": method,
            "action": "http",
            "tokenLabel": "",
            "tokenPrefix": "",
            "role": "",
            "isLocal": False,
            "clientIp": cip,
            "clientOrigin": corg,
            "clientHost": chost,
            "ok": 200 <= status < 300,
            "detail": f"HTTP {status} {detail}"[:180],
        })
    except Exception:
        pass


def handle_post(headers, body: bytes, query: dict, is_local: bool, board, queue_obj=None,
                deploy_dispatch=None, peer_ip: str = "") -> tuple[int, dict[str, str], bytes]:
    """Pure testable handler for POST /_board/mcp."""
    global _METRICS_RATE_LIMITED
    settings = _load_settings(board)
    origin_ok, origin = _origin_allowed(headers, settings)
    cors = _cors_headers(origin, settings)
    if not settings.get("enabled", True):
        _audit_remote_http(board, is_local, method="POST", status=503, detail="disabled", headers=headers, peer_ip=peer_ip)
        return _json_response(503, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "MCP server is disabled in gateway settings"}}, extra_headers=cors)
    if not origin_ok:
        _audit_remote_http(board, is_local, method="POST", status=403, detail=f"forbidden origin={origin or _header(headers, 'Origin')}", headers=headers, peer_ip=peer_ip)
        return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Forbidden Origin"}}, extra_headers=cors)

    if len(body) > MAX_BODY_BYTES:
        return _json_response(413, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Payload too large"}}, extra_headers=cors)

    gw_id = _header(headers, "X-AllHarness-Gateway-Id").strip()
    try:
        hop = int(_header(headers, "X-AllHarness-Federation-Hop") or 0)
    except ValueError:
        hop = 0
    if (gw_id and gw_id == mcp_upstream_pool.GATEWAY_INSTANCE_ID) or hop >= 2:
        return _json_response(400, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "MCP federation loop detected"}}, extra_headers=cors)

    proto_hdr = _header(headers, "MCP-Protocol-Version").strip()
    if proto_hdr and proto_hdr not in SUPPORTED_PROTOCOLS:
        _audit_remote_http(board, is_local, method="POST", status=400, detail=f"unsupported proto={proto_hdr}", headers=headers, peer_ip=peer_ip)
        return _json_response(400, {"jsonrpc": "2.0", "error": {"code": -32600, "message": f"Unsupported MCP-Protocol-Version: {proto_hdr}"}}, extra_headers=cors)

    auth, auth_status, auth_msg = resolve_auth(headers, is_local, board, query=query, peer_ip=peer_ip)
    if auth is None:
        if not is_local:
            cip, _, _ = _client_net_info(headers, peer_ip)
            fail_limit = int(settings.get("authFailLimitPerMin", 30) or 0)
            allowed_fail, retry_after = _RATE_LIMITER.allow(f"authfail:{cip or 'remote'}", fail_limit)
            if not allowed_fail:
                with _METRICS_LOCK:
                    _METRICS_RATE_LIMITED += 1
                _audit_remote_http(board, is_local, method="POST", status=429, detail="auth failure rate limit exceeded", headers=headers, peer_ip=peer_ip)
                return _json_response(429, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Too many failed authentication attempts"}}, extra_headers={**cors, "Retry-After": str(retry_after)})
        hdrs = dict(cors)
        if auth_status == 401:
            base_org = mcp_oauth.resolve_base_origin(headers, settings)
            hdrs["WWW-Authenticate"] = f'Bearer realm="AllHarness", resource_metadata="{base_org}/_board/mcp/oauth-protected-resource"'
        _audit_remote_http(board, is_local, method="POST", status=auth_status, detail=auth_msg, headers=headers, peer_ip=peer_ip)
        return _json_response(auth_status, {"jsonrpc": "2.0", "error": {"code": -32001, "message": auth_msg}}, extra_headers=hdrs)

    sid = _header(headers, "Mcp-Session-Id").strip()
    if not is_local:
        rpm_limit = int(settings.get("rateLimitRpm", 1200) or 0)
        rate_key = f"rpc:{auth.fingerprint}:{sid}" if sid else f"rpc:{auth.fingerprint}"
        allowed_rpc, retry_after = _RATE_LIMITER.allow(rate_key, rpm_limit)
        if not allowed_rpc:
            with _METRICS_LOCK:
                _METRICS_RATE_LIMITED += 1
            _audit_remote_http(board, is_local, method="POST", status=429, detail=f"rate limit exceeded fp={auth.fingerprint[:8]}", headers=headers, peer_ip=peer_ip)
            return _json_response(429, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Rate limit exceeded"}}, extra_headers={**cors, "Retry-After": str(retry_after)})

    session: Session | None = None
    renewed_session = False
    if sid:
        session, renewed_session = _get_session_with_renewal(sid, board=board, auth=auth, allow_renew=not is_local)
        if session is None:
            _audit_remote_http(board, is_local, method="POST", status=404, detail=f"unknown sid={sid[:8]}", headers=headers, peer_ip=peer_ip)
            return _json_response(404, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Unknown or expired Mcp-Session-Id"}}, extra_headers=cors)
        if session.auth_fp != auth.fingerprint:
            _audit_remote_http(board, is_local, method="POST", status=403, detail=f"sid mismatch sid={sid[:8]}", headers=headers, peer_ip=peer_ip)
            return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Session credential mismatch"}}, extra_headers=cors)

    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception:
        _audit_remote_http(
            board, is_local, method="POST", status=400,
            detail=f"parse error len={len(body)} te={_header(headers, 'Transfer-Encoding')[:24]} cl={_header(headers, 'Content-Length')[:16]}",
            headers=headers,
            peer_ip=peer_ip,
        )
        return _json_response(400, _rpc_error(None, -32700, "Parse error"), extra_headers=cors)

    if session is None and not is_local and bool(auth.token_meta):
        should_resume = False
        if isinstance(parsed, dict):
            should_resume = ("id" in parsed) and (parsed.get("method") not in ("initialize", "ping"))
        elif isinstance(parsed, list):
            has_init = any(isinstance(it, dict) and it.get("method") == "initialize" for it in parsed)
            has_non_ping = any(isinstance(it, dict) and ("id" in it) and it.get("method") not in ("initialize", "ping") for it in parsed)
            should_resume = has_non_ping and not has_init
        if should_resume:
            req_ag = (_header(headers, "X-MCP-Agent") or _header(headers, "X-Agent-Name")).strip()
            req_ro = True if str((query.get("readonly") or [""])[0]).lower() in ("1", "true", "yes") else None
            req_ts = _parse_toolsets(query, settings=settings, is_local=is_local)[0] if "toolsets" in query else None
            req_proj = str((query.get("project") or [""])[0]).strip()
            resumed, was_resumed = _resume_remote_session_for_auth(
                auth, board=board, req_agent=req_ag, req_readonly=req_ro, req_toolsets=req_ts, req_project=req_proj
            )
            if resumed is not None:
                session = resumed
                renewed_session = was_resumed

    accept_enc = _header(headers, "Accept-Encoding")
    negotiated_proto = session.version if session is not None else (proto_hdr or DEFAULT_STATELESS_PROTOCOL)

    if isinstance(parsed, list):
        if len(parsed) > MAX_BATCH_ITEMS or len(parsed) == 0:
            return _json_response(400, _rpc_error(None, -32600, "Invalid batch size"), extra_headers=cors)
        responses, created_sid, new_sess_obj = mcp_runtime.execute_rpc_batch(
            parsed,
            auth=auth,
            session=session,
            headers=headers,
            query=query,
            board=board,
            queue_obj=queue_obj,
            deploy_dispatch=deploy_dispatch,
            protocol_hint=proto_hdr,
            handle_rpc_item_fn=_handle_rpc_item,
        )
        if new_sess_obj is not None:
            negotiated_proto = new_sess_obj.version
        if not responses:
            return 202, {**cors, "MCP-Protocol-Version": negotiated_proto, "Content-Length": "0"}, b""
        extra = {**cors, "MCP-Protocol-Version": negotiated_proto}
        if created_sid:
            extra["Mcp-Session-Id"] = created_sid
        elif renewed_session and session is not None:
            extra["Mcp-Session-Id"] = session.id
            extra["X-MCP-Session-Renewed"] = "1"
        return _json_response(200, responses, extra_headers=extra, accept_encoding=accept_enc)

    resp, new_sess = _handle_rpc_item(
        parsed, auth=auth, session=session, headers=headers, query=query,
        board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
        protocol_hint=proto_hdr,
    )
    if new_sess is not None:
        negotiated_proto = new_sess.version
    if resp is None:
        return 202, {**cors, "MCP-Protocol-Version": negotiated_proto, "Content-Length": "0"}, b""
    extra = {**cors, "MCP-Protocol-Version": negotiated_proto}
    if new_sess is not None:
        extra["Mcp-Session-Id"] = new_sess.id
    elif renewed_session and session is not None:
        extra["Mcp-Session-Id"] = session.id
        extra["X-MCP-Session-Renewed"] = "1"
    return _json_response(200, resp, extra_headers=extra, accept_encoding=accept_enc)


def _admin_status(headers, is_local: bool, board) -> tuple[int, dict[str, str], bytes]:
    return mcp_runtime.build_admin_status(headers, is_local, board)


def _send_tuple(handler, status: int, hdrs: dict[str, str], payload: bytes, *, head_only: bool = False) -> None:
    handler.send_response(status)
    for k, v in hdrs.items():
        handler.send_header(k, v)
    handler.end_headers()
    if not head_only and payload:
        handler.wfile.write(payload)
    try:
        handler.wfile.flush()
    except Exception:
        pass


def _write_sse_message(handler, eid: str, msg: dict[str, Any]) -> None:
    data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    frame = (f"id: {eid}\nevent: message\ndata: " if eid else "event: message\ndata: ").encode("utf-8") + data + b"\n\n"
    handler.wfile.write(frame)


def _stream_sse_loop(handler, session: Session, board, *, legacy_endpoint: bool = False, last_event_id: str = "") -> None:
    global _ACTIVE_SSE
    with _SSE_LOCK:
        if _ACTIVE_SSE >= MAX_SSE_CLIENTS:
            status, hdrs, body = _json_response(429, {"ok": False, "error": "Too many SSE connections"})
            _send_tuple(handler, status, hdrs, body)
            return
        _ACTIVE_SSE += 1

    try:
        conn = getattr(handler, "connection", None)
        if conn is not None and hasattr(conn, "settimeout"):
            try:
                conn.settimeout(mcp_session_store.SSE_WRITE_TIMEOUT_SEC)
            except Exception:
                pass
        liveness.on_mcp_sse(board, session_id=session.id, agent=session.agent, client_name=session.client_name, connected=True)
        handler.close_connection = True
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.send_header("X-Accel-Buffering", "no")
        handler.send_header("Mcp-Session-Id", session.id)
        handler.end_headers()

        if legacy_endpoint:
            endpoint_line = f"event: endpoint\ndata: /_board/mcp/messages?sessionId={session.id}\n\n"
            handler.wfile.write(endpoint_line.encode("utf-8"))
        else:
            handler.wfile.write(b": connected\n\n")
        handler.wfile.write(b"retry: 2000\n\n")

        if last_event_id:
            for eid, msg in session.replay_after(last_event_id):
                _write_sse_message(handler, eid, msg)
        handler.wfile.flush()

        last_rev = getattr(board, "revision", 0) if board is not None else 0
        last_keepalive = time.monotonic()

        def _touch_sse_session() -> None:
            now_wall = time.time()
            session.last_seen = now_wall
            if board is not None and (now_wall - float(getattr(session, "last_persisted", 0.0) or 0.0)) >= SESSION_TOUCH_PERSIST_SEC:
                with _SESSIONS_LOCK:
                    _save_sessions_locked(board)

        while not session.closed:
            try:
                msg = session.queue.get(timeout=0.15)
                if isinstance(msg, tuple) and len(msg) == 2:
                    eid, msg = str(msg[0]), msg[1]
                else:
                    eid = session.event_id_for(msg)
                _write_sse_message(handler, eid, msg)
                handler.wfile.flush()
                last_keepalive = time.monotonic()
                _touch_sse_session()
            except queue.Empty:
                pass

            if session.closed:
                break

            if board is not None and session.subscriptions:
                cur_rev = getattr(board, "revision", 0)
                if cur_rev != last_rev:
                    last_rev = cur_rev
                    for uri in list(session.subscriptions):
                        session.enqueue({"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": {"uri": uri}})

            now = time.monotonic()
            if now - last_keepalive >= SSE_KEEPALIVE_SEC:
                handler.wfile.write(b": keepalive\n\n")
                handler.wfile.flush()
                last_keepalive = now
                _touch_sse_session()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return
    finally:
        liveness.on_mcp_sse(board, session_id=session.id, agent=session.agent, client_name=session.client_name, connected=False)
        with _SSE_LOCK:
            _ACTIVE_SSE = max(0, _ACTIVE_SSE - 1)


def serve(handler, *, method: str, route: str, query: dict, body: bytes,
          is_local: bool, board, queue=None, deploy_dispatch=None) -> None:
    """Handle all /_board/mcp* HTTP requests on the gateway handler."""
    http_fast.enable_tcp_nodelay(getattr(handler, "connection", None))
    method = method.upper()
    settings = _load_settings(board)
    origin_ok, origin = _origin_allowed(handler.headers, settings)
    cors = _cors_headers(origin, settings)
    peer_ip = str(handler.client_address[0]) if getattr(handler, "client_address", None) else ""

    if method == "OPTIONS":
        if not origin_ok:
            _send_tuple(handler, 403, {"Content-Length": "0"}, b"")
            return
        hdrs = {
            **cors,
            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": (
                "Authorization, Content-Type, Mcp-Session-Id, MCP-Protocol-Version, "
                f"Last-Event-ID, X-Maintenance-Key, {env_compat.PROJECT_HEADER}, {env_compat.PROJECT_TOKEN_HEADER}, "
                f"{env_compat.LEGACY_PROJECT_HEADER}, {env_compat.LEGACY_PROJECT_TOKEN_HEADER}, "
                "X-Agent-Name, X-Task-Id, X-Parent-Agent, X-Subagent-Id, X-Idempotency-Key, "
                "X-Expected-Sha256, X-Upload-Id, X-Upload-Offset, X-Upload-Final, "
                "X-Content-Sha256, Range, If-None-Match"
            ),
            "Access-Control-Max-Age": "600",
            "Content-Length": "0",
        }
        _send_tuple(handler, 204, hdrs, b"")
        return

    if mcp_io_http.handle_route(
        handler, method=method, route=route, query=query, body=body,
        is_local=is_local, board=board, cors_headers=cors, peer_ip=peer_ip,
    ):
        return
    if mcp_media.handle_http_route(
        handler, method=method, route=route, query=query, body=body,
        is_local=is_local, board=board, cors_headers=cors, peer_ip=peer_ip,
    ):
        return

    if route == "/_board/mcp/manifest" and method in ("GET", "HEAD"):
        status, hdrs, payload = _json_response(200, _manifest_payload(), extra_headers=cors)
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    oauth_res = mcp_oauth.handle_route(
        method=method, route=route, query=query, headers=handler.headers,
        body=body, is_local=is_local, board=board, cors_headers=cors, peer_ip=peer_ip,
    )
    if oauth_res is not None:
        o_status, o_hdrs, o_payload = oauth_res
        _send_tuple(handler, o_status, o_hdrs, o_payload, head_only=(method == "HEAD"))
        return

    if route.startswith("/_board/mcp/admin/external"):
        from . import mcp_external_api
        ext_res = mcp_external_api.handle_route(method, route, query, handler.headers, body, is_local, board)
        if ext_res is not None:
            e_status, e_hdrs, e_payload = ext_res
            _send_tuple(handler, e_status, e_hdrs, e_payload, head_only=(method == "HEAD"))
            return

    if route == "/_board/mcp/admin/oauth/rotate" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "重置 OAuth 凭据需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        creds = mcp_oauth.get_store(board).rotate_credentials()
        status, hdrs, payload = _json_response(200, {"ok": True, "oauth": creds})
        _send_tuple(handler, status, hdrs, payload)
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
            rec, plaintext = mcp_tokens.get_store(board).create(
                req.get("label", ""),
                req.get("role", "viewer"),
                projects=req.get("projects"),
                allow_remote=bool(req["allowRemote"]) if "allowRemote" in req else None,
                expires_days=int(req.get("expiresDays") or 0),
            )
        except Exception as exc:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": str(exc)})
            _send_tuple(handler, status, hdrs, payload)
            return
        status, hdrs, payload = _json_response(200, {"ok": True, "token": plaintext, "record": rec})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/settings" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "修改 MCP 设置需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            updated = mcp_settings.get_store(board).update(req)
        except Exception as exc:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": str(exc)})
            _send_tuple(handler, status, hdrs, payload)
            return
        notified = notify_tools_list_changed()
        if isinstance(req, dict) and ("customInstructions" in req or "autoInstructions" in req):
            notify_resources_updated("allharness://guide/playbook")
        status, hdrs, payload = _json_response(200, {"ok": True, "settings": updated, "notifiedSessions": notified})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/projects" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "修改项目权限需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            pkey = str(req.get("project") or "").strip()
            policy = mcp_settings.get_store(board).set_project(
                pkey,
                enabled=req.get("enabled") if "enabled" in req else None,
                writable=req.get("writable") if "writable" in req else None,
            )
        except Exception as exc:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": str(exc)})
            _send_tuple(handler, status, hdrs, payload)
            return
        notified = notify_tools_list_changed()
        status, hdrs, payload = _json_response(200, {"ok": True, "project": pkey, "policy": policy, "notifiedSessions": notified})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/tool-health" and method in ("GET", "HEAD"):
        auth = board_api.auth_context(handler.headers, is_local, False, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "查看工具健康度需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return
        qval = lambda k, d="": str((query.get(k) or [d])[0] or d).strip()
        try:
            win_h = float(qval("windowHours", "24") or 24.0)
        except ValueError:
            win_h = 24.0
        try:
            lim = int(qval("limit", "30") or 30)
        except ValueError:
            lim = 30
        only_fail = qval("onlyFailing").lower() in ("1", "true", "yes")
        res = mcp_tool_ergonomics.compute_tool_health(
            board, window_hours=win_h, project=qval("project"), tool=qval("tool"), limit=lim, only_failing=only_fail
        )
        status, hdrs, payload = _json_response(200, res, accept_encoding=_header(handler.headers, "Accept-Encoding"))
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route in ("/_board/mcp/admin/logs", "/_board/mcp/admin/audit") and method in ("GET", "HEAD"):
        auth = board_api.auth_context(handler.headers, is_local, False, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "查看审计日志需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return
        qval = lambda k, d="": str((query.get(k) or [d])[0] or d).strip()
        try:
            pg = int(qval("page", "1") or 1)
        except ValueError:
            pg = 1
        default_ps = "80" if route.endswith("/audit") else "20"
        try:
            ps = int(qval("pageSize", default_ps) or default_ps)
        except ValueError:
            ps = int(default_ps)
        try:
            bid = int(qval("beforeId", "0") or 0)
        except ValueError:
            bid = 0
        res = mcp_settings.get_store(board).query_logs(
            page=pg,
            page_size=ps,
            before_id=bid,
            project=qval("project"),
            tool=qval("tool"),
            toolset=qval("toolset"),
            category=qval("category"),
            scope=qval("scope", "all"),
            result=qval("result", "all"),
            q=qval("q"),
        )
        if route.endswith("/audit"):
            res = dict(res)
            res["audit"] = res.get("items") or []
        status, hdrs, payload = _json_response(200, res, accept_encoding=_header(handler.headers, "Accept-Encoding"))
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route == "/_board/mcp/admin/logs/detail" and method in ("GET", "HEAD"):
        auth = board_api.auth_context(handler.headers, is_local, False, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "查看操作步骤详情需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return
        qval = lambda k, d="": str((query.get(k) or [d])[0] or d).strip()
        try:
            lid = int(qval("id", "0") or 0)
        except ValueError:
            lid = 0
        oid = qval("opId")
        detail_res = mcp_settings.get_store(board).get_log_detail(log_id=lid, op_id=oid)
        if detail_res is None:
            status, hdrs, payload = _json_response(404, {"ok": False, "error": "Log record not found"})
        else:
            status, hdrs, payload = _json_response(200, detail_res, accept_encoding=_header(handler.headers, "Accept-Encoding"))
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route == "/_board/mcp/admin/tokens/revoke" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "吊销 MCP 令牌需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            tok_id = str(req.get("id") or "")
            removed = mcp_tokens.get_store(board).revoke(tok_id)
        except Exception:
            tok_id = ""
            removed = False
        evicted = evict_sessions_by_token(tok_id, board=board) if removed and tok_id else 0
        status, hdrs, payload = _json_response(200 if removed else 404, {"ok": removed, "evictedSessions": evicted})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/tokens/update" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "修改 MCP 令牌需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
            updated = mcp_tokens.get_store(board).update(
                str(req.get("id") or ""),
                label=req.get("label") if "label" in req else None,
                role=req.get("role") if "role" in req else None,
                projects=req.get("projects") if "projects" in req else None,
                allow_remote=bool(req["allowRemote"]) if "allowRemote" in req else None,
            )
        except Exception as exc:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": str(exc)})
            _send_tuple(handler, status, hdrs, payload)
            return
        if updated is None:
            status, hdrs, payload = _json_response(404, {"ok": False, "error": "Token not found"})
            _send_tuple(handler, status, hdrs, payload)
            return
        tid = str(updated.get("id") or "")
        _, evicted = update_sessions_for_token(tid, updated, settings, board=board)
        notified = notify_tools_list_changed(token_id=tid)
        status, hdrs, payload = _json_response(200, {"ok": True, "record": updated, "notifiedSessions": notified, "evictedSessions": evicted})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/sessions/terminate" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "终止 MCP 会话需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
        except Exception:
            req = {}
        target_id = str(req.get("id") or "").strip()
        kill_all = bool(req.get("all"))
        terminated = 0
        with _SESSIONS_LOCK:
            if kill_all:
                for sess in _SESSIONS.values():
                    sess.closed = True
                    terminated += 1
                _SESSIONS.clear()
                for sess in _SOFT_CLOSED_SESSIONS.values():
                    sess.closed = True
                _SOFT_CLOSED_SESSIONS.clear()
                mcp_session_store.purge_disk_sessions_locked(board, clear_all=True)
            elif target_id:
                matches = [sid for sid in _SESSIONS if sid == target_id or sid.startswith(target_id)]
                for sid in matches:
                    sess = _SESSIONS.pop(sid, None)
                    if sess is not None:
                        sess.closed = True
                        terminated += 1
                sc_matches = [sid for sid in _SOFT_CLOSED_SESSIONS if sid == target_id or sid.startswith(target_id)]
                for sid in sc_matches:
                    sc_sess = _SOFT_CLOSED_SESSIONS.pop(sid, None)
                    if sc_sess is not None:
                        sc_sess.closed = True
                mcp_session_store.purge_disk_sessions_locked(board, sids=set(matches) | set(sc_matches))
            _save_sessions_locked(board)
        status, hdrs, payload = _json_response(200, {"ok": True, "terminated": terminated})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/notify" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "广播 MCP 通知需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
        except Exception:
            req = {}
        kind = str(req.get("kind") or "tools").strip().lower()
        if kind == "resources":
            notified = notify_resources_updated(str(req.get("uri") or "allharness://gateway/overview"))
        else:
            notified = notify_tools_list_changed()
        status, hdrs, payload = _json_response(200, {"ok": True, "notifiedSessions": notified})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/metrics/reset" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "重置 MCP 指标需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        global _METRICS_TOTAL, _METRICS_ERRORS, _METRICS_RATE_LIMITED
        with _METRICS_LOCK:
            _METRICS_TOTAL = 0
            _METRICS_ERRORS = 0
            _METRICS_RATE_LIMITED = 0
            _METRICS_BY_TOOL.clear()
            _METRICS_BY_PROTOCOL.clear()
            _RECENT_CALLS.clear()
        status, hdrs, payload = _json_response(200, {"ok": True})
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp/admin/clients" and method in ("GET", "HEAD"):
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "查看桌面客户端状态需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return
        port = getattr(board, "port", 8790) or 8790
        items = gui_client_bridge.list_gui_clients_overview(board, gateway_url=f"http://127.0.0.1:{port}/_board/mcp")
        status, hdrs, payload = _json_response(200, {"ok": True, "items": items})
        _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
        return

    if route == "/_board/mcp/admin/clients/configure" and method == "POST":
        auth = board_api.auth_context(handler.headers, is_local, True, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "写入客户端官方 MCP 配置需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            req = json.loads(body or b"{}")
        except Exception:
            status, hdrs, payload = _json_response(400, {"ok": False, "error": "Invalid JSON body"})
            _send_tuple(handler, status, hdrs, payload)
            return
        client_id = str(req.get("client") or "").strip()
        action = str(req.get("action") or "install").strip().lower()
        port = getattr(board, "port", 8790) or 8790
        base_url = f"http://127.0.0.1:{port}/_board/mcp"
        if action == "remove":
            res = gui_client_bridge.remove_client_mcp(client_id)
        elif action == "install":
            target_url = str(req.get("url") or "").strip() or base_url
            if not (target_url.startswith("http://") or target_url.startswith("https://")):
                status, hdrs, payload = _json_response(400, {"ok": False, "error": "MCP URL 必须以 http:// 或 https:// 开头"})
                _send_tuple(handler, status, hdrs, payload)
                return
            tok = str(req.get("token") or "").strip()
            minted_prefix = ""
            if not tok and board is not None:
                rec, plaintext = mcp_tokens.get_store(board).create(
                    label=f"auto-{client_id or 'client'}",
                    role="operator",
                    allow_remote=False,
                    projects=[],
                    expires_days=0,
                )
                tok = plaintext
                minted_prefix = str(rec.get("prefix") or "")
            res = gui_client_bridge.configure_client_mcp(client_id, url=target_url, token=tok)
            if res.get("ok") and minted_prefix:
                res["tokenPrefix"] = minted_prefix
        else:
            res = {"ok": False, "error": f"不支持的动作: {action}"}
        res["guiClients"] = gui_client_bridge.list_gui_clients_overview(board, gateway_url=base_url)
        status, hdrs, payload = _json_response(200 if res.get("ok") else 400, res)
        _send_tuple(handler, status, hdrs, payload)
        return

    if route == "/_board/mcp":
        if method == "POST":
            with _count_http_post():
                status, hdrs, payload = handle_post(
                    handler.headers, body, query, is_local, board, queue, deploy_dispatch, peer_ip=peer_ip
                )
                _send_tuple(handler, status, hdrs, payload)
            return
        if method == "DELETE":
            if not settings.get("enabled", True):
                status, hdrs, payload = _json_response(503, {"ok": False, "error": "MCP server is disabled"}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            if not origin_ok:
                status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board, query=query, peer_ip=peer_ip)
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
                del_status, del_err = mcp_session_store.soft_close_or_delete_session_locked(
                    sid,
                    is_local=is_local,
                    auth=auth,
                    board=board,
                    sessions=_SESSIONS,
                    soft_closed=_SOFT_CLOSED_SESSIONS,
                    session_cls=Session,
                    ttl_sec=SESSION_TTL_SEC,
                    grace_sec=REMOTE_SESSION_IDLE_GRACE_SEC,
                    max_sessions=MAX_SESSIONS,
                    default_proto=DEFAULT_STATELESS_PROTOCOL,
                )
            if del_status != 204:
                status, hdrs, payload = _json_response(del_status, {"ok": False, "error": del_err}, extra_headers=cors)
                _send_tuple(handler, status, hdrs, payload)
                return
            _send_tuple(handler, 204, {**cors, "Content-Length": "0"}, b"")
            return
        if method in ("GET", "HEAD"):
            accept = _header(handler.headers, "Accept").lower()
            if "text/event-stream" in accept and method == "GET":
                if not settings.get("enabled", True):
                    status, hdrs, payload = _json_response(503, {"ok": False, "error": "MCP server is disabled"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                if not origin_ok:
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board, query=query, peer_ip=peer_ip)
                if auth is None:
                    status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                sid = _header(handler.headers, "Mcp-Session-Id").strip()
                sess = _get_session_with_renewal(sid, board=board, auth=auth, allow_renew=not is_local)[0] if sid else _create_session(auth, DEFAULT_STATELESS_PROTOCOL, "sse-listener", "", handler.headers, query, board=board)
                if sess is None:
                    _audit_remote_http(board, is_local, method="GET-SSE", status=404, detail="unknown sid", headers=handler.headers, peer_ip=peer_ip)
                    status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown Mcp-Session-Id"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                if sid and sess.auth_fp != auth.fingerprint:
                    _audit_remote_http(board, is_local, method="GET-SSE", status=403, detail="credential mismatch", headers=handler.headers, peer_ip=peer_ip)
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                last_eid = _header(handler.headers, "Last-Event-ID").strip()
                _audit_remote_http(board, is_local, method="GET-SSE", status=200, detail=f"stream start sid={sess.id[:8]}", headers=handler.headers, peer_ip=peer_ip)
                _stream_sse_loop(handler, sess, board, legacy_endpoint=False, last_event_id=last_eid)
                return
            status, hdrs, payload = _json_response(200, _manifest_payload(), extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return

    if route == "/_board/mcp/sse" and method == "GET":
        if not settings.get("enabled", True):
            status, hdrs, payload = _json_response(503, {"ok": False, "error": "MCP server is disabled"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        if not origin_ok:
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board, query=query, peer_ip=peer_ip)
        if auth is None:
            status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        sess = _create_session(auth, "2024-11-05", "legacy-sse", "", handler.headers, query, board=board)
        _stream_sse_loop(handler, sess, board, legacy_endpoint=True)
        return

    if route == "/_board/mcp/messages" and method == "POST":
        if not settings.get("enabled", True):
            status, hdrs, payload = _json_response(503, {"ok": False, "error": "MCP server is disabled"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        if not origin_ok:
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        auth, auth_status, auth_msg = resolve_auth(handler.headers, is_local, board, query=query, peer_ip=peer_ip)
        if auth is None:
            status, hdrs, payload = _json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        sid = (query.get("sessionId") or [""])[0].strip()
        sess = _get_session_with_renewal(sid, board=board, auth=auth, allow_renew=not is_local)[0] if sid else None
        if sess is None:
            status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown sessionId"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        if auth.fingerprint != sess.auth_fp:
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            status, hdrs, payload = _json_response(400, _rpc_error(None, -32700, "Parse error"), extra_headers=cors)
            _send_tuple(handler, status, hdrs, payload)
            return
        with _count_http_post():
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items[:MAX_BATCH_ITEMS]:
                resp, _ = _handle_rpc_item(
                    item, auth=auth, session=sess, headers=handler.headers, query=query,
                    board=board, queue_obj=queue, deploy_dispatch=deploy_dispatch,
                    protocol_hint=sess.version,
                )
                if resp is not None:
                    sess.enqueue(resp)
            _send_tuple(handler, 202, {**cors, "Content-Length": "0"}, b"")
        return

    status, hdrs, payload = _json_response(404, {"ok": False, "error": f"Unknown MCP route: {route}"}, extra_headers=cors)
    _send_tuple(handler, status, hdrs, payload)
