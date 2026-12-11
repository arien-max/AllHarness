"""Optional extension registry and core/full profile gating for AllHarness.

AllHarness keeps its narrow collaboration core (scope claims, exclusive locks,
evidence ledger, 3-stage review workflow, context packing, execution recovery,
hooks, worktrees, snapshots/PR bridge, and MCP) decoupled from heavier optional
subsystems (`collaboration`, `kb`, `research`).

Profile & environment resolution:
- ``ALLHARNESS_PROFILE=core`` runs only the narrow core (zero optional extensions
  unless explicitly listed in ``ALLHARNESS_EXTENSIONS``).
- ``ALLHARNESS_PROFILE=full`` (default for backward compatibility) enables all
  installed extensions.
- CLI flags ``--profile`` / ``--extensions`` on ``server.py`` override env vars
  via :func:`configure`.
"""
from __future__ import annotations

import os
from typing import Any

EXTENSION_REGISTRY: dict[str, dict[str, Any]] = {
    "collaboration": {
        "title": "Multi-Agent Room & Debate",
        "description": "Multi-agent roundtable rooms, avatar personas, memory compaction, and pause/resume rooms.",
        "modules": [
            "collaboration.py",
            "collaboration_api.py",
            "collaboration_avatars.py",
            "collaboration_compaction.py",
            "collaboration_context.py",
            "collaboration_docs.py",
            "collaboration_exec.py",
            "collaboration_lease.py",
            "collaboration_memory.py",
            "collaboration_store.py",
            "collaboration_supernova.py",
            "collaboration_supernova_memory.py",
            "collaboration_supernova_correction.py",
            "collaboration_supernova_scheduler.py",
            "collaboration_capability_index.py",
        ],
        "cockpitAssets": [
            "collaboration.css",
            "collaboration.js",
            "collaboration-avatars.css",
            "collaboration-avatars.js",
            "collaboration-context.css",
            "collaboration-context.js",
            "collaboration-compaction.js",
            "collaboration-web.js",
            "collaboration-live.js",
            "collaboration-supernova.css",
            "collaboration-supernova.js",
        ],
        "routes": ["/_board/api/collaboration", "/_board/api/collaboration/*"],
    },
    "kb": {
        "title": "Knowledge Base & Wiki Curator",
        "description": "Repository wiki indexing, KB curator scheduler, and architecture visualizer.",
        "modules": [
            "kb_api.py",
            "kb_mcp.py",
            "kb_arch_viz.py",
            "kb_curator.py",
            "kb_engine.py",
            "kb_evolve.py",
            "kb_store.py",
            "kb_wiki.py",
        ],
        "cockpitAssets": [
            "kb-hub.css",
            "kb-hub.js",
            "kb-notebook.css",
            "kb-notebook.js",
        ],
        "routes": ["/_board/api/kb", "/_board/api/kb/*"],
    },
    "research": {
        "title": "Autonomous Research & Quant Guardrails",
        "description": "Dual-loop research engine, sandbox runner, and domain-specific quant backtest guardrails.",
        "modules": [
            "research_debate.py",
            "research_engine.py",
            "research_guardrails.py",
            "research_quant_data.py",
            "research_sandbox.py",
            "research_store.py",
            "research_web.py",
        ],
        "cockpitAssets": [
            "research-cockpit.css",
            "research-cockpit.js",
        ],
        "routes": ["/_board/api/collaboration/research/*"],
    },
}

_OVERRIDE_PROFILE: str = ""
_OVERRIDE_EXTENSIONS: str | None = None
_KILL_LIST: set[str] = set()


def set_kill_list(names_csv: str | list[str] | set[str] | None) -> set[str]:
    """Configure synchronous fail-closed kill-list (Orca plugin-activation-policy pattern)."""
    global _KILL_LIST
    if names_csv is None:
        _KILL_LIST = set()
    elif isinstance(names_csv, str):
        _KILL_LIST = {p.strip().lower() for p in names_csv.split(",") if p.strip()}
    else:
        _KILL_LIST = {str(p or "").strip().lower() for p in names_csv if str(p or "").strip()}
    return set(_KILL_LIST)


def active_kill_list() -> set[str]:
    raw_env = os.environ.get("ALLHARNESS_KILL_LIST", "")
    env_set = {p.strip().lower() for p in raw_env.split(",") if p.strip()}
    return set(_KILL_LIST) | env_set


def is_killed(name: str) -> bool:
    return str(name or "").strip().lower() in active_kill_list()


def configure(*, profile: str = "", extensions_csv: str | None = None) -> dict[str, Any]:
    """Set process-level profile/extension overrides (typically from CLI flags)."""
    global _OVERRIDE_PROFILE, _OVERRIDE_EXTENSIONS
    prof = str(profile or "").strip().lower()
    if prof and prof not in ("core", "full"):
        raise ValueError(f"Unsupported profile '{profile}'; expected 'core' or 'full'")
    _OVERRIDE_PROFILE = prof
    _OVERRIDE_EXTENSIONS = None if extensions_csv is None else str(extensions_csv).strip()
    return describe()


