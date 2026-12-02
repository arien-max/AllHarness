"""Streamable HTTP, legacy HTTP+SSE, and admin transport for AllHarness MCP."""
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
from . import mcp_catalog, mcp_fs, mcp_oauth, mcp_settings, mcp_tokens, notices_store, security

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_STATELESS_PROTOCOL = "2025-03-26"
SERVER_INFO = {"name": "allharness-gateway", "title": "AllHarness Gateway", "version": "1.0.0"}
INSTRUCTIONS = (
    "AllHarness Gateway MCP. Call `gateway_overview` first. "
    "Before editing files, call `task_check` and `task_claim`; low-impact single-file edits write directly with no branch, "
    "while high-impact or overlapping edits auto-isolate into a worktree and finish via `git_commit` + `worktree_integrate(mode='auto', cleanup=True)` + `task_close`. "
    "For builds/deployments, always use `deploy_request` (never bypass audit_gate)."
)

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_BATCH_ITEMS = 50
GZIP_THRESHOLD_BYTES = 2048
MAX_SESSIONS = 2048
SESSION_TTL_SEC = 7200.0
MAX_SSE_CLIENTS = 128

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, "Session"] = {}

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
_METRICS_TOTAL = 0
_METRICS_ERRORS = 0
_METRICS_RATE_LIMITED = 0
_METRICS_BY_TOOL: dict[str, dict[str, Any]] = {}
_METRICS_BY_PROTOCOL: dict[str, int] = {}
_RECENT_CALLS: deque[dict[str, Any]] = deque(maxlen=200)


