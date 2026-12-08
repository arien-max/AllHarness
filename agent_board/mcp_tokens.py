"""Scoped MCP bearer token store for AllHarness Gateway.

Tokens are stored as SHA-256 hashes in ``<board_dir>/mcp-tokens.json`` with
private file permissions via ``security.write_private_text``. Plaintext
tokens (prefixed with ``ahmcp_``) are returned only once at creation time.
Legacy pre-release ``sbmcp_`` tokens remain accepted when already stored.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path

from . import security

MAX_TOKENS = 50
MAX_LABEL_LEN = 60
VALID_ROLES = ("operator", "viewer")
TOUCH_FLUSH_INTERVAL_SEC = 60.0

_STORES_LOCK = threading.Lock()
_STORES: dict[str, "TokenStore"] = {}


def _hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _norm_projects(projects) -> list[str]:
    if not projects:
        return []
    if isinstance(projects, str):
        items = [p.strip() for p in projects.replace(",", "\n").splitlines() if p.strip()]
    elif isinstance(projects, list):
        items = [str(p or "").strip() for p in projects if str(p or "").strip()]
    else:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for p in items:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out[:30]


def _is_expired(expires_at: str) -> bool:
    val = str(expires_at or "").strip()
    if not val:
        return False
    try:
        ts = time.mktime(time.strptime(val[:19], "%Y-%m-%dT%H:%M:%S"))
        return time.time() > ts
    except Exception:
        return False


def _public_record(rec: dict) -> dict:
    return {
        "id": str(rec.get("id") or ""),
        "label": str(rec.get("label") or ""),
        "role": str(rec.get("role") or "viewer"),
        "prefix": str(rec.get("prefix") or ""),
        "projects": _norm_projects(rec.get("projects")),
        "allowRemote": bool(rec.get("allowRemote", False)),
        "allowHostControl": bool(rec.get("allowHostControl", False)),
        "expiresAt": str(rec.get("expiresAt") or ""),
        "createdAt": str(rec.get("createdAt") or ""),
        "lastUsedAt": str(rec.get("lastUsedAt") or ""),
        "uses": int(rec.get("uses") or 0),
    }


class TokenStore:
    """Thread-safe, mtime-cached MCP token store."""

    def __init__(self, board_dir: Path | str):
        self.dir = Path(board_dir)
        self.path = self.dir / "mcp-tokens.json"
        self._lock = threading.Lock()
        self._mtime_ns: int = -1
        self._tokens: list[dict] = []
        self._last_flush_by_id: dict[str, float] = {}

    def _stat_mtime_ns(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return -1

    def _load_locked(self) -> None:
        mtime = self._stat_mtime_ns()
        if mtime == self._mtime_ns and self._tokens is not None:
            return
        if mtime < 0:
            self._tokens = []
            self._mtime_ns = -1
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
            rows = data.get("tokens") if isinstance(data, dict) else None
            if isinstance(rows, list):
                self._tokens = [dict(r) for r in rows if isinstance(r, dict)]
            else:
                self._tokens = []
        except Exception:
            self._tokens = []
        self._mtime_ns = mtime

    def _save_locked(self) -> None:
        payload = json.dumps({"tokens": self._tokens}, ensure_ascii=False, indent=2) + "\n"
        security.write_private_text(self.path, payload, encoding="utf-8")
        self._mtime_ns = self._stat_mtime_ns()

    def create(
        self,
        label: str,
        role: str = "viewer",
        *,
        projects=None,
        allow_remote: bool | None = None,
        allow_host_control: bool | None = None,
        expires_days: int = 0,
    ) -> tuple[dict, str]:
        role_norm = str(role or "").strip().lower()
        if role_norm not in VALID_ROLES:
            raise ValueError(f"role must be one of {VALID_ROLES}")
        clean_label = str(label or "").strip()[:MAX_LABEL_LEN] or f"mcp-{role_norm}"
        proj_list = _norm_projects(projects)
        remote_flag = (role_norm == "viewer") if allow_remote is None else bool(allow_remote)
        host_flag = bool(allow_host_control) if (allow_host_control is not None and role_norm == "operator") else False
        days = max(0, min(int(expires_days or 0), 3650))
        expires_at = (
            time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + days * 86400))
            if days > 0
            else ""
        )
        plaintext = "ahmcp_" + secrets.token_urlsafe(32)
        digest = _hash_token(plaintext)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            self._load_locked()
            if len(self._tokens) >= MAX_TOKENS:
                raise ValueError(f"Maximum {MAX_TOKENS} MCP tokens reached; revoke unused tokens first.")
            tid = secrets.token_hex(8)
            while any(r.get("id") == tid for r in self._tokens):
                tid = secrets.token_hex(8)
            record = {
                "id": tid,
                "label": clean_label,
                "role": role_norm,
                "projects": proj_list,
                "allowRemote": remote_flag,
                "allowHostControl": host_flag,
                "expiresAt": expires_at,
                "hash": digest,
                "prefix": plaintext[:12],
                "createdAt": now_iso,
                "lastUsedAt": "",
                "uses": 0,
            }
            self._tokens.append(record)
            self._save_locked()
            return _public_record(record), plaintext

    def revoke(self, token_id: str) -> bool:
        tid = str(token_id or "").strip()
        if not tid:
            return False
        with self._lock:
            self._load_locked()
            before = len(self._tokens)
            self._tokens = [r for r in self._tokens if str(r.get("id") or "") != tid]
            if len(self._tokens) == before:
                return False
            self._last_flush_by_id.pop(tid, None)
            self._save_locked()
            return True

    def update(
        self,
        token_id: str,
        *,
        label: str | None = None,
        role: str | None = None,
        projects=None,
        allow_remote: bool | None = None,
        allow_host_control: bool | None = None,
    ) -> dict | None:
        tid = str(token_id or "").strip()
        if not tid:
            return None
        with self._lock:
            self._load_locked()
            target: dict | None = None
            for rec in self._tokens:
                if str(rec.get("id") or "") == tid:
                    target = rec
                    break
            if target is None:
                return None
            if label is not None:
                clean = str(label or "").strip()[:MAX_LABEL_LEN]
                if clean:
                    target["label"] = clean
            if role is not None:
                role_norm = str(role or "").strip().lower()
                if role_norm not in VALID_ROLES:
                    raise ValueError(f"role must be one of {VALID_ROLES}")
                target["role"] = role_norm
            if projects is not None:
                target["projects"] = _norm_projects(projects)
            if allow_remote is not None:
                target["allowRemote"] = bool(allow_remote)
            if allow_host_control is not None:
                target["allowHostControl"] = bool(allow_host_control) if target.get("role") == "operator" else False
            elif target.get("role") != "operator":
                target["allowHostControl"] = False
            self._save_locked()
            return _public_record(target)

    def list(self) -> list[dict]:
        with self._lock:
            self._load_locked()
            return [_public_record(r) for r in self._tokens]

    def match(self, token: str) -> dict | None:
        if not isinstance(token, str) or not token.startswith(("ahmcp_", "sbmcp_")):
            return None
        candidate_hash = _hash_token(token)
        now = time.monotonic()
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            self._load_locked()
            matched: dict | None = None
            for rec in self._tokens:
                stored_hash = str(rec.get("hash") or "")
                if stored_hash and hmac.compare_digest(candidate_hash, stored_hash):
                    matched = rec
                    break
            if matched is None:
                return None
            if _is_expired(str(matched.get("expiresAt") or "")):
                return None
            matched["uses"] = int(matched.get("uses") or 0) + 1
            matched["lastUsedAt"] = now_iso
            tid = str(matched.get("id") or "")
            last_flush = self._last_flush_by_id.get(tid, 0.0)
            if now - last_flush >= TOUCH_FLUSH_INTERVAL_SEC:
                try:
                    self._save_locked()
                    self._last_flush_by_id[tid] = now
                except OSError:
                    pass
            return _public_record(matched)


def get_store(board) -> TokenStore:
    """Return a cached TokenStore singleton keyed by resolved board.dir."""
    board_dir = getattr(board, "dir", None)
    if not board_dir:
        raise ValueError("board has no dir attribute")
    key = str(Path(board_dir).resolve())
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = TokenStore(key)
            _STORES[key] = store
        return store
