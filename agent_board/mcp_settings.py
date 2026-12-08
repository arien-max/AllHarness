"""Persistent MCP gateway settings, project permissions, and audit log.

Stored privately under ``<board_dir>/mcp-config.json`` and
``<board_dir>/mcp-audit.jsonl``.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import mcp_audit, security

MAX_AUDIT_READ = 120
MAX_AUDIT_LINES = 2000
MAX_ORIGINS = 30
MAX_CUSTOM_INSTRUCTIONS_CHARS = 4000

DEFAULT_ALLOWED_ORIGINS = [
    "https://gemini.google.com",
    "https://aistudio.google.com",
]

_STORES_LOCK = threading.Lock()
_STORES: dict[str, "SettingsStore"] = {}


def _clean_origin(raw: str) -> str:
    val = str(raw or "").strip().rstrip("/")
    if not val:
        return ""
    if val == "*":
        return "*"
    try:
        parsed = urlsplit(val)
    except Exception:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _clean_public_url(raw: str) -> str:
    val = str(raw or "").strip().rstrip("/")
    if not val:
        return ""
    try:
        parsed = urlsplit(val)
    except Exception:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc}"


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(num, hi))


def _clean_custom_instructions(raw: Any) -> str:
    if raw is None:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_CUSTOM_INSTRUCTIONS_CHARS:
        text = text[:MAX_CUSTOM_INSTRUCTIONS_CHARS].rstrip()
    return text


def _default_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "allowRemote": True,
        "allowRemoteWrite": False,
        "allowQueryToken": False,
        "isolationMode": "smart",
        "rateLimitRpm": 1200,
        "authFailLimitPerMin": 30,
        "allowedOrigins": list(DEFAULT_ALLOWED_ORIGINS),
        "publicBaseUrl": "",
        "autoInstructions": True,
        "customInstructions": "",
        "allowLocalCdpCapture": False,
        "allowHostControl": False,
        "inlineImageMaxBytes": 220 * 1024,
        "projects": {},
    }


def _normalize_config(raw: Any) -> dict[str, Any]:
    cfg = _default_config()
    if not isinstance(raw, dict):
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = bool(raw["enabled"])
    if "allowRemote" in raw:
        cfg["allowRemote"] = bool(raw["allowRemote"])
    if "allowRemoteWrite" in raw:
        cfg["allowRemoteWrite"] = bool(raw["allowRemoteWrite"])
    if "allowQueryToken" in raw:
        cfg["allowQueryToken"] = bool(raw["allowQueryToken"])
    if "isolationMode" in raw:
        iso = str(raw.get("isolationMode") or "smart").strip().lower()
        cfg["isolationMode"] = iso if iso in ("smart", "always", "direct") else "smart"
    if "rateLimitRpm" in raw:
        cfg["rateLimitRpm"] = _clamp_int(raw.get("rateLimitRpm"), 1200, 0, 30000)
    if "authFailLimitPerMin" in raw:
        cfg["authFailLimitPerMin"] = _clamp_int(raw.get("authFailLimitPerMin"), 30, 0, 600)
    if "publicBaseUrl" in raw:
        cfg["publicBaseUrl"] = _clean_public_url(raw.get("publicBaseUrl") or "")
    if "autoInstructions" in raw:
        cfg["autoInstructions"] = bool(raw["autoInstructions"])
    if "allowLocalCdpCapture" in raw:
        cfg["allowLocalCdpCapture"] = bool(raw["allowLocalCdpCapture"])
    if "allowHostControl" in raw:
        cfg["allowHostControl"] = bool(raw["allowHostControl"])
    if "inlineImageMaxBytes" in raw:
        cfg["inlineImageMaxBytes"] = _clamp_int(raw.get("inlineImageMaxBytes"), 220 * 1024, 0, 1024 * 1024)
    if "customInstructions" in raw:
        cfg["customInstructions"] = _clean_custom_instructions(raw.get("customInstructions"))

    origins_raw = raw.get("allowedOrigins")
    if isinstance(origins_raw, list):
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in origins_raw:
            norm = _clean_origin(str(item or ""))
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
            if len(cleaned) >= MAX_ORIGINS:
                break
        cfg["allowedOrigins"] = cleaned

    proj_raw = raw.get("projects")
    if isinstance(proj_raw, dict):
        projs: dict[str, dict[str, Any]] = {}
        for k, v in proj_raw.items():
            key = str(k or "").strip()
            if not key or not isinstance(v, dict):
                continue
            projs[key] = {
                "enabled": bool(v.get("enabled", True)),
                "writable": bool(v.get("writable", False)),
                "updatedAt": str(v.get("updatedAt") or ""),
            }
        cfg["projects"] = projs
    return cfg


class SettingsStore:
    """Thread-safe, mtime-cached MCP settings & audit store."""

    def __init__(self, board_dir: Path | str):
        self.dir = Path(board_dir)
        self.path = self.dir / "mcp-config.json"
        self.audit_path = self.dir / "mcp-audit.jsonl"
        self._lock = threading.Lock()
        self._mtime_ns: int = -1
        self._data: dict[str, Any] = _default_config()
        self._audit_writes: int = 0

    def _stat_mtime_ns(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return -1

    def _load_locked(self) -> None:
        mtime = self._stat_mtime_ns()
        if mtime == self._mtime_ns:
            return
        if mtime < 0:
            self._data = _default_config()
            self._mtime_ns = -1
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._data = _normalize_config(raw)
        except Exception:
            self._data = _default_config()
        self._mtime_ns = mtime

    def _save_locked(self) -> None:
        payload = json.dumps(self._data, ensure_ascii=False, indent=2) + "\n"
        security.write_private_text(self.path, payload, encoding="utf-8")
        self._mtime_ns = self._stat_mtime_ns()

    def _clone_config(data: dict[str, Any]) -> dict[str, Any]:
        out = dict(data)
        if isinstance(data.get("allowedOrigins"), list):
            out["allowedOrigins"] = list(data["allowedOrigins"])
        if isinstance(data.get("projects"), dict):
            out["projects"] = {k: dict(v) for k, v in data["projects"].items()}
        return out

    def get(self) -> dict[str, Any]:
        with self._lock:
            self._load_locked()
            return SettingsStore._clone_config(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("settings patch must be an object")
        with self._lock:
            self._load_locked()
            merged = dict(self._data)
            for key in ("enabled", "allowRemote", "allowRemoteWrite", "allowQueryToken", "autoInstructions", "allowLocalCdpCapture", "allowHostControl"):
                if key in patch:
                    merged[key] = bool(patch[key])
            if "inlineImageMaxBytes" in patch:
                merged["inlineImageMaxBytes"] = _clamp_int(patch.get("inlineImageMaxBytes"), 220 * 1024, 0, 1024 * 1024)
            if "isolationMode" in patch:
                iso_val = str(patch.get("isolationMode") or "").strip().lower()
                if iso_val not in ("smart", "always", "direct"):
                    raise ValueError("isolationMode must be one of ('smart', 'always', 'direct')")
                merged["isolationMode"] = iso_val
            if "rateLimitRpm" in patch:
                merged["rateLimitRpm"] = _clamp_int(patch.get("rateLimitRpm"), 1200, 0, 30000)
            if "authFailLimitPerMin" in patch:
                merged["authFailLimitPerMin"] = _clamp_int(patch.get("authFailLimitPerMin"), 30, 0, 600)
            # Turning off remote access also turns off remote write for safety.
            if not merged.get("allowRemote"):
                merged["allowRemoteWrite"] = False
            if "publicBaseUrl" in patch:
                merged["publicBaseUrl"] = _clean_public_url(patch.get("publicBaseUrl") or "")
            if "customInstructions" in patch:
                merged["customInstructions"] = _clean_custom_instructions(patch.get("customInstructions"))
            if "allowedOrigins" in patch:
                raw_list = patch.get("allowedOrigins")
                if isinstance(raw_list, str):
                    raw_list = [s.strip() for s in raw_list.replace(",", "\n").splitlines() if s.strip()]
                if isinstance(raw_list, list):
                    merged["allowedOrigins"] = raw_list
            self._data = _normalize_config(merged)
            self._save_locked()
            return SettingsStore._clone_config(self._data)

    def set_project(
        self,
        project_key: str,
        *,
        enabled: bool | None = None,
        writable: bool | None = None,
    ) -> dict[str, Any]:
        key = str(project_key or "").strip()
        if not key:
            raise ValueError("project key is required")
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            self._load_locked()
            projs = dict(self._data.get("projects") or {})
            cur = dict(projs.get(key) or {"enabled": True, "writable": False})
            if enabled is not None:
                cur["enabled"] = bool(enabled)
            if writable is not None:
                cur["writable"] = bool(writable)
            if not cur["enabled"]:
                cur["writable"] = False
            cur["updatedAt"] = now_iso
            projs[key] = cur
            self._data["projects"] = projs
            self._save_locked()
            return dict(cur)

    def project_policy(self, project_key: str) -> dict[str, Any]:
        key = str(project_key or "").strip()
        with self._lock:
            self._load_locked()
            projs = self._data.get("projects") or {}
            if key in projs:
                return dict(projs[key])
            # Default: registered projects are readable unless explicitly disabled,
            # but file writes require explicit opt-in in Project Permissions.
            return {"enabled": True, "writable": False, "updatedAt": ""}

    def record_audit(self, entry: dict[str, Any]) -> None:
        try:
            mcp_audit.get_store(self.dir).record_audit(entry)
        except Exception:
            pass

    def list_audit(self, limit: int = 80) -> list[dict[str, Any]]:
        try:
            return mcp_audit.get_store(self.dir).list_audit(limit)
        except Exception:
            return []

    def query_logs(self, **kwargs: Any) -> dict[str, Any]:
        return mcp_audit.get_store(self.dir).query_logs(**kwargs)

    def get_log_detail(self, *, log_id: int = 0, op_id: str = "") -> dict[str, Any] | None:
        return mcp_audit.get_store(self.dir).get_log_detail(log_id=log_id, op_id=op_id)

    def audit_total(self) -> int:
        try:
            return mcp_audit.get_store(self.dir).total_count()
        except Exception:
            return 0


def get_store(board) -> SettingsStore:
    board_dir = getattr(board, "dir", None)
    if not board_dir:
        raise ValueError("board has no dir attribute")
    key = str(Path(board_dir).resolve())
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = SettingsStore(key)
            _STORES[key] = store
        return store
