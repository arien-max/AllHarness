"""Dedicated local-only test operator identity management for AllHarness gateway."""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import security

TEST_SESSION_TTL_SEC = 24 * 3600
TEST_NONCE_PREFIX = "tst"
_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"

_CUTOFF_LOCK = threading.Lock()
_CUTOFF_CACHE: dict[str, Any] = {"path": None, "mtime": -1.0, "value": 0}


def cutoff_file(state_dir: Path) -> Path:
    return Path(state_dir) / "test-operator-cutoff"


def read_test_cutoff(state_dir: Path | None) -> int:
    if state_dir is None:
        return 0
    path = cutoff_file(state_dir)
    with _CUTOFF_LOCK:
        try:
            st = path.stat()
        except OSError:
            _CUTOFF_CACHE.update({"path": str(path), "mtime": -1.0, "value": 0})
            return 0
        mtime = float(st.st_mtime)
        if _CUTOFF_CACHE["path"] == str(path) and _CUTOFF_CACHE["mtime"] == mtime:
            return int(_CUTOFF_CACHE["value"])
        try:
            val = int((path.read_text(encoding="utf-8") or "0").strip())
        except Exception:
            val = 0
        _CUTOFF_CACHE.update({"path": str(path), "mtime": mtime, "value": val})
        return val


def write_test_cutoff(state_dir: Path, ts: int) -> None:
    path = cutoff_file(state_dir)
    security.write_private_text(path, str(int(ts)))
    with _CUTOFF_LOCK:
        try:
            mtime = float(path.stat().st_mtime)
        except OSError:
            mtime = -1.0
        _CUTOFF_CACHE.update({"path": str(path), "mtime": mtime, "value": int(ts)})


def ticket_nonce(ticket: str) -> str:
    parts = str(ticket or "").split(".")
    return parts[2] if len(parts) == 4 else ""


def is_test_ticket_request(headers, credential_from_headers_fn) -> bool:
    cred = credential_from_headers_fn(headers)
    nonce = ticket_nonce(cred)
    return nonce.startswith(TEST_NONCE_PREFIX)


def generate_test_password() -> str:
    return "Tst" + "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(21))


def handle_test_operator(
    payload: dict[str, Any],
    *,
    headers: Any,
    is_local: bool,
    auth: dict[str, Any],
    board: Any,
    state_dir: Path,
    ensure_auth_fn: Any,
    security_fn: Any,
    json_fn: Any,
    credential_from_headers_fn: Any,
):
    if not is_local or auth.get("role") != "operator":
        return json_fn(403, {"ok": False, "error": "管理测试身份需要本机 operator 权限"})
    if is_test_ticket_request(headers, credential_from_headers_fn):
        security_fn("test_operator.self_manage_denied", "test")
        return json_fn(403, {"ok": False, "error": "测试身份无权签发、轮换或吊销测试凭据"})

    action = str((payload or {}).get("action") or "").strip().lower()
    if action not in ("issue", "rotate", "disable"):
        return json_fn(400, {"ok": False, "error": "action 必须是 issue / rotate / disable"})

    try:
        auth_record = ensure_auth_fn(board)
    except Exception:
        return json_fn(503, {"ok": False, "error": "访问密码数据库暂不可用"})

    now = int(time.time())
    record = dict(auth_record)

    if action == "disable":
        record["testOperatorHash"] = ""
        record["testOperatorEnabled"] = False
        record["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        try:
            board.storage.save_auth_record(record)
            write_test_cutoff(state_dir, now)
        except Exception as exc:
            return json_fn(500, {"ok": False, "error": f"保存测试身份配置失败: {exc}"})
        security_fn("test_operator.disable", "operator")
        return json_fn(200, {"ok": True, "action": "disable", "testOperatorConfigured": False})

    pwd = generate_test_password()
    record["testOperatorHash"] = security.hash_access_password(pwd)
    record["testOperatorEnabled"] = True
    record["testOperatorIssuedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    record["updatedAt"] = record["testOperatorIssuedAt"]
    try:
        board.storage.save_auth_record(record)
        write_test_cutoff(state_dir, now)
    except Exception as exc:
        return json_fn(500, {"ok": False, "error": f"保存测试身份配置失败: {exc}"})

    security_fn(f"test_operator.{action}", "operator")
    return json_fn(200, {
        "ok": True,
        "action": action,
        "password": pwd,
        "identity": "test",
        "ttlHours": TEST_SESSION_TTL_SEC // 3600,
    })


def try_test_unlock(
    auth_record: dict[str, Any],
    password: str,
    *,
    is_local: bool,
    now: float,
    password_matches_fn: Any,
    session_fn: Any,
    session_cookie_fn: Any,
    security_fn: Any,
    json_fn: Any,
    record_fail_fn: Any,
):
    test_hash = str(auth_record.get("testOperatorHash") or "")
    test_ok = bool(test_hash) and bool(auth_record.get("testOperatorEnabled", True)) and password_matches_fn(password, test_hash)
    if not test_ok:
        return None
    if not is_local:
        record_fail_fn()
        security_fn("unlock.test_remote_denied")
        return json_fn(403, {"ok": False, "error": "测试身份仅限本机"})
    exp = int(now) + TEST_SESSION_TTL_SEC
    ticket = session_fn(exp, "operator", nonce=TEST_NONCE_PREFIX + secrets.token_urlsafe(10))
    if not ticket:
        security_fn("unlock.signing_unavailable", "operator.test")
        return json_fn(503, {"ok": False, "error": "会话签名密钥未配置或不可用"})
    security_fn("unlock.success", "operator.test")
    status, hdrs, data = json_fn(200, {"ok": True, "session": ticket, "expiresAt": exp, "role": "operator", "identity": "test"})
    hdrs["Set-Cookie"] = session_cookie_fn(ticket)
    return status, hdrs, data
