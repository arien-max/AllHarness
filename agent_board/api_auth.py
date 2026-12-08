"""Authentication, session ticket, and project-token guard helpers for AllHarness Board API.

Extracted from ``api.py`` to keep the HTTP dispatcher well below the 2200-line
module ceiling while preserving 100% attribute/monkeypatch compatibility with
``api.*`` state globals.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import env_compat, execution_recovery, gateway_turbo, security

TOKEN = env_compat.env_str("ALLHARNESS_KEY", "SCOPEBATON_KEY", "FLOWOPS_MAINT_KEY", default="")
VIEW_TOKEN = env_compat.env_str("ALLHARNESS_VIEW_KEY", "SCOPEBATON_VIEW_KEY", "FLOWOPS_BOARD_VIEW_KEY", default="")
DEFAULT_OPERATOR_PASSWORD = "abc123"
_AUTH_LOCK = threading.RLock()

CLIENT_KEYS = (
    "harness", "label", "model", "confidence", "instance", "evidence",
    "modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt",
)

SESSION_TTL_SEC = 60 * 24 * 3600
_UNLOCK_FAILS: dict[str, list[float]] = {"local": [], "remote": []}
_UNLOCK_LOCK = threading.Lock()
SECURITY_LOG = Path.cwd() / "var" / "board" / "security.log"
_SESSION_SECRET = secrets.token_urlsafe(36)
_SESSION_SECRET_PATH: Path | None = None
_SESSION_SECRET_LOCK = threading.Lock()
_SESSION_REVOCATIONS_PATH: Path | None = None
_REVOKED_SESSIONS: dict[str, int] = {}
_REVOKED_LOCK = threading.Lock()
_MAX_REVOKED_SESSIONS = 4096

_PROJECT_WRITE_ROUTES = {
    "/_board/api/hello", "/_board/api/check", "/_board/api/claim", "/_board/api/acquire",
    "/_board/api/take", "/_board/api/wait", "/_board/api/release", "/_board/api/unlock",
    "/_board/api/beat", "/_board/api/close", "/_board/api/say", "/_board/api/inbox",
    "/_board/api/mcp-errors/report",
    "/_board/api/tasks/handoff", "/_board/api/tasks/verify", "/_board/api/tasks/workflow",
    "/_board/api/executions/begin", "/_board/api/executions/commit",
    "/_board/api/kb/propose", "/_board/api/kb/feedback", "/_board/api/kb/govern", "/_board/api/kb/wiki/note/status",
    "/_board/api/traces/ingest",
}
_PROJECT_ID_ROUTES = {
    "/_board/api/take", "/_board/api/wait", "/_board/api/release", "/_board/api/unlock",
    "/_board/api/beat", "/_board/api/close", "/_board/api/say",
    "/_board/api/tasks/handoff", "/_board/api/tasks/verify", "/_board/api/tasks/workflow",
    "/_board/api/executions/begin",
}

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


def _host() -> Any:
    """Return the loaded ``api`` module if present so test monkeypatches on ``api.*`` take effect."""
    for name in ("agent_board.api", "tools.agent_board.api"):
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    return sys.modules[__name__]


def _auth_config_path(board=None) -> Path:
    if board is not None and getattr(board, "dir", None):
        return Path(board.dir) / "auth.json"
    return _host().SECURITY_LOG.parent / "auth.json"


def _read_legacy_auth(board=None) -> dict:
    cfg_path = _auth_config_path(board)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _scrub_legacy_auth(board=None, legacy: dict | None = None) -> None:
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
        pass


def _valid_auth_record(record: dict) -> bool:
    if not isinstance(record, dict) or not isinstance(record.get("operatorHash"), str):
        return False
    if record.get("operatorHash", "").startswith("pbkdf2-sha256$"):
        return True
    return str(record.get("source") or "").endswith("setup-pending") and record.get("operatorHash") == ""


def _ensure_auth_record(board) -> dict:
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
        initial_viewer = str(legacy.get("viewerKey") or "") if "viewerKey" in legacy else _host().VIEW_TOKEN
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


_DEFAULT_PW_HASH_CACHE: dict[str, bool] = {}
_DEFAULT_PW_CACHE_LOCK = threading.Lock()


def _is_default_operator_password(operator_hash: str) -> bool:
    if not operator_hash:
        return False
    with _DEFAULT_PW_CACHE_LOCK:
        if operator_hash in _DEFAULT_PW_HASH_CACHE:
            return _DEFAULT_PW_HASH_CACHE[operator_hash]
    matched = _password_matches(DEFAULT_OPERATOR_PASSWORD, operator_hash)
    with _DEFAULT_PW_CACHE_LOCK:
        if len(_DEFAULT_PW_HASH_CACHE) >= 8:
            _DEFAULT_PW_HASH_CACHE.clear()
        _DEFAULT_PW_HASH_CACHE[operator_hash] = matched
    return matched


def _auth_status_snapshot(board=None) -> dict:
    record = _ensure_auth_record(board)
    operator_hash = str(record.get("operatorHash") or "")
    return {
        "ok": True,
        "operatorConfigured": bool(operator_hash),
        "viewerConfigured": bool(record.get("viewerHash")),
        "testOperatorConfigured": bool(record.get("testOperatorHash")),
        "source": "database",
        "storage": "sqlite:board.db",
        "updatedAt": str(record.get("updatedAt") or ""),
        "operatorIsDefault": _is_default_operator_password(operator_hash),
        "setupRequired": not bool(operator_hash),
    }


def _validate_access_password(value: str, label: str) -> str:
    if len(value) < 6 or len(value) > 128:
        return f"{label}长度需在 6 到 128 个字符之间"
    if security.ascii_bytes(value) is None or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return f"{label}仅支持可打印 ASCII 字符"
    return ""


def _clear_unlock_failures() -> None:
    h = _host()
    with h._UNLOCK_LOCK:
        h._UNLOCK_FAILS["local"].clear()
        h._UNLOCK_FAILS["remote"].clear()


def _session_state_dir(board=None) -> Path:
    if board is not None and getattr(board, "dir", None):
        return Path(board.dir)
    return _host().SECURITY_LOG.parent


def _session_secret_file(board=None) -> Path:
    return _session_state_dir(board) / "session-secret"


def _session_revocations_file(board=None) -> Path:
    return _session_state_dir(board) / "session-revocations.json"


def _ensure_session_state(board=None) -> None:
    h = _host()
    secret_path = _session_secret_file(board)
    revocations_path = _session_revocations_file(board)
    with h._SESSION_SECRET_LOCK:
        if (h._SESSION_SECRET_PATH is None or board is not None) and h._SESSION_SECRET_PATH != secret_path:
            token, persisted = security.load_or_create_private_token(secret_path, h._SESSION_SECRET)
            h._SESSION_SECRET = token
            h._SESSION_SECRET_PATH = secret_path if persisted else None
    now = int(time.time())
    with h._REVOKED_LOCK:
        if (h._SESSION_REVOCATIONS_PATH is None or board is not None) and h._SESSION_REVOCATIONS_PATH != revocations_path:
            h._REVOKED_SESSIONS.clear()
            h._REVOKED_SESSIONS.update(security.load_revocation_map(revocations_path, now))
            h._SESSION_REVOCATIONS_PATH = revocations_path
        _prune_revoked_locked(now)


def _session_key() -> bytes | None:
    h = _host()
    with h._SESSION_SECRET_LOCK:
        return security.ascii_bytes(h._SESSION_SECRET)


def _rotate_session_secret(board=None) -> None:
    h = _host()
    secret_path = _session_secret_file(board)
    revocations_path = _session_revocations_file(board)
    token = secrets.token_urlsafe(36)
    persisted = security.write_private_token(secret_path, token)
    with h._SESSION_SECRET_LOCK:
        h._SESSION_SECRET = token
        h._SESSION_SECRET_PATH = secret_path if persisted else None
    with h._REVOKED_LOCK:
        h._REVOKED_SESSIONS.clear()
        h._SESSION_REVOCATIONS_PATH = revocations_path
        security.write_revocation_map(revocations_path, {})


def _session_digest(ticket: str) -> str:
    raw = security.ascii_bytes(ticket)
    return hashlib.sha256(raw).hexdigest() if raw else ""


def _prune_revoked_locked(now: int) -> None:
    h = _host()
    expired = [k for k, exp in h._REVOKED_SESSIONS.items() if exp < now]
    for k in expired:
        h._REVOKED_SESSIONS.pop(k, None)
    overflow = len(h._REVOKED_SESSIONS) - _MAX_REVOKED_SESSIONS
    if overflow > 0:
        for k, _ in sorted(h._REVOKED_SESSIONS.items(), key=lambda item: item[1])[:overflow]:
            h._REVOKED_SESSIONS.pop(k, None)


def _is_session_revoked(ticket: str, now: int | None = None) -> bool:
    digest = _session_digest(ticket)
    if not digest:
        return False
    cur = int(time.time()) if now is None else now
    h = _host()
    with h._REVOKED_LOCK:
        exp = h._REVOKED_SESSIONS.get(digest)
        if exp is None:
            return False
        if exp < cur:
            h._REVOKED_SESSIONS.pop(digest, None)
            return False
        return True


def revoke_session(ticket: str) -> bool:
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
    h = _host()
    with h._REVOKED_LOCK:
        h._REVOKED_SESSIONS[digest] = exp
        _prune_revoked_locked(now)
        if h._SESSION_REVOCATIONS_PATH is not None:
            security.write_revocation_map(h._SESSION_REVOCATIONS_PATH, h._REVOKED_SESSIONS)
    return True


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
    if nonce.startswith("tst"):
        from . import test_identity
        h = _host()
        sdir = h._SESSION_SECRET_PATH.parent if h._SESSION_SECRET_PATH is not None else h.SECURITY_LOG.parent
        if (exp - test_identity.TEST_SESSION_TTL_SEC) < test_identity.read_test_cutoff(sdir):
            return ""
    return role


def credential_kind(value: str) -> tuple[str, str]:
    if security.token_equal(value, _host().TOKEN):
        return "raw", "operator"
    role = valid_session(value)
    return ("ticket", role) if role else ("", "")


def session_role(value: str) -> str:
    return credential_kind(value)[1]


def cookie_session_value(headers) -> str:
    cookie = headers.get("Cookie") or ""
    legacy_val = ""
    for part in cookie.split(";"):
        name, _, value = part.strip().partition("=")
        if name == env_compat.SESSION_COOKIE:
            return value
        if name == env_compat.LEGACY_SESSION_COOKIE and not legacy_val:
            legacy_val = value
    return legacy_val


def credential_from_headers(headers) -> str:
    supplied = headers.get("X-Maintenance-Key") or ""
    if supplied:
        return supplied
    return cookie_session_value(headers)


def _request_session_tickets(headers) -> list[str]:
    tickets: list[str] = []
    for candidate in (headers.get("X-Maintenance-Key") or "", cookie_session_value(headers)):
        if candidate and candidate not in tickets and credential_kind(candidate)[0] == "ticket":
            tickets.append(candidate)
    return tickets


def credential_valid(value: str) -> bool:
    return bool(credential_kind(value)[1])


def project_credential(headers, board) -> str:
    if board is None or not hasattr(board, "storage"):
        return ""
    project = str(
        headers.get(env_compat.PROJECT_HEADER)
        or headers.get(env_compat.LEGACY_PROJECT_HEADER)
        or ""
    ).strip()
    token = str(
        headers.get(env_compat.PROJECT_TOKEN_HEADER)
        or headers.get(env_compat.LEGACY_PROJECT_TOKEN_HEADER)
        or ""
    ).strip()
    if not project or not token:
        return ""
    try:
        return project if board.storage.validate_project_token(project, token) else ""
    except Exception:
        return ""


def auth_context(headers, is_local: bool, need_local: bool, query=None, board=None) -> dict:
    supplied = _extract_credential(headers, query)
    _kind, role = credential_kind(supplied)
    if role == "operator":
        if is_local:
            return {"role": "operator", "project": ""}
    elif role == "viewer" and not need_local:
        return {"role": "viewer", "project": ""}
    if is_local:
        project = project_credential(headers, board)
        if project:
            return {"role": "project", "project": project}
    return {}


def _norm_project(value: str) -> str:
    text = str(value or "").strip().strip("@").strip("/")
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", text).strip("-.")[:48]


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
        tid = payload.get("id")
        if tid in (None, ""):
            tid = payload.get("taskId")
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
            row = board.storage.conn.execute(
                "SELECT task_id FROM execution_attempts WHERE execution_id = ? LIMIT 1", (eid,)
            ).fetchone()
            if not row or board.storage.task_project(int(row["task_id"])) != project:
                return {"ok": False, "error": "执行记录不存在或不属于当前项目"}
        except Exception:
            return {"ok": False, "error": "执行归属查询失败，项目令牌拒绝操作"}
    return None


def _security(event: str, detail: str = "") -> None:
    log_path = _host().SECURITY_LOG
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {event} {detail[:180]}\n")
    except OSError:
        pass


def _json(status: int, obj) -> tuple[int, dict, bytes]:
    body = gateway_turbo.fast_json_bytes(obj)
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
    supplied = headers.get("X-Maintenance-Key") or ""
    if not supplied:
        supplied = credential_from_headers(headers)
    return supplied


def browser_ticket(headers, is_local: bool, board=None) -> tuple[str, str]:
    _ensure_session_state(board)
    supplied = _extract_credential(headers)
    kind, role = credential_kind(supplied)
    if role == "operator":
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
    return (f"{env_compat.SESSION_COOKIE}=" + ticket +
            f"; Path=/_board; Max-Age={SESSION_TTL_SEC}; HttpOnly; SameSite=Strict")


def clear_session_cookie() -> str:
    return (f"{env_compat.SESSION_COOKIE}=; Path=/_board; Max-Age=0; "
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


def _provider_denied(auth: dict, action: str) -> tuple[int, dict, bytes]:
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
