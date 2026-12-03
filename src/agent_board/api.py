"""任务板的 HTTP 面（由维护网关 8787 挂载在 `/_board/` 下）。

权限口径与部署队列一致：

  * `GET  /_board/api/*`  需要 direct-local operator 凭证，或 viewer 会话票据
  * `POST /_board/api/*`  需要 direct-local operator；项目协作令牌仅保留本机受限写语义
  * URL query 不参与鉴权；看板页（`/_board`）只嵌入签名且会过期的角色票据。

任务板里的东西（谁在改哪个文件、写到哪一步）属于后台协作信息，不对外网公开：
公网维护页只显示「正在更新 + 百分比」，不显示任何 agent 名与文件路径。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import context_compressor, context_index_store, evidence_ledger, execution_recovery, harness_indexer, harness_matrix, openai_api, project_access, repo_context, security, session_discovery, worktree_mgr

TOKEN = os.environ.get("ALLHARNESS_KEY") or os.environ.get("SCOPEBATON_KEY") or os.environ.get("FLOWOPS_MAINT_KEY") or ""
# Legacy bootstrap input only. Human passwords are stored as PBKDF2 hashes in
# board.db; TOKEN remains the machine/agent maintenance key and is never the
# browser unlock password.
VIEW_TOKEN = os.environ.get("ALLHARNESS_VIEW_KEY") or os.environ.get("SCOPEBATON_VIEW_KEY") or os.environ.get("FLOWOPS_BOARD_VIEW_KEY") or ""
DEFAULT_OPERATOR_PASSWORD = "abc123"
_AUTH_LOCK = threading.RLock()


def _auth_config_path(board=None) -> Path:
    if board is not None and getattr(board, "dir", None):
        return Path(board.dir) / "auth.json"
    return SECURITY_LOG.parent / "auth.json"


def _read_legacy_auth(board=None) -> dict:
    cfg_path = _auth_config_path(board)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _scrub_legacy_auth(board=None, legacy: dict | None = None) -> None:
    """Remove plaintext keys after a successful one-way database migration."""
    cfg_path = _auth_config_path(board)
    legacy = legacy if isinstance(legacy, dict) else _read_legacy_auth(board)
    if not legacy or not cfg_path.exists():
        return
    scrubbed = {
        "migratedToDatabaseAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updatedAt": str(legacy.get("updatedAt") or ""),
    }
    try:
        security.write_private_text(cfg_path, json.dumps(scrubbed, ensure_ascii=False, indent=2))
    except Exception:
        # The database record is already authoritative; a leftover legacy file is
        # operationally inert and can be cleaned up on the next successful write.
        pass


def _valid_auth_record(record: dict) -> bool:
    if not isinstance(record, dict) or not isinstance(record.get("operatorHash"), str):
        return False
    if record.get("operatorHash", "").startswith("pbkdf2-sha256$"):
        return True
    return str(record.get("source") or "").endswith("setup-pending") and record.get("operatorHash") == ""


def _ensure_auth_record(board) -> dict:
    """Return the database-backed human password record, bootstrapping it once.

    Fresh gateways start in setup-pending state: the first local browser session
    creates the operator password explicitly; there is no silent default.
    If a pre-database auth.json exists, its plaintext keys are migrated once
    into salted PBKDF2 hashes and then scrubbed, preserving existing installs
    without keeping reversible credentials on disk.
    """
    if board is None or not hasattr(board, "storage"):
        raise RuntimeError("auth database unavailable")
    record = board.storage.get_auth_record()
    if _valid_auth_record(record) and not (
        str(record.get("source") or "") == "bootstrap"
        and _password_matches(DEFAULT_OPERATOR_PASSWORD, str(record.get("operatorHash") or ""))
    ):
        return record
    _AUTH_LOCK.acquire()
    try:
        record = board.storage.get_auth_record()
        if isinstance(record, dict) and str(record.get("source") or "") == "bootstrap" and _password_matches(DEFAULT_OPERATOR_PASSWORD, str(record.get("operatorHash") or "")):
            # The historical silent abc123 bootstrap was never chosen by the user.
            # Treat it as never-set-up so the first-run password screen appears.
            migrated = dict(record)
            migrated.update({
                "operatorHash": "",
                "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "source": "setup-pending",
            })
            board.storage.save_auth_record(migrated)
            record = migrated
        if _valid_auth_record(record):
            return record
        legacy = _read_legacy_auth(board)
        legacy_operator = str(legacy.get("operatorKey") or "")
        if "viewerKey" in legacy:
            initial_viewer = str(legacy.get("viewerKey") or "")
        else:
            initial_viewer = VIEW_TOKEN
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        if legacy_operator:
            record = {
                "version": 1,
                "operatorHash": security.hash_access_password(legacy_operator),
                "viewerHash": security.hash_access_password(initial_viewer) if initial_viewer else "",
                "createdAt": now,
                "updatedAt": str(legacy.get("updatedAt") or now),
                "source": "legacy-auth-json",
            }
        else:
            # No user-chosen password exists yet. The first local browser session
            # must create one explicitly; there is no silent default password.
            record = {
                "version": 1,
                "operatorHash": "",
                "viewerHash": security.hash_access_password(initial_viewer) if initial_viewer else "",
                "createdAt": now,
                "updatedAt": now,
                "source": "setup-pending",
            }
        board.storage.save_auth_record(record)
        if legacy:
            _scrub_legacy_auth(board, legacy)
        return record
    finally:
        _AUTH_LOCK.release()


def _password_matches(password: str, encoded: str) -> bool:
    try:
        return security.verify_access_password(password, encoded)
    except Exception:
        return False


def _auth_status_snapshot(board=None) -> dict:
    record = _ensure_auth_record(board)
    operator_hash = str(record.get("operatorHash") or "")
    return {
        "ok": True,
        "operatorConfigured": bool(operator_hash),
        "viewerConfigured": bool(record.get("viewerHash")),
        "source": "database",
        "storage": "sqlite:board.db",
        "updatedAt": str(record.get("updatedAt") or ""),
        "operatorIsDefault": _password_matches(DEFAULT_OPERATOR_PASSWORD, operator_hash),
        "setupRequired": not bool(operator_hash),
    }


def _validate_access_password(value: str, label: str) -> str:
    if len(value) < 6 or len(value) > 128:
        return f"{label}长度需在 6 到 128 个字符之间"
    if security.ascii_bytes(value) is None or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return f"{label}仅支持可打印 ASCII 字符"
    return ""


def _clear_unlock_failures() -> None:
    with _UNLOCK_LOCK:
        _UNLOCK_FAILS["local"].clear()
        _UNLOCK_FAILS["remote"].clear()

CLIENT_KEYS = ("harness", "label", "model", "confidence", "instance", "evidence",
               "modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt")

SESSION_TTL_SEC = 60 * 24 * 3600
_UNLOCK_FAILS: dict[str, list[float]] = {"local": [], "remote": []}
_UNLOCK_LOCK = threading.Lock()
SECURITY_LOG = Path.cwd() / "var" / "board" / "security.log"
# Browser session tickets use a gateway-local signing secret persisted in the
# board state dir: restart does not force a new unlock, while password rotation
# still invalidates browser sessions without rotating boardq/deployq machine keys.
_SESSION_SECRET = secrets.token_urlsafe(36)
_SESSION_SECRET_PATH: Path | None = None
_SESSION_SECRET_LOCK = threading.Lock()
_SESSION_REVOCATIONS_PATH: Path | None = None
_REVOKED_SESSIONS: dict[str, int] = {}
_REVOKED_LOCK = threading.Lock()
_MAX_REVOKED_SESSIONS = 4096


def _session_state_dir(board=None) -> Path:
    if board is not None and getattr(board, "dir", None):
        return Path(board.dir)
    return SECURITY_LOG.parent


def _session_secret_file(board=None) -> Path:
    return _session_state_dir(board) / "session-secret"


def _session_revocations_file(board=None) -> Path:
    return _session_state_dir(board) / "session-revocations.json"


def _ensure_session_state(board=None) -> None:
    global _SESSION_SECRET, _SESSION_SECRET_PATH, _SESSION_REVOCATIONS_PATH
    secret_path = _session_secret_file(board)
    revocations_path = _session_revocations_file(board)
    with _SESSION_SECRET_LOCK:
        if (_SESSION_SECRET_PATH is None or board is not None) and _SESSION_SECRET_PATH != secret_path:
            token, persisted = security.load_or_create_private_token(secret_path, _SESSION_SECRET)
            _SESSION_SECRET = token
            _SESSION_SECRET_PATH = secret_path if persisted else None
    now = int(time.time())
    with _REVOKED_LOCK:
        if (_SESSION_REVOCATIONS_PATH is None or board is not None) and _SESSION_REVOCATIONS_PATH != revocations_path:
            _REVOKED_SESSIONS.clear()
            _REVOKED_SESSIONS.update(security.load_revocation_map(revocations_path, now))
            _SESSION_REVOCATIONS_PATH = revocations_path
        _prune_revoked_locked(now)


def _session_key() -> bytes | None:
    with _SESSION_SECRET_LOCK:
        return security.ascii_bytes(_SESSION_SECRET)


def _rotate_session_secret(board=None) -> None:
    global _SESSION_SECRET, _SESSION_SECRET_PATH, _SESSION_REVOCATIONS_PATH
    secret_path = _session_secret_file(board)
    revocations_path = _session_revocations_file(board)
    token = secrets.token_urlsafe(36)
    persisted = security.write_private_token(secret_path, token)
    with _SESSION_SECRET_LOCK:
        _SESSION_SECRET = token
        _SESSION_SECRET_PATH = secret_path if persisted else None
    with _REVOKED_LOCK:
        _REVOKED_SESSIONS.clear()
        _SESSION_REVOCATIONS_PATH = revocations_path
        security.write_revocation_map(revocations_path, {})


def _session_digest(ticket: str) -> str:
    raw = security.ascii_bytes(ticket)
    return hashlib.sha256(raw).hexdigest() if raw else ""


def _prune_revoked_locked(now: int) -> None:
    expired = [k for k, exp in _REVOKED_SESSIONS.items() if exp < now]
    for k in expired:
        _REVOKED_SESSIONS.pop(k, None)
    overflow = len(_REVOKED_SESSIONS) - _MAX_REVOKED_SESSIONS
    if overflow > 0:
        for k, _ in sorted(_REVOKED_SESSIONS.items(), key=lambda item: item[1])[:overflow]:
            _REVOKED_SESSIONS.pop(k, None)


def _is_session_revoked(ticket: str, now: int | None = None) -> bool:
    digest = _session_digest(ticket)
    if not digest:
        return False
    cur = int(time.time()) if now is None else now
    with _REVOKED_LOCK:
        exp = _REVOKED_SESSIONS.get(digest)
        if exp is None:
            return False
        if exp < cur:
            _REVOKED_SESSIONS.pop(digest, None)
            return False
        return True


def revoke_session(ticket: str) -> bool:
    """Revoke a valid browser session ticket server-side until its expiration."""
    text = str(ticket or "")
    if not valid_session(text):
        return False
    digest = _session_digest(text)
    if not digest:
        return False
    try:
        exp = int(text.split(".", 1)[0])
    except (TypeError, ValueError):
        return False
    now = int(time.time())
    with _REVOKED_LOCK:
        _REVOKED_SESSIONS[digest] = exp
        _prune_revoked_locked(now)
        if _SESSION_REVOCATIONS_PATH is not None:
            security.write_revocation_map(_SESSION_REVOCATIONS_PATH, _REVOKED_SESSIONS)
    return True

# 解锁页也需要图标，只公开这些固定的品牌资源。
_BRAND_DIR = Path(__file__).with_name("brand")
_BRAND_ASSETS = {
    "/_board/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/_board/allharness-logo.svg": ("allharness-logo.svg", "image/svg+xml"),
    "/_board/allharness-mark.png": ("allharness-mark.png", "image/png"),
    "/_board/agentboard-mark.png": ("allharness-mark.png", "image/png"),  # pre-release alias
}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _int_param(query: dict, key: str) -> int | None:
    raw = str((query.get(key) or [""])[0] or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _session(expires: int, role: str = "operator", nonce: str | None = None) -> str:
    key = _session_key()
    if not key or role not in ("viewer", "operator"):
        return ""
    jti = secrets.token_urlsafe(12) if nonce is None else str(nonce)
    if jti:
        payload = f"{expires}:{role}:{jti}".encode("ascii")
        sig = hmac.new(key, payload, hashlib.sha256).digest()
        return f"{expires}.{role}.{jti}.{_b64(sig)}"
    payload = f"{expires}:{role}".encode("ascii")
    sig = hmac.new(key, payload, hashlib.sha256).digest()
    return f"{expires}.{role}.{_b64(sig)}"


def valid_session(value: str):
    """无状态解锁票据：HMAC 签名 + 过期时间 + 服务端吊销表；有效时返回角色名。"""
    _ensure_session_state()
    if security.ascii_bytes(value) is None:
        return ""
    text = str(value or "")
    parts = text.split(".")
    if len(parts) == 4:
        exp_s, role, nonce, sig = parts
    elif len(parts) == 3:
        exp_s, role, sig = parts
        nonce = ""
    else:
        return ""
    try:
        exp = int(exp_s)
    except (TypeError, ValueError):
        return ""
    now = int(time.time())
    if exp < now or role not in ("viewer", "operator"):
        return ""
    signed = _session(exp, role, nonce=nonce)
    if not signed:
        return ""
    expected = signed.rsplit(".", 1)[1]
    if not security.token_equal(sig, expected):
        return ""
    if _is_session_revoked(text, now):
        return ""
    return role


def credential_kind(value: str) -> tuple[str, str]:
    """Return (kind, role): raw-operator or ticket plus viewer/operator."""
    if security.token_equal(value, TOKEN):
        return "raw", "operator"
    role = valid_session(value)
    return ("ticket", role) if role else ("", "")


def session_role(value: str) -> str:
    return credential_kind(value)[1]


def cookie_session_value(headers) -> str:
    """Extract the flowops_board_session cookie value from request headers."""
    cookie = headers.get("Cookie") or ""
    for part in cookie.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "flowops_board_session":
            return value
    return ""


def credential_from_headers(headers) -> str:
    """从自定义头或 HttpOnly cookie 取 cockpit 凭证（页面导航只能用 cookie）。"""
    supplied = headers.get("X-Maintenance-Key") or ""
    if supplied:
        return supplied
    return cookie_session_value(headers)


def _request_session_tickets(headers) -> list[str]:
    """Return unique browser session tickets in headers (never raw machine TOKEN)."""
    tickets: list[str] = []
    for candidate in (headers.get("X-Maintenance-Key") or "", cookie_session_value(headers)):
        if candidate and candidate not in tickets and credential_kind(candidate)[0] == "ticket":
            tickets.append(candidate)
    return tickets


def credential_valid(value: str) -> bool:
    return bool(credential_kind(value)[1])


def project_credential(headers, board) -> str:
    """Validate a per-project collaboration token issued during rule injection.

    These tokens let agents in external repositories use boardq without giving
    them the gateway-wide maintenance key. They are accepted only for local
    requests and are further constrained by _project_token_guard().
    """
    if board is None or not hasattr(board, "storage"):
        return ""
    project = str(headers.get("X-FlowOps-Project") or "").strip()
    token = str(headers.get("X-FlowOps-Project-Token") or "").strip()
    if not project or not token:
        return ""
    try:
        return project if board.storage.validate_project_token(project, token) else ""
    except Exception:
        return ""


def auth_context(headers, is_local: bool, need_local: bool, query=None, board=None) -> dict:
    # query is retained for API compatibility; credentials in URLs are never accepted.
    supplied = _extract_credential(headers, query)
    _kind, role = credential_kind(supplied)
    if role == "operator":
        # Operator authority is strictly direct-loopback. A remote request carrying
        # the raw key or a pre-existing operator ticket is not downgraded implicitly;
        # it simply receives no operator authority.
        if is_local:
            return {"role": "operator", "project": ""}
    elif role == "viewer" and not need_local:
        return {"role": "viewer", "project": ""}
    if is_local:
        project = project_credential(headers, board)
        if project:
            return {"role": "project", "project": project}
    return {}


_PROJECT_WRITE_ROUTES = {
    "/_board/api/hello", "/_board/api/check", "/_board/api/claim", "/_board/api/acquire",
    "/_board/api/take", "/_board/api/wait", "/_board/api/release", "/_board/api/unlock",
    "/_board/api/beat", "/_board/api/close", "/_board/api/say", "/_board/api/inbox",
    "/_board/api/mcp-errors/report",
    "/_board/api/tasks/handoff", "/_board/api/tasks/verify", "/_board/api/tasks/workflow",
    "/_board/api/executions/begin", "/_board/api/executions/commit",
    "/_board/api/kb/propose", "/_board/api/kb/feedback", "/_board/api/kb/wiki/note/status",
    "/_board/api/traces/ingest",
}
_PROJECT_ID_ROUTES = {
    "/_board/api/take", "/_board/api/wait", "/_board/api/release", "/_board/api/unlock",
    "/_board/api/beat", "/_board/api/close", "/_board/api/say",
    "/_board/api/tasks/handoff", "/_board/api/tasks/verify", "/_board/api/tasks/workflow",
    "/_board/api/executions/begin",
}

# v1 is deliberately a small, explicit stable subset. The legacy unversioned
# routes stay in place for boardq/MCP compatibility, but no other route is
# reachable under /v1 merely because it exists in the internal dispatcher.
_V1_ROUTES = {
    "/_board/api/v1/summary": (("GET", "HEAD"), "/_board/api/summary"),
    "/_board/api/v1/tasks": (("GET", "HEAD"), "/_board/api/tasks"),
    "/_board/api/v1/claim": (("POST",), "/_board/api/claim"),
    "/_board/api/v1/acquire": (("POST",), "/_board/api/acquire"),
    "/_board/api/v1/release": (("POST",), "/_board/api/release"),
    "/_board/api/v1/comment": (("POST",), "/_board/api/say"),
    "/_board/api/v1/handoff": (("POST",), "/_board/api/tasks/handoff"),
    "/_board/api/v1/verify": (("POST",), "/_board/api/tasks/verify"),
    "/_board/api/v1/verifications": (("GET", "HEAD"), "/_board/api/tasks/verifications"),
    "/_board/api/v1/evidence/verify": (("GET", "HEAD"), "/_board/api/evidence/verify"),
    "/_board/api/v1/workflow": (("GET", "HEAD", "POST"), "/_board/api/tasks/workflow"),
    "/_board/api/v1/harnesses/matrix": (("GET", "HEAD"), "/_board/api/harnesses/matrix"),
    "/_board/api/v1/recovery": (("GET", "HEAD"), "/_board/api/recovery"),
    "/_board/api/v1/executions/begin": (("POST",), "/_board/api/executions/begin"),
    "/_board/api/v1/executions/commit": (("POST",), "/_board/api/executions/commit"),
    "/_board/api/v1/projects/join": (("GET", "HEAD"), "/_board/api/projects/join"),
    "/_board/api/v1/traces": (("GET", "HEAD"), "/_board/api/traces"),
    "/_board/api/v1/traces/ingest": (("POST",), "/_board/api/traces/ingest"),
    "/_board/api/v1/context/pack": (("GET", "HEAD"), "/_board/api/context/pack"),
    "/_board/api/v1/notices": (("GET", "HEAD"), "/_board/api/notices"),
}


def _norm_project(value: str) -> str:
    import re
    text = str(value or "").strip().strip("@").strip("/")
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", text).strip("-.")[:48]


def _resolve_task_id_alias(payload: dict) -> tuple[Any, str]:
    """Resolve `id` and `taskId` aliases consistently; reject conflicting values."""
    raw_id = payload.get("id")
    raw_task_id = payload.get("taskId")
    has_id = raw_id not in (None, "")
    has_task_id = raw_task_id not in (None, "")
    if has_id and has_task_id and str(raw_id).strip() != str(raw_task_id).strip():
        return None, "参数冲突: id 与 taskId 不能指向不同任务"
    resolved = raw_id if has_id else raw_task_id
    if resolved not in (None, ""):
        payload["id"] = resolved
        payload["taskId"] = resolved
    return resolved, ""


def _project_token_guard(route: str, payload: dict, project: str, board) -> dict | None:
    if route not in _PROJECT_WRITE_ROUTES:
        return {"ok": False, "error": "项目令牌不能执行管理/共享操作", "hint": "请用网关中枢 operator 会话操作"}
    if route in ("/_board/api/check", "/_board/api/claim", "/_board/api/acquire"):
        supplied = _norm_project(str(payload.get("project") or ""))
        if supplied and supplied != project:
            return {"ok": False, "error": f"项目令牌只能操作 {project}，不能操作 {supplied}"}
        payload["project"] = project
    if route == "/_board/api/mcp-errors/report":
        supplied = _norm_project(str(payload.get("project") or ""))
        if supplied and supplied != project:
            return {"ok": False, "error": f"项目令牌只能为 {project} 上报 MCP 报错"}
        payload["project"] = project
    if route in _PROJECT_ID_ROUTES:
        tid, alias_err = _resolve_task_id_alias(payload)
        if alias_err:
            return {"ok": False, "error": alias_err}
        if tid in (None, ""):
            return {"ok": False, "error": "缺少任务 id"}
        try:
            owner_project = board.storage.task_project(tid)
        except Exception:
            return {"ok": False, "error": "任务归属查询失败，项目令牌拒绝操作"}
        if owner_project != project:
            return {"ok": False, "error": f"任务 #{tid} 不存在或不属于当前项目"}
    if route == "/_board/api/executions/commit":
        eid = str(payload.get("executionId") or "").strip()
        if not eid:
            return {"ok": False, "error": "缺少 executionId"}
        try:
            execution_recovery.ensure_schema(board.storage)
            with board.storage._db_lock:
                row = board.storage.conn.execute(
                    "SELECT task_id FROM execution_attempts WHERE execution_id = ?", (eid,)
                ).fetchone()
            if not row or board.storage.task_project(int(row["task_id"])) != project:
                return {"ok": False, "error": "执行记录不存在或不属于当前项目"}
        except Exception:
            return {"ok": False, "error": "执行归属查询失败，项目令牌拒绝操作"}
    return None


def _security(event: str, detail: str = "") -> None:
    try:
        SECURITY_LOG.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with SECURITY_LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {event} {detail[:180]}\n")
    except OSError:
        pass


def _json(status: int, obj) -> tuple[int, dict, bytes]:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8",
                    "Cache-Control": "no-store",
                    "Content-Length": str(len(body))}, body


def _client(payload) -> dict:
    client = payload.get("client")
    if not isinstance(client, dict):
        return {}
    return {k: str(client.get(k) or "")[:80] for k in CLIENT_KEYS}


def _scope(payload) -> list[str]:
    scope = payload.get("scope") or []
    if isinstance(scope, str):
        scope = [scope]
    if not isinstance(scope, list):
        return []
    return [str(s)[:400] for s in scope][:400]


def _extract_credential(headers, query=None) -> str:
    # query 参数保留在签名里只是为了兼容旧调用点；URL 永不再参与鉴权，
    # 避免钥匙进入代理日志、浏览器历史与 Referer。
    supplied = headers.get("X-Maintenance-Key") or ""
    if not supplied:
        supplied = credential_from_headers(headers)
    return supplied


def browser_ticket(headers, is_local: bool, board=None) -> tuple[str, str]:
    """Return a signed ticket/role suitable for embedding in the cockpit page.

    Raw maintenance keys are never embedded. Direct raw-key callers receive a
    freshly signed operator ticket; existing tickets are passed through only at
    the privilege level permitted for this transport.
    """
    _ensure_session_state(board)
    supplied = _extract_credential(headers)
    kind, role = credential_kind(supplied)
    if role == "operator":
        # 已签发的 operator 票据在代理/VPN 链路上照常使用：票据只能由解锁拿到，
        # 不嵌入的只是「裸维护钥匙」——远程持钥匙仍不生成会话。
        if kind == "ticket":
            return supplied, role
        if not is_local:
            return "", ""
        ticket = _session(int(time.time()) + SESSION_TTL_SEC, "operator")
        return (ticket, role) if ticket else ("", "")
    if role == "viewer":
        return supplied, role
    return "", ""


def session_cookie(ticket: str) -> str:
    return ("flowops_board_session=" + ticket +
            f"; Path=/_board; Max-Age={SESSION_TTL_SEC}; HttpOnly; SameSite=Strict")


def clear_session_cookie() -> str:
    return ("flowops_board_session=; Path=/_board; Max-Age=0; "
            "Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite=Strict")


def can_read(headers, query=None, is_local: bool = True) -> bool:
    _kind, role = credential_kind(_extract_credential(headers, query))
    return role == "viewer" or (role == "operator" and is_local)


def _authorized(headers, is_local: bool, need_local: bool, query=None) -> bool:
    supplied = _extract_credential(headers, query)
    _kind, role = credential_kind(supplied)
    if need_local:
        return is_local and role == "operator"
    return role == "viewer" or (role == "operator" and is_local)


def stream_compress(wfile, board, body: bytes) -> None:
    """Stream context compression progress and tokens over SSE."""
    try:
        payload = json.loads(body.decode("utf-8") or "{}") if body else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    backend = str(payload.get("backend") or "api").strip().lower()
    pid = str(payload.get("providerId") or "")
    provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None
    if backend == "api" and not provider:
        err = json.dumps({"ok": False, "error": "尚未配置 OpenAI 兼容压缩模型，请先添加 API 配置或改用极速压缩"}, ensure_ascii=False)
        try:
            wfile.write(f"event: error\ndata: {err}\n\n".encode("utf-8"))
            wfile.flush()
        except OSError:
            pass
        return

    lock = threading.Lock()
    cancel_event = threading.Event()

    def on_event(ev: str, data: dict) -> None:
        chunk = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with lock:
            try:
                wfile.write(chunk)
                wfile.flush()
            except OSError:
                cancel_event.set()

    context_compressor.compress_handoff_context(
        board.storage,
        provider,
        chat_id=int(payload.get("chatId") or 0),
        handoff_sources=payload.get("handoffSources") if isinstance(payload.get("handoffSources"), list) else [],
        user_intent=str(payload.get("userIntent") or ""),
        target_harness=str(payload.get("targetHarness") or ""),
        include_current_chat=payload.get("includeCurrentChat", True) is not False,
        mode=str(payload.get("mode") or "balanced"),
        backend=backend,
        raw_text_override=str(payload.get("rawText") or ""),
        on_event=on_event,
        cancel_event=cancel_event,
    )


def stream_bind_compress(wfile, board, body: bytes) -> None:
    """Stream per-card context compression & binding over SSE."""
    try:
        payload = json.loads(body.decode("utf-8") or "{}") if body else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    backend = str(payload.get("backend") or "api").strip().lower()
    pid = str(payload.get("providerId") or "")
    provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None

    lock = threading.Lock()
    cancel_event = threading.Event()

    def on_event(ev: str, data: dict) -> None:
        chunk = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with lock:
            try:
                wfile.write(chunk)
                wfile.flush()
            except OSError:
                cancel_event.set()

    context_compressor.compress_and_bind(
        board.storage,
        source_key=str(payload.get("sourceKey") or ""),
        task_id=int(payload.get("taskId") or 0),
        compress_kind=str(payload.get("compressKind") or payload.get("kind") or "handoff"),
        backend=backend,
        provider=provider,
        runner=board.runner,
        cli_harness=str(payload.get("cliHarness") or ""),
        mode=str(payload.get("mode") or "balanced"),
        user_intent=str(payload.get("userIntent") or ""),
        target_harness=str(payload.get("targetHarness") or ""),
        cwd=str(payload.get("cwd") or ""),
        on_event=on_event,
        cancel_event=cancel_event,
    )


def stream_sse(wfile, board, *, since_rev: int = 0) -> None:
    """Push revision snapshots and optional Last-Event-ID replays over SSE."""
    def _payload(rev: int, *, replay_truncated: bool = False) -> bytes:
        summary = board.summary() if board is not None else {}
        runs = board.storage.active_runs() if board is not None and hasattr(board, "storage") else []
        data = {
            "revision": rev,
            "asOf": summary.get("asOf"),
            "counts": {
                "active": summary.get("active", 0),
                "locked": summary.get("locked", 0),
                "waiting": summary.get("waiting", 0),
                "conflicts": summary.get("conflicts", 0),
                "stale": summary.get("stale", 0),
                "agents": len(summary.get("agents") or []),
            },
            "activeRuns": len(runs),
        }
        if replay_truncated:
            data["replayTruncated"] = True
        return json.dumps(data, ensure_ascii=False).encode("utf-8")

    resume_from = max(0, int(since_rev or 0))
    last_rev = getattr(board, "revision", 1) if board is not None else 1
    try:
        replay_truncated = False
        if resume_from > 0 and board is not None and hasattr(board, "storage"):
            missed, replay_truncated = execution_recovery.replay_events_since(board.storage, resume_from, limit=200)
            for ev in missed:
                ev_rev = int(ev.get("revision") or last_rev)
                ev_bytes = json.dumps(ev, ensure_ascii=False).encode("utf-8")
                wfile.write(f"id: {ev_rev}\nevent: replay\ndata: ".encode("ascii") + ev_bytes + b"\n\n")
        wfile.write(
            f"id: {last_rev}\nevent: snapshot\ndata: ".encode("ascii")
            + _payload(last_rev, replay_truncated=replay_truncated)
            + b"\n\n"
        )
        wfile.flush()
        while True:
            if board is None:
                time.sleep(5)
                wfile.write(b": keepalive\n\n")
                wfile.flush()
                continue
            new_rev = board.wait_revision(last_rev, timeout=15.0)
            if new_rev != last_rev:
                last_rev = new_rev
                wfile.write(f"id: {last_rev}\nevent: change\ndata: ".encode("ascii") + _payload(last_rev) + b"\n\n")
                wfile.flush()
            else:
                wfile.write(b": keepalive\n\n")
                wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return


def _provider_denied(auth: dict, action: str) -> tuple[int, dict, bytes]:
    """模型配置接口的 403：附带可机读原因，座舱据此提示重新解锁而不是装成「未配置」。"""
    role = str((auth or {}).get("role") or "")
    if role == "viewer":
        reason, hint = "viewer-session", "当前是只读会话：请用 operator 访问密码重新解锁"
    elif role == "project":
        reason, hint = "project-token", "项目令牌不能管理模型配置：请用中枢 operator 会话"
    elif role == "operator":
        reason, hint = "method-not-allowed", "该操作只接受 POST"
    else:
        reason, hint = "no-operator-session", "会话失效或未解锁：重新打开 /_board 解锁"
    return _json(403, {"ok": False, "error": f"{action}需要 operator 会话",
                       "localReason": reason, "hint": hint})


def dispatch(method: str, path: str, headers, body: bytes, is_local: bool, board):
    """返回 (status, headers, body)。board 为 None 表示任务板没加载起来。"""
    if board is None:
        return _json(503, {"ok": False,
                           "error": "任务板未启动（网关启动日志里搜 agent_board）"})
    _ensure_session_state(board)
    parts = urlsplit(path)
    route = parts.path.rstrip("/")
    query = parse_qs(parts.query)
    method = method.upper()

    if method in ("GET", "HEAD") and route in _BRAND_ASSETS:
        filename, content_type = _BRAND_ASSETS[route]
        try:
            asset = (_BRAND_DIR / filename).read_bytes()
        except OSError:
            return _json(404, {"ok": False, "error": "unknown board asset"})
        return 200, {
            "Content-Type": content_type,
            "Content-Length": str(len(asset)),
            "Cache-Control": "public, max-age=3600",
        }, asset

    if not route.startswith("/_board/api"):
        return _json(404, {"ok": False, "error": "unknown board endpoint"})

    is_v1 = route.startswith("/_board/api/v1")
    if is_v1:
        spec = _V1_ROUTES.get(route)
        if spec is None:
            return _json(404, {"ok": False, "error": "unknown board v1 endpoint"})
        allowed, legacy_route = spec
        if method not in allowed:
            status, hdrs, data = _json(405, {"ok": False, "error": "method not allowed"})
            hdrs["Allow"] = ", ".join(allowed)
            return status, hdrs, data
        route = legacy_route

    if route == "/_board/api/unlock" and method == "POST":
        now = time.time()
        bucket = "local" if is_local else "remote"
        try:
            auth_record = _ensure_auth_record(board)
        except Exception:
            _security("unlock.auth_store_unavailable", bucket)
            return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})
        viewer_hash = str(auth_record.get("viewerHash") or "")
        operator_hash = str(auth_record.get("operatorHash") or "")
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            payload = {}
        password = str(payload.get("password") or "") if isinstance(payload, dict) else ""
        with _UNLOCK_LOCK:
            fails = _UNLOCK_FAILS[bucket]
            fails[:] = [t for t in fails if now - t < 300]
            if len(fails) >= 6:
                _security("unlock.throttled", bucket)
                return _json(429, {"ok": False, "error": "失败次数过多，请 5 分钟后再试"})
        operator_ok = bool(operator_hash) and _password_matches(password, operator_hash)
        if not is_local and not viewer_hash and not operator_ok:
            # 远程入口默认仍只放只读会话；operator 密码是唯一例外（属主凭据）。
            with _UNLOCK_LOCK:
                _UNLOCK_FAILS[bucket].append(now)
            _security("unlock.remote_unconfigured")
            return _json(403, {"ok": False, "error": "远程只读访问未配置"})
        role = ""
        if operator_ok:
            # operator 密码本身即属主凭据：VPN/系统代理把本机请求标成「远程」时
            # 不再降级成 viewer，否则开了代理的用户连 operator 会话都拿不到。
            role = "operator"
        elif viewer_hash and _password_matches(password, viewer_hash):
            role = "viewer"
        if not role:
            with _UNLOCK_LOCK:
                _UNLOCK_FAILS[bucket].append(now)
            _security("unlock.failed", bucket)
            return _json(403, {"ok": False, "error": "访问密码不正确"})
        exp = int(now) + SESSION_TTL_SEC
        ticket = _session(exp, role)
        if not ticket:
            _security("unlock.signing_unavailable", role)
            return _json(503, {"ok": False, "error": "会话签名密钥未配置或不可用"})
        _security("unlock.success", role if is_local else (role + ".remote"))
        status, hdrs, data = _json(200, {"ok": True, "session": ticket, "expiresAt": exp, "role": role})
        hdrs["Set-Cookie"] = session_cookie(ticket)
        return status, hdrs, data

    if route == "/_board/api/logout" and method == "POST":
        auth = auth_context(headers, is_local, False, query, board=board)
        if not auth or auth.get("role") not in ("operator", "viewer"):
            return _json(403, {"ok": False, "error": "未登录或会话无效"})
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            payload = {}
        revoke_all = bool(payload.get("all"))
        if revoke_all and (not is_local or auth.get("role") != "operator"):
            return _json(403, {"ok": False, "error": "注销全部会话需要本机 operator 权限"})
        tickets = _request_session_tickets(headers)
        if revoke_all:
            _rotate_session_secret(board)
            revoked = len(tickets)
        else:
            revoked = sum(1 for t in tickets if revoke_session(t))
        _security("auth.logout_all" if revoke_all else "auth.logout", str(auth.get("role") or ""))
        status, hdrs, data = _json(200, {"ok": True, "revoked": revoked, "allSessions": revoke_all})
        hdrs["Set-Cookie"] = clear_session_cookie()
        hdrs["Pragma"] = "no-cache"
        return status, hdrs, data

    need_local = method not in ("GET", "HEAD")
    auth = auth_context(headers, is_local, need_local, query, board=board)
    if not auth and route.startswith("/_board/api/openai-providers"):
        # 模型配置按「会话票据角色」放行，不再硬性要求本机直连：
        # 开系统代理/VPN 时本机请求会带转发头被当成远程，但票据本身仍是凭据。
        # 只放已签发的浏览器票据（kind=="ticket"）；裸维护钥匙远程依旧无效。
        # 读接口 viewer+ 可看，写接口在路由内仍要求 operator 票据。
        _kind, cred_role = credential_kind(_extract_credential(headers, query))
        if _kind == "ticket" and cred_role in ("viewer", "operator"):
            auth = {"role": cred_role, "project": ""}
    if not auth and route not in ("/_board/api/auth/setup-status", "/_board/api/auth/setup"):
        return _json(403, {"ok": False,
                           "error": "需要 X-Maintenance-Key（且只能本机调用）或有效项目令牌",
                           "hint": "正常用法是 python tools/boardq.py <cmd>："
                                   "它自动带 key/项目令牌并从本机调用。"})

    if auth.get("role") == "project" and method in ("GET", "HEAD") and not project_access.read_allowed(route):
        _security("project.read_denied", f"{auth.get('project')} {route}")
        return _json(403, {"ok": False,
                           "error": "项目令牌无权读取该全局/运维接口",
                           "hint": "项目令牌只开放 boardq/MCP 协作所需的最小读接口"})

    if route == "/_board/api/collaboration" or route.startswith("/_board/api/collaboration/"):
        from .collaboration_api import dispatch as collaboration_dispatch
        return collaboration_dispatch(method, route, query, body, auth, is_local, board)

    if route == "/_board/api/kb" or route.startswith("/_board/api/kb/"):
        from .kb_api import dispatch as kb_dispatch
        return kb_dispatch(method, route, query, body, auth, is_local, board)

    if route == "/_board/api/traces" or route.startswith("/_board/api/traces/"):
        from .trace_api import dispatch as trace_dispatch
        return trace_dispatch(method, route, query, headers, body, auth, is_local, board)

    if route == "/_board/api/notices" or route.startswith("/_board/api/notices/"):
        from .notices_api import dispatch as notices_dispatch
        return notices_dispatch(method, route, query, body, auth, is_local, board)

    if route == "/_board/api/session":
        role = auth.get("role") if auth.get("role") in ("viewer", "operator") else ""
        try:
            auth_record = _ensure_auth_record(board)
            viewer_configured = bool(auth_record.get("viewerHash"))
        except Exception:
            viewer_configured = False
        return _json(200, {"ok": True, "role": role, "canWrite": role == "operator",
                           "canRead": role in ("viewer", "operator"),
                           "viewerConfigured": viewer_configured})

    if route == "/_board/api/summary":
        if is_v1 and auth.get("role") == "project":
            return _json(403, {"ok": False, "error": "项目令牌不能读取全局 summary"})
        return _json(200, board.summary())

    if route == "/_board/api/brief":
        # 轻量视图：1–2KB，给「盯进度 / 网关慢 / 超时回落」用
        project = str(auth.get("project") or "") if auth.get("role") == "project" else ""
        return _json(200, board.brief(project=project))

    if route == "/_board/api/board":
        project = str(auth.get("project") or "") if auth.get("role") == "project" else ""
        return _json(200, board.board(project=project))

    if route == "/_board/api/cockpit":
        since_raw = query.get("since_rev", [""])[0]
        try:
            since_rev = int(since_raw) if since_raw else 0
        except (TypeError, ValueError):
            since_rev = 0
        if since_rev > 0 and since_rev == getattr(board, "revision", 0):
            return _json(200, {
                "ok": True,
                "unchanged": True,
                "revision": board.revision,
                "asOf": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
        return _json(200, board.cockpit())

    if route == "/_board/api/tasks":
        def _qint(name: str, default: int) -> int:
            try:
                return int(query.get(name, [default])[0])
            except (TypeError, ValueError):
                return default
        inc = str(query.get("includeClosed", ["1"])[0]).lower() not in ("0", "false", "no")
        project_filter = query.get("project", [""])[0]
        project_role = auth.get("role") == "project"
        if project_role:
            project_filter = str(auth.get("project") or "")
        result = board.query_tasks(
            status=query.get("status", [""])[0],
            project=project_filter,
            harness=query.get("harness", [""])[0],
            client=query.get("client", [""])[0],
            mode=query.get("mode", [""])[0],
            q=query.get("q", [""])[0],
            sort=query.get("sort", ["updated_desc"])[0],
            page=_qint("page", 1),
            page_size=_qint("pageSize", 20),
            include_closed=inc,
        )
        if project_role:
            result = dict(result)
            result.pop("facets", None)
            result.pop("counts", None)
        return _json(200, result)

    if route == "/_board/api/harnesses":
        force = str(query.get("probe", ["0"])[0]).lower() in ("1", "true")
        data = dict(board.list_harnesses(force_probe=force))
        enriched = []
        for item in data.get("items") or []:
            row = dict(item)
            row["supportMatrix"] = harness_matrix.entry_for(
                str(row.get("id") or ""),
                label=str(row.get("label") or ""),
                kind=str(row.get("kind") or ""),
                resolved_path=str(row.get("resolvedPath") or ""),
                available=bool(row.get("available")),
                probe_version=False,
                acp_registry=row.get("acpRegistry") or None,
            )
            enriched.append(row)
        data["items"] = enriched
        return _json(200, data)

    if route == "/_board/api/harnesses/matrix":
        probe_v = str(query.get("probeVersions", ["0"])[0]).lower() in ("1", "true")
        if auth.get("role") == "project":
            probe_v = False
        items = (board.list_harnesses(force_probe=False) or {}).get("items") or []
        data = harness_matrix.build_capability_matrix(items, probe_versions=probe_v)
        if auth.get("role") == "project":
            data = project_access.minimized_harness_matrix(data)
        return _json(200, data)

    if route == "/_board/api/recovery":
        from .store import pid_alive
        rep = execution_recovery.build_recovery_report(board.storage, pid_alive)
        if auth.get("role") == "project":
            proj = str(auth.get("project") or "")
            allowed_cache: dict[int, bool] = {}

            def _owns_task(tid_val) -> bool:
                if tid_val in (None, ""):
                    return False
                tid_int = int(tid_val)
                if tid_int not in allowed_cache:
                    try:
                        allowed_cache[tid_int] = board.storage.task_project(tid_int) == proj
                    except Exception:
                        allowed_cache[tid_int] = False
                return allowed_cache[tid_int]

            rep["stillRunning"] = [x for x in rep.get("stillRunning") or [] if _owns_task(x.get("taskId"))]
            rep["resumable"] = [x for x in rep.get("resumable") or [] if _owns_task(x.get("taskId"))]
            rep["needsRequeue"] = [x for x in rep.get("needsRequeue") or [] if _owns_task(x.get("taskId"))]
            rep["attempts"] = [x for x in rep.get("attempts") or [] if _owns_task(x.get("taskId"))]
            rep["counts"] = {
                "stillRunning": len(rep["stillRunning"]),
                "resumable": len(rep["resumable"]),
                "needsRequeue": len(rep["needsRequeue"]),
                "attempts": len(rep["attempts"]),
            }
        return _json(200, rep)

    if route == "/_board/api/tasks/verifications" and method in ("GET", "HEAD"):
        tid = _int_param(query, "taskId") or _int_param(query, "id")
        if not tid:
            return _json(400, {"ok": False, "error": "缺少 taskId"})
        if auth.get("role") == "project" and board.storage.task_project(tid) != str(auth.get("project") or ""):
            return _json(403, {"ok": False, "error": "项目令牌无权查看其它项目任务验证记录"})
        items = evidence_ledger.list_verifications(board.storage, tid)
        summary_v = evidence_ledger.verification_summary(board.storage, tid)
        return _json(200, {"ok": True, "taskId": tid, "summary": summary_v, "items": items})

    if route == "/_board/api/evidence/verify" and method in ("GET", "HEAD"):
        tid_raw = str(query.get("taskId", [""])[0] or "").strip()
        tid = int(tid_raw) if tid_raw.isdigit() else None
        if auth.get("role") == "project":
            if tid is None:
                return _json(403, {"ok": False, "error": "项目令牌只能校验本项目单个任务的证据链"})
            if board.storage.task_project(tid) != str(auth.get("project") or ""):
                return _json(403, {"ok": False, "error": "项目令牌无权查看其它项目证据链"})
        return _json(200, {"ok": True, "chain": evidence_ledger.verify_chain(board.storage, tid)})

    if route == "/_board/api/tasks/workflow" and method in ("GET", "HEAD"):
        tid = _int_param(query, "taskId") or _int_param(query, "id")
        if not tid:
            return _json(400, {"ok": False, "error": "缺少 taskId"})
        if auth.get("role") == "project" and board.storage.task_project(tid) != str(auth.get("project") or ""):
            return _json(403, {"ok": False, "error": "项目令牌无权查看其它项目工作流"})
        return _json(200, {"ok": True, "workflow": evidence_ledger.get_workflow(board.storage, tid)})

    if route == "/_board/api/projects/join" and method in ("GET", "HEAD"):
        proj = str(auth.get("project") or query.get("project", [""])[0] or getattr(board, "default_project", "default"))
        ctx = board.shared_context(project=proj, harness=query.get("harness", [""])[0])
        if auth.get("role") == "project":
            ctx = project_access.minimized_shared_context(ctx, proj)
        tasks_page = board.query_tasks(project=proj, include_closed=False, page=1, page_size=20)
        return _json(200, {
            "ok": True,
            "project": proj,
            "activeTasks": tasks_page.get("items") or [],
            "sharedContext": ctx,
        })

    if route == "/_board/api/worktrees":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看 Worktree 列表需要本机 operator 权限"})
        return _json(200, {"ok": True, "items": board.runner.discover_worktrees()})

    if route == "/_board/api/worktrees/diff":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看 Worktree Diff 需要本机 operator 权限"})
        wt_path = str(query.get("path", [""])[0] or "").strip()
        tid_raw = str(query.get("taskId", [""])[0] or "").strip()
        if not wt_path and tid_raw.isdigit():
            t_db, _, _ = board.storage.get_task_full(int(tid_raw))
            wt_path = str((t_db or {}).get("worktree") or "").strip()
        if not wt_path:
            return _json(400, {"ok": False, "error": "缺少 worktree path 或未绑定 worktree 的 taskId"})
        base_ref = str(query.get("baseRef", [""])[0] or "").strip()
        res = worktree_mgr.diff_worktree(board.repo_root, wt_path, base_ref=base_ref)
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/runs":
        def _rint(name: str, default: int) -> int:
            try:
                return int(query.get(name, [default])[0])
            except (TypeError, ValueError):
                return default
        return _json(200, board.query_runs(
            task_id=query.get("taskId", [""])[0] or None,
            harness=query.get("harness", [""])[0],
            status=query.get("status", [""])[0],
            project=query.get("project", query.get("projectKey", [""]))[0],
            page=_int_param(query, "page") or 1,
            page_size=_int_param(query, "pageSize") or 20,
        ))

    if route == "/_board/api/runs/log":
        rid = query.get("id", [""])[0]
        try:
            offset = int(query.get("offset", ["0"])[0] or 0)
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(query.get("limit", ["32768"])[0] or 32768)
        except (TypeError, ValueError):
            limit = 32768
        res = board.read_run_log(rid, offset=offset, limit=limit)
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/runs/detail":
        rid = query.get("id", [""])[0]
        res = board.run_detail(rid)
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/events/recent":
        try:
            lim = int(query.get("limit", ["50"])[0] or 50)
        except (TypeError, ValueError):
            lim = 50
        return _json(200, board.recent_events(limit=lim))

    if route == "/_board/api/events/query":
        return _json(200, board.query_events(
            event_type=query.get("eventType", [""])[0],
            task_id=query.get("taskId", [""])[0],
            actor=query.get("actor", [""])[0],
            q=query.get("q", [""])[0],
            project=query.get("project", query.get("projectKey", [""]))[0],
            page=_int_param(query, "page") or 1,
            page_size=_int_param(query, "pageSize") or 20,
        ))

    if route == "/_board/api/storage/stats":
        return _json(200, board.storage_stats())

    if route == "/_board/api/locks":
        project = str(auth.get("project") or "") if auth.get("role") == "project" else ""
        data = board.locks(project=project)
        if project:
            # pid/host 是 operator 排障信息；项目协作只需要锁归属与等待关系。
            data = dict(data)
            data["locks"] = [{k: v for k, v in row.items() if k not in ("pid", "host")}
                             for row in data.get("locks") or []]
        return _json(200, data)

    if route == "/_board/api/metrics":
        return _json(200, board.metrics())

    if route == "/_board/api/task":
        tid = query.get("id", [""])[0]
        if auth.get("role") == "project" and not project_access.project_task_owned(board, tid, str(auth.get("project") or "")):
            _security("project.cross_project_read", f"{auth.get('project')} task {tid}")
            return _json(403, {"ok": False, "error": "项目令牌无权查看其它项目任务"})
        res = board.task_detail(tid)
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/chat/list":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看 CLI 聊天需要 operator 权限"})
        tid_raw = query.get("taskId", [""])[0]
        tid_val = int(tid_raw) if tid_raw.isdigit() else None
        inc = str(query.get("includeClosed", ["0"])[0]).lower() in ("1", "true", "yes")
        try:
            lim = int(query.get("limit", ["60"])[0] or 60)
        except (TypeError, ValueError):
            lim = 60
        return _json(200, board.list_acp_chats(
            task_id=tid_val,
            harness=query.get("harness", [""])[0],
            include_closed=inc,
            limit=lim,
            offset=_int_param(query, "offset") or 0,
            q=query.get("q", [""])[0],
            client=query.get("client", [""])[0],
            project_key=query.get("project", query.get("projectKey", [""]))[0],
        ))

    if route == "/_board/api/chat/diff":
        if auth.get("role") != "operator" or not is_local:
            return _json(403, {"ok": False, "error": "查看工作区 Diff 需要本机 operator 权限"})
        res = board.acp_chat_diff(query.get("id", [""])[0] or query.get("chatId", [""])[0])
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/chat/detail":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看 CLI 聊天需要 operator 权限"})
        res = board.get_acp_chat(query.get("id", [""])[0] or query.get("chatId", [""])[0])
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/chat/file":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "读取对话附件需要 operator 权限"})
        item = board.chat.read_attachment(query.get("id", [""])[0])
        if not item:
            return _json(404, {"ok": False, "error": "附件不存在"})
        mime, data = item
        return 200, {
            "Content-Type": mime,
            "Content-Length": str(len(data)),
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        }, data

    if route == "/_board/api/chat/sources":
        if auth.get("role") != "operator" or not is_local:
            return _json(403, {"ok": False, "error": "查看本机客户端会话池需要本机 operator 权限"})
        proj_only = str(query.get("projectOnly", ["0"])[0]).lower() in ("1", "true", "yes")
        force = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true", "yes")
        task_id = str(query.get("taskId", [""])[0])
        if task_id and (not task_id.isascii() or not task_id.isdecimal() or len(task_id) > 18):
            return _json(400, {"ok": False, "error": "无效的任务 ID"})
        try:
            lim = int(query.get("limit", ["60"])[0] or 60)
        except (TypeError, ValueError):
            lim = 60
        return _json(200, board.chat.list_handoff_sources(
            harness=query.get("harness", [""])[0],
            client=query.get("client", [""])[0],
            task_id=int(task_id) if task_id else None,
            match_only=query.get("matchOnly", ["0"])[0].lower() in ("1", "true", "yes"),
            project_only=proj_only,
            project=query.get("project", query.get("projectKey", [""]))[0],
            q=query.get("q", [""])[0],
            limit=lim,
            offset=_int_param(query, "offset") or 0,
            force_refresh=force,
        ))

    if route == "/_board/api/chat/source-detail":
        if auth.get("role") != "operator" or not is_local:
            return _json(403, {"ok": False, "error": "查看会话上下文需要本机 operator 权限"})
        try:
            lim = int(query.get("limit", ["250"])[0] or 250)
        except (TypeError, ValueError):
            lim = 250
        res = board.chat.get_handoff_source_detail(
            source_key=query.get("sourceKey", [""])[0],
            source_type=query.get("sourceType", [""])[0],
            source_id=query.get("sourceId", [""])[0],
            limit=lim,
        )
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/projects":
        p_page = _int_param(query, "page")
        p_size = _int_param(query, "pageSize") or 20
        return _json(200, board.list_projects(
            page=p_page,
            page_size=p_size,
            q=query.get("q", [""])[0],
            status=query.get("status", [""])[0],
        ))

    if route == "/_board/api/skills/local":
        force = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true", "yes")
        shared_raw = str(query.get("shared", [""])[0]).lower()
        shared = True if shared_raw in ("1", "true", "yes") else (False if shared_raw in ("0", "false", "no") else None)
        s_page = _int_param(query, "page")
        s_size = _int_param(query, "pageSize") or 60
        return _json(200, board.scan_local_skills(
            force=force,
            page=s_page,
            page_size=s_size,
            q=query.get("q", [""])[0],
            harness=query.get("harness", [""])[0],
            origin=query.get("origin", [""])[0],
            project_key=query.get("project", query.get("projectKey", [""]))[0],
            root_path=query.get("root", query.get("rootPath", [""]))[0],
            shared=shared,
        ))

    if route == "/_board/api/skills/detail":
        sid = str(query.get("id", [""])[0] or "").strip()
        if not sid:
            return _json(400, {"ok": False, "error": "缺少 skill id"})
        res = board.get_skill_detail(sid)
        if not res.get("ok"):
            return _json(404, res)
        sk = res.get("skill") or {}
        if not sk.get("shared") and (not is_local or auth.get("role") != "operator"):
            return _json(403, {"ok": False, "error": "未共享 skill 的原文仅允许本机 operator 查看"})
        return _json(200, res)

    if route == "/_board/api/fs/browse":
        if auth.get("role") != "operator" or not is_local:
            return _json(403, {"ok": False, "error": "本机目录选择器仅允许本机 operator 使用"})
        try:
            limit = int(query.get("limit", ["220"])[0] or 220)
        except (TypeError, ValueError):
            limit = 220
        return _json(200, board.browse_directories(
            query.get("path", [""])[0],
            limit=limit,
            mode=query.get("mode", ["project"])[0],
        ))

    if route == "/_board/api/mcp-errors":
        shared_raw = str(query.get("shared", [""])[0]).lower()
        shared = True if shared_raw in ("1", "true", "yes") else (False if shared_raw in ("0", "false", "no") else None)
        project_key = query.get("project", query.get("projectKey", [""]))[0]
        if auth.get("role") == "project" and shared is not True:
            # 未显式共享的 MCP 报错属于项目内部材料；跨项目复用只能走 shared=true。
            project_key = str(auth.get("project") or "")
        m_page = _int_param(query, "page")
        m_size = _int_param(query, "pageSize") or 30
        return _json(200, board.list_mcp_errors(
            shared=shared,
            harness=query.get("harness", [""])[0],
            project_key=project_key,
            q=query.get("q", [""])[0],
            page=m_page,
            page_size=m_size,
        ))

    if route == "/_board/api/shared/context":
        project = query.get("project", [""])[0]
        if auth.get("role") == "project":
            project = str(auth.get("project") or "")
        ctx = board.shared_context(project=project, harness=query.get("harness", [""])[0])
        if auth.get("role") == "project":
            ctx = project_access.minimized_shared_context(ctx, project)
        return _json(200, ctx)

    if route == "/_board/api/context/index":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看全机 Harness 索引需要本机 operator 权限"})
        refresh = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true")
        repo_root = getattr(board, "repo_root", None) or getattr(getattr(board, "runner", None), "repo_root", "")
        report = harness_indexer.build_index_report(board.storage, repo_root, force_refresh=refresh)
        try:
            stats = context_index_store.discovered_stats(board.storage)
            report["scanRoots"] = context_index_store.list_scan_roots(board.storage)
            report["persistentIndex"] = {
                "engine": "sqlite-wal",
                "totalSessions": int(stats.get("total") or 0),
                "queryPath": "discovered_sessions updated_ts/harness indexes + mtime-size file scan cache",
            }
            by_h = stats.get("byHarness") or {}
            report["totalSessions"] = max(int(report.get("totalSessions") or 0), int(stats.get("total") or 0))
            for client in report.get("clients") or []:
                st = by_h.get(str(client.get("id") or "")) or {}
                if int(st.get("count") or 0) > int(client.get("indexedCount") or 0):
                    client["indexedCount"] = int(st.get("count") or 0)
                    client["withMessagesCount"] = int(st.get("withMessages") or 0)
        except Exception:
            report.setdefault("scanRoots", [])
        return _json(200, report)

    if route == "/_board/api/context/full":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "读取全量上下文需要本机 operator 权限"})
        skey = str(query.get("sourceKey", [""])[0] or "").strip()
        if not skey:
            return _json(400, {"ok": False, "error": "缺少 sourceKey"})
        full_flag = str(query.get("full", ["1"])[0]).lower() not in ("0", "false")
        res = harness_indexer.read_full_context(board.storage, skey, full=full_flag)
        return _json(200 if res.get("ok") else 404, res)

    if route == "/_board/api/context/pack":
        st, res = repo_context.handle_context_pack_request(board, auth, query)
        return _json(st, res)

    if route == "/_board/api/auth/setup-status":
        if method not in ("GET", "HEAD"):
            status, hdrs, data = _json(405, {"ok": False, "error": "method not allowed"})
            hdrs["Allow"] = "GET, HEAD"
            return status, hdrs, data
        if not is_local:
            return _json(403, {"ok": False, "error": "首次密码设置仅限本机"})
        try:
            record = _ensure_auth_record(board)
        except Exception:
            return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})
        return _json(200, {"ok": True, "setupRequired": not bool(record.get("operatorHash"))})

    if route == "/_board/api/auth/status":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "查看鉴权状态需要本机 operator 权限"})
        try:
            return _json(200, _auth_status_snapshot(board))
        except Exception:
            return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})

    if route == "/_board/api/openai-providers":
        # 读列表放给任何已登录会话（响应只有掩码后的 Key，不含明文）。
        # 必须留在下方 POST-only 闸门之前：否则 GET 会先被 405 截住；
        # 同时在这里显式拒绝 POST，避免误落到后面的写接口区。
        if method not in ("GET", "HEAD"):
            status, hdrs, data = _json(405, {"ok": False, "error": "method not allowed"})
            hdrs["Allow"] = "GET, HEAD"
            return status, hdrs, data
        if auth.get("role") not in ("viewer", "operator"):
            return _provider_denied(auth, "查看模型 API 配置")
        return _json(200, {"ok": True, "items": board.runner.openai_store.list_providers()})

    if method != "POST":
        return _json(405, {"ok": False, "error": "method not allowed"})

    try:
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError
    except Exception:
        return _json(400, {"ok": False, "error": "请求体必须是 JSON 对象"})

    _, alias_err = _resolve_task_id_alias(payload)
    if alias_err:
        return _json(400, {"ok": False, "error": alias_err})

    if auth.get("role") == "project":
        denied = _project_token_guard(route, payload, str(auth.get("project") or ""), board)
        if denied:
            return _json(403, denied)

    if route == "/_board/api/hello":
        return _json(200, board.hello(agent=str(payload.get("agent") or ""),
                                      harness=str(payload.get("harness") or ""),
                                      client=_client(payload)))

    if route == "/_board/api/rename":
        return _json(200, board.rename(str(payload.get("from") or payload.get("agent") or ""),
                                       str(payload.get("to") or payload.get("name") or "")))

    if route == "/_board/api/context/scan-root":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "管理上下文扫描目录需要本机 operator 权限"})
        action = str(payload.get("action") or "add").strip().lower()
        repo_root = getattr(board, "repo_root", None) or getattr(getattr(board, "runner", None), "repo_root", "")
        if action in ("remove", "delete"):
            removed = context_index_store.delete_scan_root(board.storage, str(payload.get("id") or payload.get("rootPath") or ""))
            if not removed:
                return _json(404, {"ok": False, "error": "扫描目录不存在"})
            deleted = context_index_store.delete_discovered_by_scan_root(board.storage, str(removed.get("id") or ""))
            session_discovery.invalidate_sources_cache(board.storage, str(repo_root or ""))
            return _json(200, {"ok": True, "removed": removed, "deletedIndexRows": deleted,
                               "scanRoots": context_index_store.list_scan_roots(board.storage)})
        if action not in ("add", "upsert"):
            return _json(400, {"ok": False, "error": "action 必须是 add 或 remove"})
        path, error = context_index_store.validate_scan_root_path(str(payload.get("rootPath") or payload.get("path") or ""), repo_root)
        if error or path is None:
            return _json(400, {"ok": False, "error": error or "扫描目录无效"})
        harness = str(payload.get("harness") or "auto").strip().lower() or "auto"
        if harness not in ("auto", "codex", "claude", "claude-code", "antigravity", "agy", "custom", "generic", "jsonl"):
            return _json(400, {"ok": False, "error": "harness 仅支持 auto/codex/claude/antigravity/agy/custom"})
        row = context_index_store.upsert_scan_root(
            board.storage, path, harness=harness, label=str(payload.get("label") or "")[:120],
            created_by=str(payload.get("actor") or ""),
        )
        scan = session_discovery.scan_custom_root_now(board.storage, row, repo_root=str(repo_root or ""))
        return _json(200, {"ok": True, "root": row, "scan": scan,
                           "scanCount": int(scan.get("count") or 0), "scanError": str(scan.get("error") or ""),
                           "scanRoots": context_index_store.list_scan_roots(board.storage),
                           "message": "扫描目录已登记并即时写入索引"})

    if route == "/_board/api/check":
        intent = str(payload.get("intent") or "edit")
        exclude = payload.get("exclude")
        try:
            exclude = int(exclude) if exclude not in (None, "") else None
        except (TypeError, ValueError):
            exclude = None
        return _json(200, board.check(agent=str(payload.get("agent") or ""),
                                      scope=_scope(payload), intent=intent,
                                      with_dirty=bool(payload.get("withDirty")),
                                      exclude=exclude,
                                      project=str(payload.get("project") or "")))

    if route == "/_board/api/claim":
        result = board.claim(
            agent=str(payload.get("agent") or ""),
            title=str(payload.get("title") or ""),
            scope=_scope(payload),
            intent=str(payload.get("intent") or "edit"),
            kind=str(payload.get("kind") or "dev"),
            ttl_min=payload.get("ttlMin"),
            lane=str(payload.get("lane") or ""),
            worktree=str(payload.get("worktree") or ""),
            note=str(payload.get("note") or ""),
            acceptance=payload.get("acceptance") or [],
            parent=payload.get("parent"),
            force=bool(payload.get("force")),
            client=_client(payload),
            priority=payload.get("priority"),
            pid=payload.get("pid"),
            host=str(payload.get("host") or ""),
            wait=bool(payload.get("wait")),
            project=str(payload.get("project") or ""),
        )
        status = 200 if result.get("ok") else (409 if result.get("decision") in
                                               ("blocked", "locked") else 400)
        return _json(status, result)

    if route == "/_board/api/acquire":
        # 独占锁：要么拿到、要么排队，绝不半占（半占是死锁的经典来源）
        result = board.acquire(
            agent=str(payload.get("agent") or ""),
            title=str(payload.get("title") or ""),
            scope=_scope(payload),
            priority=payload.get("priority"),
            ttl_min=payload.get("ttlMin"),
            kind=str(payload.get("kind") or "dev"),
            note=str(payload.get("note") or ""),
            lane=str(payload.get("lane") or ""),
            worktree=str(payload.get("worktree") or ""),
            pid=payload.get("pid"),
            host=str(payload.get("host") or ""),
            client=_client(payload),
            preempt=bool(payload.get("preempt")),
            project=str(payload.get("project") or ""),
        )
        status = 200 if result.get("ok") else (409 if result.get("decision") == "denied" else 400)
        return _json(status, result)

    if route == "/_board/api/take":
        result = board.take(payload.get("id"), str(payload.get("agent") or ""),
                            ttl_min=payload.get("ttlMin"),
                            note=str(payload.get("note") or ""),
                            force=bool(payload.get("force")),
                            wait=bool(payload.get("wait")),
                            priority=payload.get("priority"),
                            client=_client(payload),
                            pid=payload.get("pid"),
                            host=str(payload.get("host") or ""),
                            harness=str(payload.get("harness") or payload.get("targetHarness") or ""),
                            model=str(payload.get("model") or ""),
                            effort=str(payload.get("effort") or ""),
                            permission_mode=str(payload.get("permissionMode") or "default"),
                            exec_mode=str(payload.get("execMode") or ""),
                            instruction=str(payload.get("instruction") or ""),
                            cwd=str(payload.get("cwd") or ""),
                            isolation=str(payload.get("isolation") or ""),
                            is_local=is_local,
                            open_client=bool(payload.get("openClient")))
        status = 200 if result.get("ok") else (409 if result.get("decision") in
                                               ("blocked", "locked", "denied") else 400)
        return _json(status, result)

    if route == "/_board/api/wait":
        return _json(200, board.wait(payload.get("id"),
                                     float(payload.get("timeout") or 30)))

    if route in ("/_board/api/release", "/_board/api/unlock"):
        return _json(200, board.close(payload.get("id"), str(payload.get("agent") or ""),
                                      "done", str(payload.get("note") or "已解锁")))

    if route == "/_board/api/beat":
        return _json(200, board.beat(payload.get("id"), str(payload.get("agent") or ""),
                                     payload.get("ttlMin")))

    if route == "/_board/api/close":
        return _json(200, board.close(payload.get("id"), str(payload.get("agent") or ""),
                                      str(payload.get("result") or "done"),
                                      str(payload.get("note") or "")))

    if route == "/_board/api/close_all":
        return _json(200, board.close_all(str(payload.get("agent") or ""),
                                          str(payload.get("note") or ""),
                                          result=str(payload.get("result") or "abandoned")))

    if route == "/_board/api/assign":
        result = board.assign(payload.get("id"), str(payload.get("agent") or payload.get("actor") or ""),
                              str(payload.get("assignee") or payload.get("to") or ""),
                              str(payload.get("note") or ""))
        return _json(200 if result.get("ok") else 400, result)

    if route == "/_board/api/say":
        return _json(200, board.say(payload.get("id"), str(payload.get("agent") or ""),
                                    str(payload.get("text") or "")))

    if route == "/_board/api/inbox":
        return _json(200, board.inbox(str(payload.get("agent") or ""),
                                      mark=payload.get("mark", True) is not False))

    if route == "/_board/api/reap":
        return _json(200, board.reap())

    if route in ("/_board/api/tasks/switch-harness", "/_board/api/runs/launch"):
        default_mode = "exec" if route.endswith("/launch") else "handoff"
        tid_val = payload.get("id") or payload.get("taskId")
        idem_key = str(payload.get("idempotencyKey") or "").strip()
        attempt_info = None
        if idem_key and tid_val:
            attempt_info = execution_recovery.begin_attempt(
                board.storage,
                task_id=int(tid_val),
                action=str(payload.get("execMode") or default_mode),
                harness=str(payload.get("harness") or ""),
                agent=str(payload.get("agent") or payload.get("actor") or "operator"),
                idempotency_key=idem_key,
            )
            if attempt_info.get("deduplicated"):
                return _json(200, {
                    "ok": True,
                    "deduplicated": True,
                    "executionId": attempt_info["attempt"]["executionId"],
                    "fenceToken": attempt_info["attempt"]["fenceToken"],
                    "attempt": attempt_info["attempt"],
                })
        res = board.switch_harness(
            tid_val,
            str(payload.get("harness") or ""),
            actor=str(payload.get("agent") or payload.get("actor") or "operator"),
            model=str(payload.get("model") or ""),
            exec_mode=str(payload.get("execMode") or default_mode),
            permission_mode=str(payload.get("permissionMode") or "default"),
            effort=str(payload.get("effort") or ""),
            instruction=str(payload.get("instruction") or ""),
            cwd=str(payload.get("cwd") or ""),
            isolation=str(payload.get("isolation") or ("auto" if payload.get("execMode", default_mode) == "exec" else "shared")),
            cancel_running=payload.get("cancelRunning", True) is not False,
            timeout_sec=int(payload.get("timeoutSec") or 900),
            is_local=is_local,
            open_client=payload.get("openClient", True) is not False,
        )
        if res.get("ok") and attempt_info:
            res["executionId"] = attempt_info["attempt"]["executionId"]
            res["fenceToken"] = attempt_info["attempt"]["fenceToken"]
            res["deduplicated"] = False
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/runs/open-terminal":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "打开独立终端仅允许本机 operator 使用"})
        res = board.open_run_terminal(
            run_id=payload.get("runId") or payload.get("id"),
            harness=str(payload.get("harness") or ""),
            cwd=str(payload.get("cwd") or ""),
            model=str(payload.get("model") or ""),
            permission_mode=str(payload.get("permissionMode") or "default"),
            prompt=str(payload.get("prompt") or ""),
            task_id=payload.get("taskId"),
            instruction=str(payload.get("instruction") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/harnesses/open-ide":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "打开 IDE 仅允许本机 operator 使用"})
        res = board.open_ide_client(
            harness=str(payload.get("harness") or ""),
            cwd=str(payload.get("cwd") or ""),
            prompt=str(payload.get("prompt") or ""),
            run_id=payload.get("runId") or payload.get("id"),
            force_open=bool(payload.get("forceOpen")),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/runs/cancel":
        res = board.cancel_run(
            payload.get("id") or payload.get("runId"),
            actor=str(payload.get("agent") or payload.get("actor") or "operator"),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/harnesses/probe":
        return _json(200, board.list_harnesses(force_probe=True))

    if route in ("/_board/api/harnesses/models", "/_board/api/harnesses/install",
                 "/_board/api/harnesses/check-updates", "/_board/api/harnesses/update",
                 "/_board/api/harnesses/login"):
        if method != "POST" or not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "请在网关主机以 operator 身份操作"})
        harness = str(payload.get("harness") or "").strip().lower()
        if route.endswith("/install"):
            res = board.runner.install(harness, status_only=payload.get("statusOnly") is True)
        elif route.endswith("/login"):
            res = board.runner.login_cli(harness, str(payload.get("cwd") or ""))
        elif route.endswith("/check-updates"):
            res = board.runner.check_updates(harness=harness, force=payload.get("force") is True)
        elif route.endswith("/update"):
            res = board.runner.update(harness, status_only=payload.get("statusOnly") is True)
        else:
            res = board.runner.models(harness, str(payload.get("cwd") or ""),
                                      refresh=payload.get("refresh") is True)
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/harnesses/config":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "设置 Harness 接入模型需要 operator 权限"})
        if "binaryPath" in payload:
            if not is_local:
                return _json(403, {"ok": False, "error": "CLI 路径只能在网关主机设置"})
            res = board.runner.configure_harness(str(payload.get("harness") or ""),
                                                 binary_path=str(payload["binaryPath"] or ""))
            return _json(200 if res.get("ok") else 400, res)
        model_val = str(payload.get("model") or payload.get("modelOverride") or "") if ("model" in payload or "modelOverride" in payload) else None
        effort_val = str(payload.get("effort") or payload.get("effortOverride") or "") if ("effort" in payload or "effortOverride" in payload) else None
        perm_val = str(payload.get("permissionMode") or payload.get("permissionOverride") or "default") if ("permissionMode" in payload or "permissionOverride" in payload) else None
        res = board.configure_harness(
            str(payload.get("harness") or payload.get("id") or ""),
            model=model_val,
            effort=effort_val,
            permission_mode=perm_val,
            actor=str(payload.get("agent") or payload.get("actor") or "cockpit"),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route in ("/_board/api/chat/open", "/_board/api/chat/send", "/_board/api/chat/cancel",
                 "/_board/api/chat/close", "/_board/api/chat/permission", "/_board/api/chat/config",
                 "/_board/api/chat/context", "/_board/api/chat/update", "/_board/api/chat/fork",
                 "/_board/api/chat/open-terminal", "/_board/api/chat/upload"):
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "CLI 对话只能在网关主机由 operator 操作"})
        actor = str(payload.get("agent") or payload.get("actor") or "cockpit")
        if route.endswith("/open"):
            res = board.open_acp_chat(payload, actor=actor)
        elif route.endswith("/context"):
            res = board.build_acp_context(payload, actor=actor)
        elif route.endswith("/send"):
            res = board.send_acp_chat(payload, actor=actor)
        elif route.endswith("/cancel"):
            res = board.cancel_acp_chat(payload, actor=actor)
        elif route.endswith("/close"):
            res = board.close_acp_chat(payload, actor=actor)
        elif route.endswith("/permission"):
            res = board.resolve_acp_permission(payload, actor=actor)
        elif route.endswith("/update"):
            res = board.update_acp_chat(payload, actor=actor)
        elif route.endswith("/fork"):
            res = board.fork_acp_chat(payload, actor=actor)
        elif route.endswith("/open-terminal"):
            res = board.open_acp_chat_terminal(payload)
        elif route.endswith("/upload"):
            res = board.upload_chat_attachment(payload)
        else:
            res = board.set_acp_config(payload, actor=actor)
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/projects/import":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "导入项目需要 operator 权限"})
        res = board.import_project(str(payload.get("path") or payload.get("rootPath") or ""),
                                   label=str(payload.get("label") or payload.get("name") or ""),
                                   actor=str(payload.get("agent") or payload.get("actor") or "cockpit"))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/projects/inject":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "植入规则需要 operator 权限"})
        clients = payload.get("clients") or []
        if isinstance(clients, str):
            clients = [clients]
        res = board.inject_project_rules(
            str(payload.get("key") or payload.get("project") or payload.get("path") or ""),
            clients=clients,
            actor=str(payload.get("agent") or payload.get("actor") or "cockpit"),
            gateway=str(payload.get("gateway") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/skills/share":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "勾选共享 skill 需要 operator 权限"})
        res = board.set_skill_shared(str(payload.get("id") or payload.get("skillId") or ""),
                                     bool(payload.get("shared")),
                                     actor=str(payload.get("agent") or payload.get("actor") or "cockpit"))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/skills/share/bulk":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "批量共享 skills 需要 operator 权限"})
        ids = payload.get("ids") or payload.get("skillIds") or []
        if not isinstance(ids, list):
            ids = [ids]
        res = board.set_skills_shared_bulk(
            [str(x) for x in ids],
            bool(payload.get("shared")),
            actor=str(payload.get("agent") or payload.get("actor") or "cockpit"),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/skills/dirs/import":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "导入 Skills 目录需要本机 operator 权限"})
        res = board.import_skill_dir(
            str(payload.get("path") or payload.get("rootPath") or ""),
            label=str(payload.get("label") or payload.get("name") or ""),
            harness=str(payload.get("harness") or ""),
            actor=str(payload.get("agent") or payload.get("actor") or "cockpit"),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/skills/dirs/remove":
        if not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "移除 Skills 目录需要本机 operator 权限"})
        res = board.remove_skill_dir(
            str(payload.get("id") or payload.get("rootId") or payload.get("path") or payload.get("rootPath") or ""),
            actor=str(payload.get("agent") or payload.get("actor") or "cockpit"),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/mcp-errors/report":
        res = board.report_mcp_error(payload,
                                     actor=str(payload.get("agent") or payload.get("actor") or "agent"))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/mcp-errors/share":
        if auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "勾选共享 MCP 报错需要 operator 权限"})
        res = board.set_mcp_error_shared(payload.get("id"), bool(payload.get("shared")),
                                         solution=str(payload.get("solution") or ""),
                                         actor=str(payload.get("agent") or payload.get("actor") or "cockpit"))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/openai-providers/save":
        if method != "POST" or auth.get("role") != "operator":
            return _provider_denied(auth, "保存模型 API 配置")
        try:
            res = board.runner.openai_store.upsert_provider(payload)
            return _json(200 if res.get("ok") else 400, res)
        except Exception as exc:
            return _json(400, {"ok": False, "error": str(exc)})

    if route == "/_board/api/openai-providers/delete":
        if method != "POST" or auth.get("role") != "operator":
            return _provider_denied(auth, "删除模型 API 配置")
        res = board.runner.openai_store.delete_provider(str(payload.get("id") or payload.get("providerId") or ""))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/openai-providers/default-compressor":
        if method != "POST" or auth.get("role") != "operator":
            return _provider_denied(auth, "设置默认压缩模型")
        res = board.runner.openai_store.set_default_compressor(str(payload.get("id") or payload.get("providerId") or ""))
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/openai-providers/test":
        if method != "POST" or auth.get("role") != "operator":
            return _provider_denied(auth, "测试模型连通性")
        pid = str(payload.get("id") or payload.get("providerId") or "").strip()
        prov = board.runner.openai_store.get_provider(pid, include_secret=True) if pid else None
        base_url = str(payload.get("baseUrl") or "").strip()
        model_id = str(payload.get("model") or "").strip()
        if base_url and model_id:
            candidate = dict(prov or {})
            candidate.update({
                "baseUrl": base_url,
                "model": model_id,
                "stream": payload.get("stream", True) is not False,
            })
            raw_k = str(payload.get("apiKey") or "").strip()
            if raw_k and "••••" not in raw_k and "***" not in raw_k:
                candidate["apiKey"] = raw_k
            prov = candidate
        if not prov:
            msg = "未找到可测试的模型配置" if pid else "请填写 API Base URL 和模型 ID 后再测试"
            return _json(400, {"ok": False, "error": msg})
        try:
            res = openai_api.test_provider_connection(prov)
            return _json(200, res)
        except Exception as exc:
            return _json(400, {"ok": False, "error": str(exc)})

    if route == "/_board/api/chat/compress":
        if method != "POST" or not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "上下文压缩需要本机 operator 权限"})
        backend = str(payload.get("backend") or "api").strip().lower()
        pid = str(payload.get("providerId") or "")
        provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None
        if backend == "api" and not provider:
            return _json(400, {"ok": False, "error": "尚未配置 OpenAI 兼容压缩模型，请先添加 API 配置或使用极速压缩"})
        res = context_compressor.compress_handoff_context(
            board.storage,
            provider,
            chat_id=int(payload.get("chatId") or 0),
            handoff_sources=payload.get("handoffSources") if isinstance(payload.get("handoffSources"), list) else [],
            user_intent=str(payload.get("userIntent") or ""),
            target_harness=str(payload.get("targetHarness") or ""),
            include_current_chat=payload.get("includeCurrentChat", True) is not False,
            mode=str(payload.get("mode") or "balanced"),
            backend=backend,
            raw_text_override=str(payload.get("rawText") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/context/compressed":
        if auth.get("role") != "operator" or not is_local:
            return _json(403, {"ok": False, "error": "读取绑定压缩上下文需要本机 operator 权限"})
        skey = str(query.get("sourceKey", [""])[0] or "").strip()
        if skey:
            return _json(200, {"ok": True, "compressed": board.storage.get_compressed_context(skey)})
        return _json(200, {"ok": True, "items": board.storage.list_compressed_contexts()})

    if route == "/_board/api/context/compress":
        if method != "POST" or not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "压缩并绑定上下文需要本机 operator 权限"})
        backend = str(payload.get("backend") or "api").strip().lower()
        pid = str(payload.get("providerId") or "")
        provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None
        res = context_compressor.compress_and_bind(
            board.storage,
            source_key=str(payload.get("sourceKey") or ""),
            task_id=int(payload.get("taskId") or 0),
            compress_kind=str(payload.get("compressKind") or payload.get("kind") or "handoff"),
            backend=backend,
            provider=provider,
            runner=board.runner,
            cli_harness=str(payload.get("cliHarness") or ""),
            mode=str(payload.get("mode") or "balanced"),
            user_intent=str(payload.get("userIntent") or ""),
            target_harness=str(payload.get("targetHarness") or ""),
            cwd=str(payload.get("cwd") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route in ("/_board/api/worktrees/create", "/_board/api/worktrees/adopt",
                 "/_board/api/worktrees/integrate", "/_board/api/worktrees/remove"):
        from .worktree_api import dispatch as worktree_dispatch
        return worktree_dispatch(method, route, payload, auth, is_local, board)

    if route == "/_board/api/auth/setup":
        if method != "POST" or not is_local:
            return _json(403, {"ok": False, "error": "首次密码设置仅限本机"})
        new_pwd = str(payload.get("newPassword") or payload.get("password") or "")
        err = _validate_access_password(new_pwd, "本机访问密码")
        if err:
            return _json(400, {"ok": False, "error": err})
        with _AUTH_LOCK:
            try:
                auth_record = _ensure_auth_record(board)
            except Exception:
                return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})
            if str(auth_record.get("operatorHash") or ""):
                return _json(409, {"ok": False, "error": "访问密码已设置，请直接解锁"})
            updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
            record = dict(auth_record)
            record.update({
                "version": 1,
                "operatorHash": security.hash_access_password(new_pwd),
                "viewerHash": str(auth_record.get("viewerHash") or ""),
                "updatedAt": updated_at,
                "source": "user-setup",
            })
            try:
                board.storage.save_auth_record(record)
            except Exception as exc:
                return _json(500, {"ok": False, "error": f"保存密码配置失败: {exc}"})
        _rotate_session_secret(board)
        _clear_unlock_failures()
        _security("auth.first_run_password_set", "operator")
        exp = int(time.time()) + SESSION_TTL_SEC
        ticket = _session(exp, "operator")
        res_payload = {
            "ok": True,
            "operatorConfigured": True,
            "viewerConfigured": False,
            "source": "database",
            "storage": "sqlite:board.db",
            "updatedAt": updated_at,
            "operatorIsDefault": False,
            "setupRequired": False,
            "session": ticket,
            "role": "operator",
        }
        status, hdrs, data = _json(200, res_payload)
        if ticket:
            hdrs["Set-Cookie"] = session_cookie(ticket)
        return status, hdrs, data

    if route == "/_board/api/auth/reset-password":
        # 忘记密码的本机恢复通道：必须同时满足「直接本机连接 + 裸维护钥」。
        # 维护钥只存在于本机 private state（admin-token/环境变量），远程会话票据无权重置。
        supplied_cred = _extract_credential(headers)
        cred_kind, _cred_role = credential_kind(supplied_cred)
        if method != "POST" or not is_local or cred_kind != "raw":
            return _json(403, {"ok": False, "error": "重置访问密码仅限本机维护钥调用"})
        new_pwd = str(payload.get("newPassword") or payload.get("password") or "")
        err = _validate_access_password(new_pwd, "本机访问密码")
        if err:
            return _json(400, {"ok": False, "error": err})
        with _AUTH_LOCK:
            try:
                auth_record = _ensure_auth_record(board)
            except Exception:
                return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})
            updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
            record = dict(auth_record) if isinstance(auth_record, dict) else {"version": 1, "createdAt": updated_at}
            record.update({
                "version": 1,
                "operatorHash": security.hash_access_password(new_pwd),
                "updatedAt": updated_at,
                "source": "maintenance-reset",
            })
            try:
                board.storage.save_auth_record(record)
            except Exception as exc:
                return _json(500, {"ok": False, "error": f"保存密码配置失败: {exc}"})
        _rotate_session_secret(board)
        _clear_unlock_failures()
        _security("auth.password_reset_via_maintenance_key", "operator")
        return _json(200, {"ok": True, "reset": True, "updatedAt": updated_at})

    if route == "/_board/api/auth/password":
        if method != "POST" or not is_local or auth.get("role") != "operator":
            return _json(403, {"ok": False, "error": "修改访问密码需要本机 operator 权限"})
        try:
            auth_record = _ensure_auth_record(board)
        except Exception:
            return _json(503, {"ok": False, "error": "访问密码数据库暂不可用"})
        current_pwd = str(payload.get("currentPassword") or "")
        new_pwd = str(payload.get("newPassword") or "")
        viewer_pwd = str(payload.get("viewerPassword") or "")
        clear_viewer = bool(payload.get("clearViewer"))
        current_hash = str(auth_record.get("operatorHash") or "")
        if not _password_matches(current_pwd, current_hash):
            _security("auth.password_failed", "operator")
            return _json(403, {"ok": False, "error": "当前访问密码不正确"})
        if not new_pwd and not viewer_pwd and not clear_viewer:
            return _json(400, {"ok": False, "error": "请填写要修改的新密码"})
        if new_pwd:
            err = _validate_access_password(new_pwd, "新管理密码")
            if err:
                return _json(400, {"ok": False, "error": err})
        if viewer_pwd and not clear_viewer:
            err = _validate_access_password(viewer_pwd, "只读访问密码")
            if err:
                return _json(400, {"ok": False, "error": err})

        target_op_hash = security.hash_access_password(new_pwd) if new_pwd else current_hash
        existing_viewer_hash = str(auth_record.get("viewerHash") or "")
        target_vw_hash = "" if clear_viewer else (
            security.hash_access_password(viewer_pwd) if viewer_pwd else existing_viewer_hash
        )
        if new_pwd and target_vw_hash and _password_matches(new_pwd, target_vw_hash):
            return _json(400, {"ok": False, "error": "管理密码与只读访问密码不能相同"})
        if viewer_pwd and _password_matches(viewer_pwd, target_op_hash):
            return _json(400, {"ok": False, "error": "管理密码与只读访问密码不能相同"})

        updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        record = dict(auth_record)
        record.update({
            "version": 1,
            "operatorHash": target_op_hash,
            "viewerHash": target_vw_hash,
            "updatedAt": updated_at,
            "source": "database",
        })
        try:
            board.storage.save_auth_record(record)
        except Exception as exc:
            return _json(500, {"ok": False, "error": f"保存密码配置失败: {exc}"})
        _rotate_session_secret(board)
        _clear_unlock_failures()
        _security("auth.password_updated", "operator")
        exp = int(time.time()) + SESSION_TTL_SEC
        ticket = _session(exp, "operator")
        res_payload = {
            "ok": True,
            "operatorConfigured": bool(target_op_hash),
            "viewerConfigured": bool(target_vw_hash),
            "source": "database",
            "storage": "sqlite:board.db",
            "updatedAt": updated_at,
            "operatorIsDefault": _password_matches(DEFAULT_OPERATOR_PASSWORD, target_op_hash),
            "session": ticket,
        }
        status, hdrs, data = _json(200, res_payload)
        if ticket:
            hdrs["Set-Cookie"] = session_cookie(ticket)
        return status, hdrs, data

    if route == "/_board/api/executions/begin":
        tid_val = payload.get("taskId") or payload.get("id")
        if not tid_val:
            return _json(400, {"ok": False, "error": "缺少 taskId"})
        res = execution_recovery.begin_attempt(
            board.storage,
            task_id=int(tid_val),
            action=str(payload.get("action") or "exec"),
            harness=str(payload.get("harness") or ""),
            agent=str(payload.get("agent") or payload.get("actor") or ""),
            run_id=payload.get("runId"),
            chat_id=payload.get("chatId"),
            pid=payload.get("pid"),
            native_session_id=str(payload.get("nativeSessionId") or ""),
            idempotency_key=str(payload.get("idempotencyKey") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/executions/commit":
        eid = str(payload.get("executionId") or "").strip()
        exp_fence = payload.get("expectedFence")
        res = execution_recovery.commit_attempt(
            board.storage,
            eid,
            status=str(payload.get("status") or "completed"),
            result=payload.get("result") if isinstance(payload.get("result"), dict) else {},
            expected_fence=int(exp_fence) if exp_fence not in (None, "") else None,
        )
        status = 200 if res.get("ok") else (409 if res.get("fenced") else 400)
        return _json(status, res)

    if route == "/_board/api/tasks/verify":
        tid_val = payload.get("id") or payload.get("taskId")
        if not tid_val:
            return _json(400, {"ok": False, "error": "缺少任务 id"})
        tid_int = int(tid_val)
        mode = str(payload.get("mode") or "self_reported").strip().lower()
        actor = str(payload.get("agent") or payload.get("actor") or "operator")
        if mode == "gateway":
            if not is_local or auth.get("role") != "operator":
                return _json(403, {"ok": False, "error": "网关实测验证仅允许本机 operator 执行"})
            t_db, _, _ = board.storage.get_task_full(tid_int)
            if not t_db:
                return _json(404, {"ok": False, "error": f"任务 #{tid_int} 不存在"})
            allowed_roots = [Path(board.repo_root)]
            if t_db.get("worktree"):
                allowed_roots.append(Path(str(t_db["worktree"])))
            cwd = Path(str(payload.get("cwd") or t_db.get("worktree") or board.repo_root))
            res = evidence_ledger.run_gateway_verification(
                board.storage,
                task_id=tid_int,
                actor=actor,
                command=payload.get("command") or "",
                cwd=cwd,
                allowed_roots=allowed_roots,
                timeout_sec=int(payload.get("timeoutSec") or 120),
                execution_id=str(payload.get("executionId") or ""),
            )
            if res.get("ok"):
                v = res["verification"]
                board.say(tid_int, actor, f"[gateway_verified] {'PASS' if v['passed'] else 'FAIL'} `{v['command']}`")
            return _json(200 if res.get("ok") else 400, res)
        res = evidence_ledger.record_self_reported_verification(
            board.storage,
            task_id=tid_int,
            actor=actor,
            command=str(payload.get("command") or ""),
            passed=bool(payload.get("passed", True)),
            summary=str(payload.get("summary") or ""),
            git_head=str(payload.get("gitHead") or ""),
            execution_id=str(payload.get("executionId") or ""),
            output_tail=str(payload.get("outputTail") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/tasks/workflow":
        tid_val = payload.get("id") or payload.get("taskId")
        if not tid_val:
            return _json(400, {"ok": False, "error": "缺少任务 id"})
        tid_int = int(tid_val)
        actor = str(payload.get("agent") or payload.get("actor") or "operator")
        t_db, _, _ = board.storage.get_task_full(tid_int)
        if not t_db:
            return _json(404, {"ok": False, "error": f"任务 #{tid_int} 不存在"})
        res = evidence_ledger.advance_workflow(
            board.storage,
            task_id=tid_int,
            stage=str(payload.get("stage") or ""),
            actor=actor,
            author_hint=str(t_db.get("agent") or ""),
            to_agent=str(payload.get("to") or payload.get("assignee") or ""),
            note=str(payload.get("note") or ""),
            findings=payload.get("findings") if isinstance(payload.get("findings"), list) else None,
            allow_same_reviewer=bool(payload.get("allowSameReviewer")),
        )
        if res.get("ok"):
            board.notify_change("workflow_stage", task_id=tid_int, actor=actor, payload={"stage": res["workflow"]["stage"]})
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/tasks/handoff":
        tid_val = payload.get("id") or payload.get("taskId")
        if not tid_val:
            return _json(400, {"ok": False, "error": "缺少任务 id"})
        tid_int = int(tid_val)
        actor = str(payload.get("agent") or payload.get("actor") or "operator")
        to_agent = str(payload.get("to") or payload.get("assignee") or "").strip()
        note = str(payload.get("note") or "").strip()
        stage = str(payload.get("stage") or "").strip()
        t_db, _, _ = board.storage.get_task_full(tid_int)
        if not t_db:
            return _json(404, {"ok": False, "error": f"任务 #{tid_int} 不存在"})
        if stage:
            wf_res = evidence_ledger.advance_workflow(
                board.storage,
                task_id=tid_int,
                stage=stage,
                actor=actor,
                author_hint=str(t_db.get("agent") or ""),
                to_agent=to_agent,
                note=note,
                findings=payload.get("findings") if isinstance(payload.get("findings"), list) else None,
                allow_same_reviewer=bool(payload.get("allowSameReviewer")),
            )
            if not wf_res.get("ok"):
                return _json(400, wf_res)
            workflow = wf_res["workflow"]
        else:
            workflow = evidence_ledger.get_workflow(board.storage, tid_int)
        assign_res = board.assign(tid_int, actor, to_agent, note) if to_agent else {"ok": True, "task": board.task_detail(tid_int).get("task")}
        if not assign_res.get("ok"):
            return _json(400, assign_res)
        from . import git_evidence
        t_fresh, _, _ = board.storage.get_task_full(tid_int)
        ev = git_evidence.collect_git_evidence(t_fresh or t_db, board.storage, repo_root=str(board.repo_root))
        return _json(200, {
            "ok": True,
            "task": assign_res.get("task"),
            "workflow": workflow,
            "evidence": ev,
            "verifications": ev.get("verifications") or {},
            "handoffNote": git_evidence.render_git_evidence(ev),
        })

    return _json(404, {"ok": False, "error": "unknown board endpoint"})