def active_profile() -> str:
    """Return active profile ('core' or 'full'). Defaults to 'full'."""
    raw = (_OVERRIDE_PROFILE or os.environ.get("ALLHARNESS_PROFILE", "") or "full").strip().lower()
    return "core" if raw == "core" else "full"


def enabled_extensions() -> set[str]:
    """Resolve currently enabled extension names."""
    profile = active_profile()
    csv_raw = (
        _OVERRIDE_EXTENSIONS
        if _OVERRIDE_EXTENSIONS is not None
        else os.environ.get("ALLHARNESS_EXTENSIONS", "")
    )
    explicit = {
        part.strip().lower()
        for part in str(csv_raw or "").split(",")
        if part.strip()
    }
    if profile == "core":
        enabled = {name for name in explicit if name in EXTENSION_REGISTRY}
    else:
        enabled = set(EXTENSION_REGISTRY.keys())
        if explicit:
            # Explicit list when profile=full still keeps known extensions active unless prefixed with '-'.
            for item in explicit:
                if item.startswith("-") and item[1:] in enabled:
                    enabled.discard(item[1:])
    # `research` rides on `collaboration` API dispatch unless explicitly enabled standalone.
    if "research" in enabled and profile == "core" and "collaboration" not in enabled:
        enabled.add("collaboration")
    killed = active_kill_list()
    if killed:
        enabled = {name for name in enabled if name not in killed}
    return enabled


def is_enabled(name: str) -> bool:
    """Return True if the named optional extension is active and not on kill-list."""
    key = str(name or "").strip().lower()
    if is_killed(key):
        return False
    return key in enabled_extensions()


def disabled_extensions() -> list[str]:
    """Return sorted list of disabled extension names."""
    enabled = enabled_extensions()
    return sorted(k for k in EXTENSION_REGISTRY if k not in enabled)


def describe() -> dict[str, Any]:
    """Return machine-readable extension & profile status."""
    enabled = sorted(enabled_extensions())
    disabled = disabled_extensions()
    return {
        "ok": True,
        "profile": active_profile(),
        "enabled": enabled,
        "disabled": disabled,
        "killed": sorted(active_kill_list()),
        "extensions": {
            key: {
                "enabled": key in enabled,
                "title": meta["title"],
                "description": meta["description"],
                "routes": list(meta["routes"]),
            }
            for key, meta in EXTENSION_REGISTRY.items()
        },
    }


def disabled_response(name: str) -> tuple[int, dict[str, Any]]:
    """Standard 501 payload when an optional extension is disabled in core profile or kill-listed."""
    killed = is_killed(name)
    if killed:
        return 501, {
            "ok": False,
            "code": "extension_killed",
            "extension": name,
            "profile": active_profile(),
            "error": f"Extension '{name}' is blocked by synchronous kill-list.",
            "hint": "Remove it from ALLHARNESS_KILL_LIST or POST /_board/api/extensions/kill to re-enable.",
        }
    return 501, {
        "ok": False,
        "code": "extension_disabled",
        "extension": name,
        "profile": active_profile(),
        "error": f"Extension '{name}' is disabled in '{active_profile()}' profile.",
        "hint": f"Start with ALLHARNESS_PROFILE=full or ALLHARNESS_EXTENSIONS={name} (or --profile full) to enable it.",
    }


def dispatch_kill_route(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    import json as _json
    if route == "/_board/api/extensions/kill" and method == "POST":
        if not (is_local and auth.get("role") == "operator"):
            err = _json.dumps({"ok": False, "error": "local operator required"}).encode("utf-8")
            return 403, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err
        try:
            data = _json.loads(body or b"{}") if body else {}
        except Exception:
            err = _json.dumps({"ok": False, "error": "invalid JSON"}).encode("utf-8")
            return 400, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err
        set_kill_list(data.get("killList") if isinstance(data, dict) else None)
        out = _json.dumps(describe(), ensure_ascii=False).encode("utf-8")
        return 200, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(out))}, out
    return None


def excluded_modules_for_core() -> list[str]:
    """Return Python module filenames excluded when packaging the slim core distribution."""
    mods: list[str] = []
    for meta in EXTENSION_REGISTRY.values():
        mods.extend(meta["modules"])
    return sorted(set(mods))


def excluded_cockpit_assets_for_core() -> list[str]:
    """Return cockpit CSS/JS filenames excluded when packaging the slim core distribution."""
    assets: list[str] = []
    for meta in EXTENSION_REGISTRY.values():
        assets.extend(meta["cockpitAssets"])
    return sorted(set(assets))