class _SlidingRateLimiter:
    """Thread-safe 60s sliding-window rate limiter with bounded key table."""

    def __init__(self, max_keys: int = 2048):
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, limit_per_min: int) -> tuple[bool, int]:
        if limit_per_min <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            if len(self._buckets) >= self._max_keys and key not in self._buckets:
                stale = [k for k, q in self._buckets.items() if not q or q[-1] < cutoff]
                for k in stale:
                    self._buckets.pop(k, None)
                if len(self._buckets) >= self._max_keys:
                    oldest_k = min(self._buckets.items(), key=lambda it: it[1][-1] if it[1] else 0.0)[0]
                    self._buckets.pop(oldest_k, None)
            q = self._buckets.get(key)
            if q is None:
                q = deque()
                self._buckets[key] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit_per_min:
                retry_after = max(1, int(60.0 - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0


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
        "Access-Control-Expose-Headers": "Mcp-Session-Id, MCP-Protocol-Version, X-Request-Id",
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
        import os
        token = (os.environ.get("FLOWOPS_EDGE_TOKEN") or "").strip()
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
    supplied_edge = _header(headers, "X-FlowOps-Edge").strip()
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
    proj_hdr = _header(headers, "X-FlowOps-Project").strip()
    proj_tok = _header(headers, "X-FlowOps-Project-Token").strip()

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

    def notify(self, method: str, params: dict[str, Any]) -> None:
        if self.session is None:
            return
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        self.session.enqueue(msg)


def _parse_toolsets(query: dict) -> tuple[set[str], bool]:
    raw_ts = (query.get("toolsets") or [""])[0] if isinstance(query, dict) else ""
    raw_ro = (query.get("readonly") or [""])[0] if isinstance(query, dict) else ""
    readonly = str(raw_ro).lower() in ("1", "true", "yes")
    val = str(raw_ts or "").strip().lower()
    if not val or val == "all":
        return set(mcp_catalog.ALL_TOOLSETS), readonly
    if val == "lite":
        return set(mcp_catalog.LITE_TOOLSETS), readonly
    if val in ("dev", "remote_dev", "remote-dev"):
        return set(mcp_catalog.DEV_TOOLSETS), readonly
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


def _sessions_file(board) -> Path | None:
    if board is None or not getattr(board, "dir", None):
        return None
    return Path(board.dir) / "mcp-sessions.json"


def _board_dir_key(board) -> str:
    if board is None or not getattr(board, "dir", None):
        return ""
    try:
        return str(Path(board.dir).resolve())
    except Exception:
        return str(board.dir)


def _save_sessions_locked(board) -> None:
    fp = _sessions_file(board)
    if fp is None:
        return
    bdir = _board_dir_key(board)
    now = time.time()
    records: dict[str, dict[str, Any]] = {}
    for sid, s in _SESSIONS.items():
        if s.closed or now - s.last_seen > SESSION_TTL_SEC:
            continue
        if s.board_dir and bdir and s.board_dir != bdir:
            continue
        records[sid] = {
            "id": s.id,
            "version": s.version,
            "client_name": s.client_name,
            "client_version": s.client_version,
            "role": s.role,
            "auth_fp": s.auth_fp,
            "agent": s.agent,
            "toolsets": sorted(s.toolsets),
            "readonly": bool(s.readonly),
            "is_local": bool(s.is_local),
            "project": s.project,
            "created": float(s.created),
            "last_seen": float(s.last_seen),
            "ready": bool(s.ready),
        }
    try:
        payload = json.dumps({"version": 1, "sessions": records}, ensure_ascii=False)
        security.write_private_text(fp, payload)
    except Exception:
        pass


def _restore_session_from_disk_locked(sid: str, board, auth: AuthContext | None, now: float) -> Session | None:
    if not sid or auth is None:
        return None
    fp = _sessions_file(board)
    if fp is None or not fp.is_file():
        return None
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return None
    records = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(records, dict):
        return None
    rec = records.get(sid)
    if not isinstance(rec, dict):
        return None
    last_seen = float(rec.get("last_seen") or 0.0)
    if now - last_seen > SESSION_TTL_SEC:
        return None
    if str(rec.get("auth_fp") or "") != auth.fingerprint:
        return None
    raw_toolsets = rec.get("toolsets")
    toolsets = {str(x) for x in raw_toolsets if str(x) in mcp_catalog.ALL_TOOLSETS} if isinstance(raw_toolsets, list) else set(mcp_catalog.ALL_TOOLSETS)
    if not toolsets:
        toolsets = set(mcp_catalog.ALL_TOOLSETS)
    sess = Session(
        id=sid,
        version=str(rec.get("version") or DEFAULT_STATELESS_PROTOCOL),
        client_name=str(rec.get("client_name") or "mcp-client"),
        client_version=str(rec.get("client_version") or ""),
        role=auth.role,
        auth_fp=auth.fingerprint,
        internal_headers=auth.internal_headers,
        agent=str(rec.get("agent") or "mcp-client"),
        toolsets=toolsets,
        readonly=bool(rec.get("readonly", False)),
        is_local=auth.is_local,
        project=auth.project or str(rec.get("project") or ""),
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        board_dir=_board_dir_key(board),
        created=float(rec.get("created") or now),
        last_seen=now,
        ready=bool(rec.get("ready", True)),
    )
    _evict_sessions_locked(now)
    _SESSIONS[sid] = sess
    return sess


def _evict_sessions_locked(now: float) -> None:
    expired = [sid for sid, s in _SESSIONS.items() if now - s.last_seen > SESSION_TTL_SEC]
    for sid in expired:
        _SESSIONS.pop(sid, None)
    while len(_SESSIONS) >= MAX_SESSIONS:
        oldest_sid = min(_SESSIONS.items(), key=lambda item: item[1].last_seen)[0]
        _SESSIONS.pop(oldest_sid, None)


def _create_session(auth: AuthContext, version: str, client_name: str, client_version: str,
                    headers, query: dict, board=None) -> Session:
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
        project=auth.project,
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        board_dir=_board_dir_key(board),
    )
    with _SESSIONS_LOCK:
        _evict_sessions_locked(now)
        _SESSIONS[sid] = sess
        _save_sessions_locked(board)
    return sess


def _get_session(sid: str, board=None, auth: AuthContext | None = None) -> Session | None:
    now = time.time()
    with _SESSIONS_LOCK:
        sess = _SESSIONS.get(sid)
        if sess is None:
            return _restore_session_from_disk_locked(sid, board, auth, now)
        if now - sess.last_seen > SESSION_TTL_SEC:
            _SESSIONS.pop(sid, None)
            _save_sessions_locked(board)
            return None
        sess.last_seen = now
        return sess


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


def _build_instructions(board: Any, project: str = "") -> str:
    try:
        active = notices_store.list_active_notices(board.storage, project=project)
        block = notices_store.format_notices_prompt(active)
        if block:
            return f"{INSTRUCTIONS}\n\n{block}"
    except Exception:
        pass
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
        if board is not None:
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
        _audit_remote_http(board, auth.is_local, method="NOTIFY", status=202, detail=method, headers=headers)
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
        _audit_remote_http(board, auth.is_local, method="RPC", status=200, detail=f"initialize proto={version} client={cname}", headers=headers)
        result = {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": True},
                "resources": {"subscribe": True, "listChanged": False},
                "prompts": {"listChanged": False},
                "logging": {},
                "completions": {},
            },
            "serverInfo": SERVER_INFO,
            "instructions": _build_instructions(board, project=auth.project),
        }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}, new_sess

    if method == "ping":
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
            toolsets=session.toolsets if session else _parse_toolsets(query)[0],
            readonly=session.readonly if session else _parse_toolsets(query)[1],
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
        project=auth.project,
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
    )

    if method == "tools/list":
        tools = _cached_tools_list(auth.role, toolsets, readonly)
        try:
            page, next_cur = mcp_catalog.paginate_items(tools, params.get("cursor"))
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc)), None
        _audit_remote_http(board, auth.is_local, method="RPC", status=200, detail=f"tools/list count={len(page)} role={auth.role}", headers=headers)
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
            return _rpc_error(req_id, -32602, f"Unknown tool: {name}"), None
        visible_names = _cached_visible_names(auth.role, toolsets, readonly)
        if name not in visible_names:
            return _rpc_error(req_id, -32602, f"Tool '{name}' is not enabled for role '{auth.role}'"), None

        err = mcp_catalog.validate_schema(arguments, tool.schema)
        if err:
            if version == "2025-11-25":
                res = mcp_catalog.format_tool_result({"ok": False, "error": err}, is_error=True, protocol_version=version)
                return {"jsonrpc": "2.0", "id": req_id, "result": res}, None
            return _rpc_error(req_id, -32602, f"Invalid tool arguments: {err}"), None

        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        prog_token = meta.get("progressToken") if isinstance(meta.get("progressToken"), (str, int)) else None
        if prog_token is not None and session is not None:
            ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 0, "total": 1})

        t0 = time.perf_counter()
        obj, is_err = mcp_catalog.execute_tool(tool, arguments, ctx)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _record_metric(name, elapsed_ms, is_err, cname)
        if prog_token is not None and session is not None:
            ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 1, "total": 1})
        if isinstance(obj, dict) and not is_err and name != "gateway_notices" and "activeNotices" not in obj:
            try:
                active = notices_store.list_active_notices(board.storage, project=ctx.project)
                if active:
                    obj = dict(obj)
                    obj["activeNotices"] = notices_store.compact_notices(active)
            except Exception:
                pass
        res = mcp_catalog.format_tool_result(obj, is_error=is_err, protocol_version=version)
        return {"jsonrpc": "2.0", "id": req_id, "result": res}, None

    if method == "resources/list":
        try:
            page, next_cur = mcp_catalog.paginate_items(mcp_catalog.list_resources(auth.role), params.get("cursor"))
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
        try:
            page, next_cur = mcp_catalog.paginate_items(mcp_catalog.list_prompts(auth.role), params.get("cursor"))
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
        raw = gzip.compress(raw, compresslevel=5)
        hdrs["Content-Encoding"] = "gzip"
        vary = hdrs.get("Vary", "")
        hdrs["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
    hdrs["Content-Length"] = str(len(raw))
    return status, hdrs, raw


def _manifest_payload() -> dict[str, Any]:
    return {
        "name": "AllHarness Gateway",
        "version": SERVER_INFO["version"],
        "protocolVersions": list(SUPPORTED_PROTOCOLS),
        "transports": {
            "streamableHttp": "/_board/mcp",
            "legacySse": "/_board/mcp/sse",
            "legacyMessages": "/_board/mcp/messages",
            "stdioProxy": "tools/agent_board/mcp_stdio_proxy.py",
        },
        "auth": {"type": "bearer"},
        "toolsets": list(mcp_catalog.ALL_TOOLSETS),
        "presets": {
            "full": list(mcp_catalog.ALL_TOOLSETS),
            "dev": list(mcp_catalog.DEV_TOOLSETS),
            "lite": list(mcp_catalog.LITE_TOOLSETS),
        },
        "capabilities": {
            "tools": {"listChanged": True},
            "resources": {"subscribe": True, "listChanged": False},
            "prompts": {"listChanged": False},
            "logging": {},
            "completions": {},
        },
        "oauthDiscovery": {
            "protectedResource": "/.well-known/oauth-protected-resource",
            "authorizationServer": "/.well-known/oauth-authorization-server",
        },
        "limits": {
            "maxBodyBytes": MAX_BODY_BYTES,
            "maxBatchItems": MAX_BATCH_ITEMS,
            "maxSessions": MAX_SESSIONS,
            "sessionTtlSec": SESSION_TTL_SEC,
            "maxSseClients": MAX_SSE_CLIENTS,
        },
    }


def _audit_remote_http(board, is_local: bool, *, method: str, status: int, detail: str = "", headers=None) -> None:
    if is_local or board is None or not getattr(board, "dir", None):
        return
    try:
        cip, corg, chost = _client_net_info(headers) if headers is not None else ("", "", "")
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
        _audit_remote_http(board, is_local, method="POST", status=503, detail="disabled", headers=headers)
        return _json_response(503, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "MCP server is disabled in gateway settings"}}, extra_headers=cors)
    if not origin_ok:
        _audit_remote_http(board, is_local, method="POST", status=403, detail=f"forbidden origin={origin or _header(headers, 'Origin')}", headers=headers)
        return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Forbidden Origin"}}, extra_headers=cors)

    if len(body) > MAX_BODY_BYTES:
        return _json_response(413, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Payload too large"}}, extra_headers=cors)

    proto_hdr = _header(headers, "MCP-Protocol-Version").strip()
    if proto_hdr and proto_hdr not in SUPPORTED_PROTOCOLS:
        _audit_remote_http(board, is_local, method="POST", status=400, detail=f"unsupported proto={proto_hdr}", headers=headers)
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
                _audit_remote_http(board, is_local, method="POST", status=429, detail="auth failure rate limit exceeded", headers=headers)
                return _json_response(429, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Too many failed authentication attempts"}}, extra_headers={**cors, "Retry-After": str(retry_after)})
        hdrs = dict(cors)
        if auth_status == 401:
            base_org = mcp_oauth.resolve_base_origin(headers, settings)
            hdrs["WWW-Authenticate"] = f'Bearer realm="AllHarness", resource_metadata="{base_org}/_board/mcp/oauth-protected-resource"'
        _audit_remote_http(board, is_local, method="POST", status=auth_status, detail=auth_msg, headers=headers)
        return _json_response(auth_status, {"jsonrpc": "2.0", "error": {"code": -32001, "message": auth_msg}}, extra_headers=hdrs)

    sid = _header(headers, "Mcp-Session-Id").strip()
    if not is_local:
        rpm_limit = int(settings.get("rateLimitRpm", 1200) or 0)
        rate_key = f"rpc:{auth.fingerprint}:{sid}" if sid else f"rpc:{auth.fingerprint}"
        allowed_rpc, retry_after = _RATE_LIMITER.allow(rate_key, rpm_limit)
        if not allowed_rpc:
            with _METRICS_LOCK:
                _METRICS_RATE_LIMITED += 1
            _audit_remote_http(board, is_local, method="POST", status=429, detail=f"rate limit exceeded fp={auth.fingerprint[:8]}", headers=headers)
            return _json_response(429, {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Rate limit exceeded"}}, extra_headers={**cors, "Retry-After": str(retry_after)})

    session: Session | None = None
    if sid:
        session = _get_session(sid, board=board, auth=auth)
        if session is None:
            _audit_remote_http(board, is_local, method="POST", status=404, detail=f"unknown sid={sid[:8]}", headers=headers)
            return _json_response(404, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Unknown or expired Mcp-Session-Id"}}, extra_headers=cors)
        if session.auth_fp != auth.fingerprint:
            _audit_remote_http(board, is_local, method="POST", status=403, detail=f"sid mismatch sid={sid[:8]}", headers=headers)
            return _json_response(403, {"jsonrpc": "2.0", "error": {"code": -32001, "message": "Session credential mismatch"}}, extra_headers=cors)

    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception:
        _audit_remote_http(
            board, is_local, method="POST", status=400,
            detail=f"parse error len={len(body)} te={_header(headers, 'Transfer-Encoding')[:24]} cl={_header(headers, 'Content-Length')[:16]}",
            headers=headers,
        )
        return _json_response(400, _rpc_error(None, -32700, "Parse error"), extra_headers=cors)

    accept_enc = _header(headers, "Accept-Encoding")
    negotiated_proto = session.version if session is not None else (proto_hdr or DEFAULT_STATELESS_PROTOCOL)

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
                negotiated_proto = new_sess.version
            if resp is not None:
                responses.append(resp)
        if not responses:
            return 202, {**cors, "MCP-Protocol-Version": negotiated_proto, "Content-Length": "0"}, b""
        extra = {**cors, "MCP-Protocol-Version": negotiated_proto}
        if created_sid:
            extra["Mcp-Session-Id"] = created_sid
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
    return _json_response(200, resp, extra_headers=extra, accept_encoding=accept_enc)


def _admin_status(headers, is_local: bool, board) -> tuple[int, dict[str, str], bytes]:
    auth = board_api.auth_context(headers, is_local, False, board=board)
    role = str((auth or {}).get("role") or "")
    if role not in ("operator", "viewer"):
        return _json_response(403, {"ok": False, "error": "需要看板 operator 或 viewer 凭证"})

    now = time.time()
    is_local_op = is_local and role == "operator"
    with _SESSIONS_LOCK:
        _evict_sessions_locked(now)
        sessions_list = []
        for s in sorted(_SESSIONS.values(), key=lambda x: x.last_seen, reverse=True):
            row: dict[str, Any] = {
                "id": s.id[:8],
                "client": s.client_name,
                "clientVersion": s.client_version,
                "version": s.version,
                "role": s.role,
                "agent": s.agent,
                "toolsets": sorted(s.toolsets),
                "readonly": s.readonly,
                "subscriptions": len(s.subscriptions),
                "clientIp": s.client_ip,
                "ready": s.ready,
                "created": time.strftime("%H:%M:%S", time.localtime(s.created)),
                "lastSeen": time.strftime("%H:%M:%S", time.localtime(s.last_seen)),
                "calls": s.calls,
            }
            if is_local_op:
                row["fullId"] = s.id
            sessions_list.append(row)

    with _METRICS_LOCK:
        by_tool = {}
        for k, v in _METRICS_BY_TOOL.items():
            calls = v["calls"]
            durs = sorted(v.get("durations") or ())
            p95 = durs[min(len(durs) - 1, int(0.95 * (len(durs) - 1)))] if durs else 0.0
            by_tool[k] = {
                "calls": calls,
                "errors": v["errors"],
                "avgMs": round(v["totalMs"] / calls, 2) if calls else 0.0,
                "p95Ms": round(p95, 2),
                "maxMs": round(v["maxMs"], 2),
            }
        with _SSE_LOCK:
            active_sse = _ACTIVE_SSE
        metrics_data = {
            "totalCalls": _METRICS_TOTAL,
            "errors": _METRICS_ERRORS,
            "rateLimited": _METRICS_RATE_LIMITED,
            "activeSse": active_sse,
            "byProtocol": dict(_METRICS_BY_PROTOCOL),
            "byTool": by_tool,
        }
        recent_list = list(_RECENT_CALLS)[:50]

    tools_meta = [
        {
            "name": t.name,
            "title": t.title,
            "toolset": t.toolset,
            "description": t.description,
            "inputSchema": t.schema,
            "readOnly": bool(t.annotations.get("readOnlyHint")),
            "destructive": bool(t.annotations.get("destructiveHint")),
            "idempotent": bool(t.annotations.get("idempotentHint")),
            "openWorld": bool(t.annotations.get("openWorldHint")),
            "roles": sorted(t.roles),
        }
        for t in mcp_catalog.TOOLS
    ]

    settings = _load_settings(board)
    payload: dict[str, Any] = {
        "ok": True,
        "role": role,
        "isLocal": is_local,
        "enabled": bool(settings.get("enabled", True)),
        "protocolVersions": list(SUPPORTED_PROTOCOLS),
        "toolsets": list(mcp_catalog.ALL_TOOLSETS),
        "endpoints": _manifest_payload()["transports"],
        "sessions": sessions_list,
        "metrics": metrics_data,
        "recent": recent_list,
        "tools": tools_meta,
        "resources": mcp_catalog.list_resources(role),
        "resourceTemplates": mcp_catalog.list_resource_templates(role),
        "prompts": mcp_catalog.list_prompts(role),
        "resourcesCount": len(mcp_catalog.RESOURCES) + len(mcp_catalog.RESOURCE_TEMPLATES),
        "promptsCount": len(mcp_catalog.PROMPTS),
        "security": {
            "remoteWriteActive": bool(settings.get("allowRemote") and settings.get("allowRemoteWrite")),
            "rateLimitRpm": int(settings.get("rateLimitRpm", 1200) or 0),
            "authFailLimitPerMin": int(settings.get("authFailLimitPerMin", 30) or 0),
            "protectedPaths": [".keys", "secrets.local.env", ".git", "frontend/dist", "backups"],
        },
    }
    if is_local and role == "operator":
        try:
            payload["tokens"] = mcp_tokens.get_store(board).list()
        except Exception:
            payload["tokens"] = []
        payload["settings"] = settings
        try:
            st = mcp_settings.get_store(board)
            proj_rows = []
            for p in mcp_fs._list_registered_projects(board):
                pol = st.project_policy(p["key"])
                proj_rows.append({
                    "key": p["key"],
                    "name": p["name"],
                    "root": p["root"],
                    "enabled": bool(pol.get("enabled", True)),
                    "writable": bool(pol.get("writable", False)),
                    "updatedAt": str(pol.get("updatedAt") or ""),
                })
            payload["projects"] = proj_rows
            payload["audit"] = st.list_audit(60)
            payload["oauth"] = mcp_oauth.get_store(board).credentials()
        except Exception:
            payload["projects"] = []
            payload["audit"] = []
            payload["oauth"] = {}
        payload["repoRoot"] = str(Path(getattr(board, "repo_root", ".")).resolve())
    return _json_response(200, payload)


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
        handler.wfile.write(b"retry: 3000\n\n")

        if last_event_id:
            for eid, msg in session.replay_after(last_event_id):
                _write_sse_message(handler, eid, msg)
        handler.wfile.flush()

        last_rev = getattr(board, "revision", 0) if board is not None else 0
        last_keepalive = time.monotonic()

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

    oauth_res = mcp_oauth.handle_route(
        method=method, route=route, query=query, headers=handler.headers,
        body=body, is_local=is_local, board=board, cors_headers=cors, peer_ip=peer_ip,
    )
    if oauth_res is not None:
        o_status, o_hdrs, o_payload = oauth_res
        _send_tuple(handler, o_status, o_hdrs, o_payload, head_only=(method == "HEAD"))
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

    if route == "/_board/mcp/admin/audit" and method in ("GET", "HEAD"):
        auth = board_api.auth_context(handler.headers, is_local, False, board=board)
        if not is_local or str((auth or {}).get("role") or "") != "operator":
            status, hdrs, payload = _json_response(403, {"ok": False, "error": "查看审计日志需要本机 operator 权限"})
            _send_tuple(handler, status, hdrs, payload, head_only=(method == "HEAD"))
            return
        rows = mcp_settings.get_store(board).list_audit(80)
        status, hdrs, payload = _json_response(200, {"ok": True, "audit": rows})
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
            elif target_id:
                matches = [sid for sid in _SESSIONS if sid == target_id or sid.startswith(target_id)]
                for sid in matches:
                    sess = _SESSIONS.pop(sid, None)
                    if sess is not None:
                        sess.closed = True
                        terminated += 1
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

    if route == "/_board/mcp":
        if method == "POST":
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
                sess = _SESSIONS.get(sid)
                if sess is None:
                    sess = _restore_session_from_disk_locked(sid, board, auth, time.time())
                if sess is None:
                    status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown Mcp-Session-Id"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                if sess.auth_fp != auth.fingerprint:
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                sess.closed = True
                _SESSIONS.pop(sid, None)
                _save_sessions_locked(board)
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
                sess = _get_session(sid, board=board, auth=auth) if sid else _create_session(auth, DEFAULT_STATELESS_PROTOCOL, "sse-listener", "", handler.headers, query, board=board)
                if sess is None:
                    _audit_remote_http(board, is_local, method="GET-SSE", status=404, detail="unknown sid", headers=handler.headers)
                    status, hdrs, payload = _json_response(404, {"ok": False, "error": "Unknown Mcp-Session-Id"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                if sid and sess.auth_fp != auth.fingerprint:
                    _audit_remote_http(board, is_local, method="GET-SSE", status=403, detail="credential mismatch", headers=handler.headers)
                    status, hdrs, payload = _json_response(403, {"ok": False, "error": "Session credential mismatch"}, extra_headers=cors)
                    _send_tuple(handler, status, hdrs, payload)
                    return
                last_eid = _header(handler.headers, "Last-Event-ID").strip()
                _audit_remote_http(board, is_local, method="GET-SSE", status=200, detail=f"stream start sid={sess.id[:8]}", headers=handler.headers)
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
        sess = _get_session(sid, board=board, auth=auth) if sid else None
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
