"""Unified version SSOT, canonical ALLHARNESS_* environment resolution, and config path compatibility.

AllHarness v0.4+ standardizes on `ALLHARNESS_*` environment variables and `.allharness/`
workspace metadata while preserving 100% zero-config backward compatibility with legacy
`SCOPEBATON_*` and host-integrated `FLOWOPS_*` settings.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading

VERSION = "0.4.0"

DEFAULT_STANDALONE_PORT = 8790
DEFAULT_STANDALONE_URL = f"http://127.0.0.1:{DEFAULT_STANDALONE_PORT}"
LEGACY_HOST_PORT = 8787
LEGACY_HOST_URL = f"http://127.0.0.1:{LEGACY_HOST_PORT}"

PROJECT_HEADER = "X-AllHarness-Project"
LEGACY_PROJECT_HEADER = "X-FlowOps-Project"
PROJECT_TOKEN_HEADER = "X-AllHarness-Project-Token"
LEGACY_PROJECT_TOKEN_HEADER = "X-FlowOps-Project-Token"
EDGE_HEADER = "X-AllHarness-Edge"
LEGACY_EDGE_HEADER = "X-FlowOps-Edge"
EDGE_TOKEN_ENV = "ALLHARNESS_EDGE_TOKEN"
LEGACY_EDGE_TOKEN_ENV = "FLOWOPS_EDGE_TOKEN"

SESSION_COOKIE = "allharness_board_session"
LEGACY_SESSION_COOKIE = "flowops_board_session"

CONFIG_DIR_NAME = ".allharness"
LEGACY_CONFIG_DIR_NAME = ".flowops"
RULE_MARKER_BEGIN = "<!-- ALLHARNESS-GATEWAY:BEGIN -->"
RULE_MARKER_END = "<!-- ALLHARNESS-GATEWAY:END -->"
LEGACY_RULE_MARKER_BEGIN = "<!-- FLOWOPS-GATEWAY:BEGIN -->"
LEGACY_RULE_MARKER_END = "<!-- FLOWOPS-GATEWAY:END -->"
SKILL_SLUG = "allharness-gateway"
LEGACY_SKILL_SLUG = "flowops-gateway"

_LEGACY_LOCK = threading.Lock()
_LEGACY_HITS: set[str] = set()


def record_legacy_env(name: str) -> None:
    with _LEGACY_LOCK:
        if len(_LEGACY_HITS) < 256:
            _LEGACY_HITS.add(name)


def legacy_env_hits() -> list[str]:
    with _LEGACY_LOCK:
        return sorted(_LEGACY_HITS)


def env_str(canonical: str, *legacy_aliases: str, default: str = "") -> str:
    """Read canonical `ALLHARNESS_*` env var first, falling back to legacy aliases."""
    val = os.environ.get(canonical)
    if val is not None and str(val).strip() != "":
        return str(val).strip()
    for alias in legacy_aliases:
        raw = os.environ.get(alias)
        if raw is not None and str(raw).strip() != "":
            record_legacy_env(alias)
            return str(raw).strip()
    return default


def env_float(canonical: str, *legacy_aliases: str, default: float = 0.0, minimum: float | None = None) -> float:
    raw = env_str(canonical, *legacy_aliases, default="")
    if not raw:
        res = float(default)
    else:
        try:
            res = float(raw)
        except (TypeError, ValueError):
            res = float(default)
    if minimum is not None and res < minimum:
        return float(minimum)
    return res


def env_int(canonical: str, *legacy_aliases: str, default: int = 0, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = env_str(canonical, *legacy_aliases, default="")
    if not raw:
        res = int(default)
    else:
        try:
            res = int(raw)
        except (TypeError, ValueError):
            res = int(default)
    if minimum is not None and res < minimum:
        res = int(minimum)
    if maximum is not None and res > maximum:
        res = int(maximum)
    return res


def env_bool(canonical: str, *legacy_aliases: str, default: bool = False) -> bool:
    raw = env_str(canonical, *legacy_aliases, default="")
    if not raw:
        return bool(default)
    low = raw.lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return bool(default)


def resolve_workspace_config_file(repo_root: str | Path, filename: str) -> Path:
    """Resolve `.allharness/<filename>` first, falling back to `.flowops/<filename>` if present."""
    root = Path(repo_root)
    primary = root / ".allharness" / filename
    if primary.exists():
        return primary
    legacy = root / ".flowops" / filename
    if legacy.exists():
        return legacy
    return primary
