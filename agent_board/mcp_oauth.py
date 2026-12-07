"""OAuth 2.1 Authorization Server + Discovery for AllHarness Gateway MCP.

Enables web MCP clients (such as Gemini Web Custom Connections) that require:
- MCP Server URL (Streamable HTTP)
- OAuth Client ID + Client Secret
- RFC 9728 Protected Resource Metadata (/.well-known/oauth-protected-resource)
- RFC 8414 Authorization Server Metadata (/.well-known/oauth-authorization-server)
- Authorization Code Flow with PKCE (S256 / plain) + Refresh Token

Security:
- The user explicitly authorizes each connection on `/_board/mcp/oauth/authorize`
  by pasting an active MCP token (`ahmcp_...`) created in the local Cockpit.
- The issued OAuth access token delegates directly to that MCP token, so
  project permissions, remote-write switches, and instant revocation apply.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlencode, urlsplit, urlunsplit

from . import mcp_settings, mcp_tokens, security

CODE_TTL_SEC = 300.0
# 延长 OAuth access_token 生命周期至 30 天，避免每天过期触发重授权（底层 ahmcp_ 密钥每次请求仍实时校验吊销状态）
ACCESS_TTL_SEC = 2592000
MAX_CODES = 200
MAX_REFRESH = 200
# form-action would also restrict each redirect after the authorization POST.
# The form itself posts to a fixed same-origin path, and scripts remain disabled.
AUTHORIZE_CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"

_STORES_LOCK = threading.Lock()
_STORES: dict[str, "OAuthStore"] = {}


def _header(headers, name: str) -> str:
    if isinstance(headers, dict):
        low = name.lower()
        for k, v in headers.items():
            if str(k).lower() == low:
                return str(v)
        return ""
    return security.header_value(headers, name)


def resolve_base_origin(headers, settings: dict[str, Any] | None = None) -> str:
    pub = str((settings or {}).get("publicBaseUrl") or "").strip().rstrip("/")
    host = _header(headers, "X-Forwarded-Host").strip() or _header(headers, "Host").strip()
    proto = _header(headers, "X-Forwarded-Proto").strip().lower()
    if proto not in ("http", "https"):
        proto = "https" if (pub.startswith("https://") and host and host in pub) else "http"
    if host:
        computed = f"{proto}://{host}"
        if pub and urlsplit(pub).netloc.lower() == host.lower():
            return pub
        return computed
    return pub or "http://127.0.0.1:8790"


def _valid_redirect_uri(uri: str) -> bool:
    raw = str(uri or "").strip()
    if not raw or len(raw) > 1000:
        return False
    try:
        parsed = urlsplit(raw)
    except Exception:
        return False
    if parsed.fragment or parsed.username or parsed.password:
        return False
    if parsed.scheme == "https" and parsed.netloc:
        return True
    if parsed.scheme == "http" and security.is_loopback_host(parsed.hostname or ""):
        return True
    return False


def _append_query(uri: str, params: dict[str, str]) -> str:
    parsed = urlsplit(uri)
    existing = parse_qs(parsed.query, keep_blank_values=True)
    flat: list[tuple[str, str]] = []
    for k, vals in existing.items():
        for v in vals:
            flat.append((k, v))
    for k, v in params.items():
        if v:
            flat.append((k, v))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(flat), parsed.fragment))


def _pkce_verify(verifier: str, challenge: str, method: str) -> bool:
    if not challenge:
        return True
    if not verifier:
        return False
    m = (method or "plain").strip()
    if m == "S256":
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        calc = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return hmac.compare_digest(calc, challenge)
    if m == "plain":
        return hmac.compare_digest(verifier, challenge)
    return False


def _parse_form_or_json(body: bytes, content_type: str) -> dict[str, str]:
    ctype = (content_type or "").lower()
    text = (body or b"").decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    if "application/json" in ctype or text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items() if v is not None}
        except Exception:
            return {}
    qs = parse_qs(text, keep_blank_values=True)
    return {str(k): str(vals[0]) for k, vals in qs.items() if vals}


def _basic_client_creds(headers) -> tuple[str, str]:
    auth = _header(headers, "Authorization").strip()
    if len(auth) >= 6 and auth[:6].lower() == "basic ":
        try:
            decoded = base64.b64decode(auth[6:].strip()).decode("utf-8")
            if ":" in decoded:
                cid, csec = decoded.split(":", 1)
                return unquote_plus(cid), unquote_plus(csec)
        except Exception:
            pass
    return "", ""


class OAuthStore:
    """Thread-safe OAuth client credentials, auth codes, and refresh tokens."""

    def __init__(self, board_dir: Path | str):
        self.dir = Path(board_dir)
        self.path = self.dir / "mcp-oauth.json"
        self._lock = threading.Lock()
        self._mtime_ns: int = -1
        self._data: dict[str, Any] = {}

    def _stat_mtime_ns(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return -1

    def _default_data(self) -> dict[str, Any]:
        return {
            "clientId": "ah_cid_" + secrets.token_hex(8),
            "clientSecret": "ah_csec_" + secrets.token_urlsafe(24),
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "dynamicClients": {},
            "authCodes": {},
            "refreshTokens": {},
        }

    def _load_locked(self) -> None:
        mtime = self._stat_mtime_ns()
        if mtime >= 0 and mtime == self._mtime_ns and self._data:
            return
        if mtime < 0:
            self._data = self._default_data()
            self._save_locked()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("clientId") and raw.get("clientSecret"):
                raw.setdefault("dynamicClients", {})
                raw.setdefault("authCodes", {})
                raw.setdefault("refreshTokens", {})
                self._data = raw
                self._mtime_ns = mtime
                return
        except Exception:
            pass
        self._data = self._default_data()
        self._save_locked()

    def _save_locked(self) -> None:
        payload = json.dumps(self._data, ensure_ascii=False, indent=2) + "\n"
        security.write_private_text(self.path, payload, encoding="utf-8")
        self._mtime_ns = self._stat_mtime_ns()

    def credentials(self) -> dict[str, str]:
        with self._lock:
            self._load_locked()
            return {
                "clientId": str(self._data.get("clientId") or ""),
                "clientSecret": str(self._data.get("clientSecret") or ""),
                "createdAt": str(self._data.get("createdAt") or ""),
            }

    def rotate_credentials(self) -> dict[str, str]:
        with self._lock:
            self._load_locked()
            self._data["clientId"] = "ah_cid_" + secrets.token_hex(8)
            self._data["clientSecret"] = "ah_csec_" + secrets.token_urlsafe(24)
            self._data["createdAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self._data["refreshTokens"] = {}
            self._data["authCodes"] = {}
            self._save_locked()
            return {
                "clientId": self._data["clientId"],
                "clientSecret": self._data["clientSecret"],
                "createdAt": self._data["createdAt"],
            }

    def register_dynamic_client(self, req: dict[str, Any]) -> dict[str, Any]:
        redirects = req.get("redirect_uris") if isinstance(req.get("redirect_uris"), list) else []
        valid_redirects = [str(u) for u in redirects if _valid_redirect_uri(str(u))]
        if not valid_redirects or len(valid_redirects) != len(redirects):
            raise ValueError("redirect_uris must contain valid callback URLs")
        cid = "ah_dcr_" + secrets.token_hex(8)
        csec = "ah_dsec_" + secrets.token_urlsafe(24)
        now_ts = int(time.time())
        with self._lock:
            self._load_locked()
            dcr = dict(self._data.get("dynamicClients") or {})
            if len(dcr) >= 30:
                oldest = next(iter(dcr))
                dcr.pop(oldest, None)
            dcr[cid] = {
                "clientSecret": csec,
                "redirectUris": valid_redirects,
                "clientName": str(req.get("client_name") or "mcp-client")[:80],
                "createdAt": now_ts,
            }
            self._data["dynamicClients"] = dcr
            self._save_locked()
        return {
            "client_id": cid,
            "client_secret": csec,
            "client_id_issued_at": now_ts,
            "client_secret_expires_at": 0,
            "redirect_uris": valid_redirects,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_post",
        }

    def validate_client(self, client_id: str, client_secret: str = "", *, require_secret: bool = False) -> bool:
        cid = str(client_id or "").strip()
        if not cid:
            return False
        with self._lock:
            self._load_locked()
            if hmac.compare_digest(cid, str(self._data.get("clientId") or "")):
                if not require_secret:
                    return True
                return hmac.compare_digest(str(client_secret or ""), str(self._data.get("clientSecret") or ""))
            dcr = (self._data.get("dynamicClients") or {}).get(cid)
            if isinstance(dcr, dict):
                if not require_secret:
                    return True
                return hmac.compare_digest(str(client_secret or ""), str(dcr.get("clientSecret") or ""))
        return False

    def redirect_uri_allowed(self, client_id: str, redirect_uri: str) -> bool:
        if not _valid_redirect_uri(redirect_uri):
            return False
        with self._lock:
            self._load_locked()
            if hmac.compare_digest(str(client_id or ""), str(self._data.get("clientId") or "")):
                return True
            dcr = (self._data.get("dynamicClients") or {}).get(client_id)
            return isinstance(dcr, dict) and redirect_uri in (dcr.get("redirectUris") or [])

    def create_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        mcp_token: str,
        code_challenge: str,
        code_challenge_method: str,
        scope: str,
    ) -> str:
        code = "ahcode_" + secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._load_locked()
            codes = dict(self._data.get("authCodes") or {})
            expired = [k for k, v in codes.items() if now > v["exp"]]
            for k in expired:
                codes.pop(k, None)
            while len(codes) >= MAX_CODES:
                codes.pop(next(iter(codes)), None)
            codes[code] = {
                "clientId": client_id,
                "redirectUri": redirect_uri,
                "mcpToken": mcp_token,
                "codeChallenge": code_challenge,
                "codeChallengeMethod": code_challenge_method or "plain",
                "scope": scope,
                "exp": now + CODE_TTL_SEC,
            }
            self._data["authCodes"] = codes
            self._save_locked()
        return code

    def exchange_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            self._load_locked()
            codes = dict(self._data.get("authCodes") or {})
            rec = codes.get(str(code or "").strip())
            if not rec or time.time() > rec["exp"]:
                return None, "Invalid or expired authorization code"
            if not hmac.compare_digest(rec["clientId"], client_id):
                return None, "client_id mismatch"
            if rec["redirectUri"] != redirect_uri:
                return None, "redirect_uri mismatch"
            if not _pkce_verify(code_verifier, rec["codeChallenge"], rec["codeChallengeMethod"]):
                return None, "Invalid PKCE code_verifier"

            codes.pop(str(code or "").strip(), None)
            self._data["authCodes"] = codes
            rt = "ahmcp_rt_" + secrets.token_urlsafe(24)
            rts = dict(self._data.get("refreshTokens") or {})
            while len(rts) >= MAX_REFRESH:
                rts.pop(next(iter(rts)), None)
            rts[rt] = {
                "clientId": client_id,
                "mcpToken": rec["mcpToken"],
                "scope": rec["scope"],
                "createdAt": int(time.time()),
            }
            self._data["refreshTokens"] = rts
            self._save_locked()
            return {
                "access_token": rec["mcpToken"],
                "token_type": "Bearer",
                "expires_in": ACCESS_TTL_SEC,
                "refresh_token": rt,
                "scope": rec["scope"] or "mcp:read mcp:write",
            }, ""

    def exchange_refresh(self, *, refresh_token: str, client_id: str) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            self._load_locked()
            rts = dict(self._data.get("refreshTokens") or {})
            rec = rts.get(str(refresh_token or "").strip())
            if not isinstance(rec, dict):
                return None, "Invalid refresh_token"
            if client_id and not hmac.compare_digest(str(rec.get("clientId") or ""), client_id):
                return None, "client_id mismatch"
            return {
                "access_token": str(rec.get("mcpToken") or ""),
                "token_type": "Bearer",
                "expires_in": ACCESS_TTL_SEC,
                "refresh_token": refresh_token,
                "scope": str(rec.get("scope") or "mcp:read mcp:write"),
            }, ""


def get_store(board) -> OAuthStore:
    board_dir = getattr(board, "dir", None)
    if not board_dir:
        raise ValueError("board has no dir attribute")
    key = str(Path(board_dir).resolve())
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = OAuthStore(key)
            _STORES[key] = store
        return store


def _render_authorize_page(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    error_msg: str = "",
) -> bytes:
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AllHarness MCP 授权确认</title>
<style>
  body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:16px}}
  .card{{width:100%;max-width:460px;background:#1e293b;border:1px solid #334155;border-radius:14px;padding:22px;box-shadow:0 20px 50px rgba(0,0,0,.45)}}
  h1{{margin:0 0 8px;font-size:18px;color:#f8fafc}}
  p{{margin:0 0 14px;font-size:13px;line-height:1.5;color:#94a3b8}}
  .meta{{background:#0f172a;border:1px solid #334155;border-radius:10px;padding:10px 12px;font-size:12px;margin-bottom:14px;word-break:break-all}}
  .meta div{{margin:4px 0}}
  label{{display:block;font-size:12px;font-weight:600;margin-bottom:6px;color:#cbd5e1}}
  input[type=password],input[type=text]{{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:9px;border:1px solid #475569;background:#0f172a;color:#f8fafc;font-family:monospace;font-size:13px}}
  .btn{{width:100%;margin-top:14px;padding:11px;border:0;border-radius:9px;background:#3b82f6;color:#fff;font-weight:600;font-size:14px;cursor:pointer}}
  .btn:hover{{background:#2563eb}}
  .err{{background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.45);color:#fca5a5;padding:9px 12px;border-radius:8px;font-size:12.5px;margin-bottom:12px}}
</style>
</head>
<body>
<div class="card">
  <h1>AllHarness MCP 授权</h1>
  <p>外部应用正在请求连接你的本地 MCP 网关。请输入你在本地 Cockpit「MCP 服务」中生成的访问密钥（<code>ahmcp_...</code>）以确认授权；该连接的权限与可操作项目将严格受限于此密钥。</p>
  <div class="meta">
    <div><strong>Client ID:</strong> {html.escape(client_id)}</div>
    <div><strong>Redirect URI:</strong> {html.escape(redirect_uri)}</div>
    <div><strong>Scope:</strong> {html.escape(scope or 'mcp:read mcp:write')}</div>
  </div>
  {err_html}
  <form method="post" action="/_board/mcp/oauth/authorize">
    <input type="hidden" name="client_id" value="{html.escape(client_id)}">
    <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
    <input type="hidden" name="state" value="{html.escape(state)}">
    <input type="hidden" name="scope" value="{html.escape(scope)}">
    <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
    <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}">
    <label for="mcp_token">MCP 访问密钥 (ahmcp_...)</label>
    <input id="mcp_token" name="mcp_token" type="password" placeholder="粘贴你在 Cockpit 生成的 ahmcp_ 密钥" required autofocus>
    <button class="btn" type="submit">确认授权并返回应用</button>
  </form>
</div>
</body>
</html>"""
    return page.encode("utf-8")


def _json_res(status: int, obj: Any, extra_headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    hdrs = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Length": str(len(raw)),
    }
    if extra_headers:
        hdrs.update(extra_headers)
    return status, hdrs, raw


def handle_route(
    *,
    method: str,
    route: str,
    query: dict,
    headers,
    body: bytes,
    is_local: bool,
    board,
    cors_headers: dict[str, str],
    peer_ip: str = "",
) -> tuple[int, dict[str, str], bytes] | None:
    """Handle OAuth 2.1 Discovery, Authorize, Register, and Token routes."""
    settings = mcp_settings.get_store(board).get() if (board is not None and getattr(board, "dir", None)) else {}
    origin = resolve_base_origin(headers, settings)

    if route in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/_board/mcp",
        "/_board/mcp/.well-known/oauth-protected-resource",
        "/_board/mcp/oauth-protected-resource",
    ) and method in ("GET", "HEAD"):
        return _json_res(200, {
            "resource": f"{origin}/_board/mcp",
            "authorization_servers": [f"{origin}/_board/mcp"],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp:read", "mcp:write"],
            "mcp_protocol_versions": ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"],
        }, cors_headers)

    if route in (
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-authorization-server/_board/mcp",
        "/.well-known/openid-configuration",
        "/.well-known/openid-configuration/_board/mcp",
        "/_board/mcp/.well-known/oauth-authorization-server",
        "/_board/mcp/.well-known/openid-configuration",
    ) and method in ("GET", "HEAD"):
        issuer_val = f"{origin}/_board/mcp" if "_board/mcp" in route else origin
        return _json_res(200, {
            "issuer": issuer_val,
            "authorization_endpoint": f"{origin}/_board/mcp/oauth/authorize",
            "token_endpoint": f"{origin}/_board/mcp/oauth/token",
            "registration_endpoint": f"{origin}/_board/mcp/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256", "plain"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic", "none"],
            "scopes_supported": ["mcp:read", "mcp:write"],
        }, cors_headers)

    if route == "/_board/mcp/oauth/register" and method == "POST":
        if not settings.get("enabled", True):
            return _json_res(503, {"error": "server_disabled"}, cors_headers)
        try:
            req = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            req = {}
        try:
            reg = get_store(board).register_dynamic_client(req if isinstance(req, dict) else {})
        except ValueError as exc:
            return _json_res(400, {"error": "invalid_client_metadata", "error_description": str(exc)}, cors_headers)
        return _json_res(201, reg, cors_headers)

    if route == "/_board/mcp/oauth/authorize":
        if not settings.get("enabled", True):
            return _json_res(503, {"error": "server_disabled", "error_description": "MCP 服务已暂停"}, cors_headers)
        store = get_store(board)
        if method == "GET":
            cid = str((query.get("client_id") or [""])[0] or "").strip()
            ruri = str((query.get("redirect_uri") or [""])[0] or "").strip()
            state = str((query.get("state") or [""])[0] or "").strip()
            scope = str((query.get("scope") or [""])[0] or "").strip()
            cc = str((query.get("code_challenge") or [""])[0] or "").strip()
            ccm = str((query.get("code_challenge_method") or ["plain"])[0] or "plain").strip()
            if not store.validate_client(cid, require_secret=False):
                return _json_res(400, {"error": "invalid_client", "error_description": "未知的客户端 ID"}, cors_headers)
            if not store.redirect_uri_allowed(cid, ruri):
                return _json_res(400, {"error": "invalid_request", "error_description": "非法的 redirect_uri"}, cors_headers)
            html_bytes = _render_authorize_page(
                client_id=cid, redirect_uri=ruri, state=state, scope=scope,
                code_challenge=cc, code_challenge_method=ccm,
            )
            return 200, {
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": AUTHORIZE_CSP,
                "Content-Length": str(len(html_bytes)),
            }, html_bytes

        if method == "POST":
            form = _parse_form_or_json(body, _header(headers, "Content-Type"))
            cid = form.get("client_id", "").strip()
            ruri = form.get("redirect_uri", "").strip()
            state = form.get("state", "").strip()
            scope = form.get("scope", "").strip()
            cc = form.get("code_challenge", "").strip()
            ccm = form.get("code_challenge_method", "plain").strip()
            mcp_tok = form.get("mcp_token", "").strip()

            if not store.validate_client(cid, require_secret=False) or not store.redirect_uri_allowed(cid, ruri):
                return _json_res(400, {"error": "invalid_request"}, cors_headers)

            rec = mcp_tokens.get_store(board).match(mcp_tok)
            err = ""
            if rec is None:
                err = "密钥无效或已过期，请检查从 Cockpit 复制的 ahmcp_ 密钥。"
            elif not is_local and not settings.get("allowRemote"):
                err = "网关未开启「允许远程访问」，请先在本地 Cockpit 开启。"
            elif not is_local and not rec.get("allowRemote"):
                err = "该密钥未勾选「允许远程」，请生成勾选允许远程的密钥。"

            if err:
                html_bytes = _render_authorize_page(
                    client_id=cid, redirect_uri=ruri, state=state, scope=scope,
                    code_challenge=cc, code_challenge_method=ccm, error_msg=err,
                )
                return 403, {
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": AUTHORIZE_CSP,
                    "Content-Length": str(len(html_bytes)),
                }, html_bytes

            code = store.create_code(
                client_id=cid, redirect_uri=ruri, mcp_token=mcp_tok,
                code_challenge=cc, code_challenge_method=ccm, scope=scope,
            )
            try:
                from . import mcp_http
                cip, corg, chost = mcp_http._client_net_info(headers, peer_ip)
                mcp_settings.get_store(board).record_audit({
                    "tool": "oauth_authorize",
                    "project": "",
                    "path": ruri[:120],
                    "action": "oauth",
                    "tokenLabel": rec.get("label") or "",
                    "tokenPrefix": rec.get("prefix") or "",
                    "role": rec.get("role") or "",
                    "isLocal": is_local,
                    "clientIp": cip,
                    "clientOrigin": corg,
                    "clientHost": chost,
                    "ok": True,
                    "detail": f"issued code ccm={ccm} has_cc={bool(cc)}",
                })
            except Exception:
                pass
            loc = _append_query(ruri, {"code": code, "state": state})
            return 302, {"Location": loc, "Cache-Control": "no-store", "Content-Length": "0"}, b""

    if route == "/_board/mcp/oauth/token" and method == "POST":
        if not settings.get("enabled", True):
            return _json_res(503, {"error": "server_disabled"}, cors_headers)
        form = _parse_form_or_json(body, _header(headers, "Content-Type"))
        b_cid, b_csec = _basic_client_creds(headers)
        cid = form.get("client_id", "").strip() or b_cid
        csec = form.get("client_secret", "").strip() or b_csec
        grant = form.get("grant_type", "").strip()

        def _audit_tok(ok_flag: bool, detail_msg: str) -> None:
            try:
                from . import mcp_http
                cip, corg, chost = mcp_http._client_net_info(headers, peer_ip)
                mcp_settings.get_store(board).record_audit({
                    "tool": "oauth_token",
                    "project": "",
                    "path": grant or "unknown",
                    "action": "oauth",
                    "tokenLabel": cid[:24],
                    "tokenPrefix": "basic" if b_cid else "post",
                    "role": "",
                    "isLocal": is_local,
                    "clientIp": cip,
                    "clientOrigin": corg,
                    "clientHost": chost,
                    "ok": ok_flag,
                    "detail": detail_msg,
                })
            except Exception:
                pass

        store = get_store(board)
        if not store.validate_client(cid, csec, require_secret=bool(csec or b_csec)):
            _audit_tok(False, f"invalid_client has_sec={bool(csec)} has_basic={bool(b_cid)}")
            return _json_res(401, {"error": "invalid_client"}, cors_headers)

        if grant == "authorization_code":
            token_res, err = store.exchange_code(
                code=form.get("code", ""),
                client_id=cid,
                redirect_uri=form.get("redirect_uri", ""),
                code_verifier=form.get("code_verifier", ""),
            )
            if token_res is None:
                _audit_tok(False, f"invalid_grant: {err}")
                return _json_res(400, {"error": "invalid_grant", "error_description": err}, cors_headers)
            _audit_tok(True, "issued access_token")
            return _json_res(200, token_res, cors_headers)

        if grant == "refresh_token":
            token_res, err = store.exchange_refresh(
                refresh_token=form.get("refresh_token", ""),
                client_id=cid,
            )
            if token_res is None:
                _audit_tok(False, f"invalid_refresh: {err}")
                return _json_res(400, {"error": "invalid_grant", "error_description": err}, cors_headers)
            tok_rec = mcp_tokens.get_store(board).match(str(token_res.get("access_token") or ""))
            if tok_rec is None:
                _audit_tok(False, "invalid_refresh: delegated mcp token revoked")
                return _json_res(400, {"error": "invalid_grant", "error_description": "关联的 MCP 密钥已吊销或过期"}, cors_headers)
            if not is_local and (not settings.get("allowRemote") or not tok_rec.get("allowRemote")):
                _audit_tok(False, "invalid_refresh: remote access disabled")
                return _json_res(400, {"error": "invalid_grant", "error_description": "远程访问权限已关闭"}, cors_headers)
            _audit_tok(True, "refreshed access_token")
            return _json_res(200, token_res, cors_headers)

        _audit_tok(False, f"unsupported_grant_type={grant}")
        return _json_res(400, {"error": "unsupported_grant_type"}, cors_headers)

    return None
