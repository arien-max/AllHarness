"""Declarative project policy loader and cleanroom host-coupling scanner.

Replaces hardcoded host repository names, ports, and scripts with a layered
policy resolved from:
  1. Built-in generic defaults
  2. `<workspace>/.flowops/policy.json` (legacy compatibility)
  3. `<workspace>/.allharness/policy.json`
  4. Environment overrides (`ALLHARNESS_PROTECTED_PORTS`, `ALLHARNESS_VERIFY_PORTS`,
     `ALLHARNESS_DEPLOY_BYPASS_SCRIPTS`, `ALLHARNESS_DEFAULT_HEALTH_URL`)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

DEFAULT_PROTECTED_PORTS: frozenset[int] = frozenset({8787, 8788, 8790, 3306, 5432, 6379, 27017, 9200})
DEFAULT_VERIFY_PORTS: frozenset[int] = frozenset(range(18788, 18798))
DEFAULT_DEV_PORTS: frozenset[int] = frozenset({
    *range(3000, 3020),
    *range(4173, 4180),
    *range(5000, 5020),
    *range(5173, 5191),
    *range(8000, 8020),
    *range(8080, 8100),
})
DEFAULT_DEPLOY_BYPASS_SCRIPTS: tuple[str, ...] = ()
DEFAULT_HEALTH_URL: str = "http://127.0.0.1:8080/health"
DEFAULT_SHARED_CACHES: tuple[str, ...] = ("node_modules", ".venv", "venv")

_HOST_COUPLING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("host_repo_name", re.compile(r"\bspringboot-operations\b")),
    ("host_module_ops_app", re.compile(r"\bops-app\b")),
    ("host_module_ops_core", re.compile(r"\bops-core\b")),
    ("host_module_ops_stock", re.compile(r"\bops-stock\b")),
    ("host_module_ops_auth", re.compile(r"\bops-auth\b")),
    ("host_module_ops_admin", re.compile(r"\bops-admin\b")),
    ("host_module_ops_common", re.compile(r"\bops-common\b")),
    ("legacy_brand_flowops", re.compile(r"\bflowops\b", re.IGNORECASE)),
    ("host_cli_boardq", re.compile(r"\bboardq\b", re.IGNORECASE)),
    ("host_quant_adata", re.compile(r"\badata_hub\b", re.IGNORECASE)),
    ("host_port_8787_url", re.compile(r"127\.0\.0\.1:8787\b")),
)

_SCAN_EXTS = frozenset({".py", ".js", ".css", ".html", ".md", ".yml", ".yaml"})
_SCAN_SKIP_DIRS = frozenset({"__pycache__", ".git", "dist", "build", "allharness.egg-info", "node_modules", "var"})
_SCAN_SELF_ALLOW = frozenset({"project_policy.py", "cleanroom_export.py", "env_compat.py", "DEVELOPMENT-SPEC.md"})


def _parse_int_set(raw: Any) -> set[int]:
    out: set[int] = set()
    if isinstance(raw, (list, tuple, set, frozenset)):
        items = raw
    elif isinstance(raw, str):
        items = [p.strip() for p in raw.split(",") if p.strip()]
    else:
        return out
    for item in items:
        s = str(item).strip()
        if "-" in s:
            parts = s.split("-", 1)
            try:
                lo, hi = int(parts[0]), int(parts[1])
                if 1 <= lo <= hi <= 65535 and (hi - lo) <= 1024:
                    out.update(range(lo, hi + 1))
            except ValueError:
                continue
        else:
            try:
                val = int(s)
                if 1 <= val <= 65535:
                    out.add(val)
            except ValueError:
                continue
    return out


def _read_policy_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_project_policy(workspace_root: str | Path | None = None) -> dict[str, Any]:
    """Load effective policy for the given workspace (or generic defaults)."""
    protected = set(DEFAULT_PROTECTED_PORTS)
    verify = set(DEFAULT_VERIFY_PORTS)
    dev_ports = set(DEFAULT_DEV_PORTS)
    bypass_scripts = list(DEFAULT_DEPLOY_BYPASS_SCRIPTS)
    health_url = DEFAULT_HEALTH_URL
    shared_caches = list(DEFAULT_SHARED_CACHES)

    sources: list[str] = ["defaults"]
    if workspace_root:
        root = Path(workspace_root)
        for rel in (".flowops/policy.json", ".allharness/policy.json"):
            cfg = _read_policy_file(root / rel)
            if not cfg:
                continue
            sources.append(rel)
            if "protectedPorts" in cfg:
                p = _parse_int_set(cfg["protectedPorts"])
                if p:
                    protected = p
            if "extraProtectedPorts" in cfg:
                protected.update(_parse_int_set(cfg["extraProtectedPorts"]))
            if "verifyPorts" in cfg:
                v = _parse_int_set(cfg["verifyPorts"])
                if v:
                    verify = v
            if "devPorts" in cfg:
                d = _parse_int_set(cfg["devPorts"])
                if d:
                    dev_ports = d
            if isinstance(cfg.get("deployBypassScripts"), list):
                cleaned = [str(x).strip() for x in cfg["deployBypassScripts"] if str(x).strip()]
                if cleaned:
                    bypass_scripts = cleaned
            if isinstance(cfg.get("defaultHealthUrl"), str) and cfg["defaultHealthUrl"].strip():
                health_url = cfg["defaultHealthUrl"].strip()
            if isinstance(cfg.get("worktreeSharedCaches"), list):
                sc = [str(x).strip() for x in cfg["worktreeSharedCaches"] if str(x).strip()]
                if sc:
                    shared_caches = sc

    env_prot = os.environ.get("ALLHARNESS_PROTECTED_PORTS", "").strip()
    if env_prot:
        p = _parse_int_set(env_prot)
        if p:
            protected = p
            sources.append("env:ALLHARNESS_PROTECTED_PORTS")

    env_ver = os.environ.get("ALLHARNESS_VERIFY_PORTS", "").strip()
    if env_ver:
        v = _parse_int_set(env_ver)
        if v:
            verify = v
            sources.append("env:ALLHARNESS_VERIFY_PORTS")

    env_bypass = os.environ.get("ALLHARNESS_DEPLOY_BYPASS_SCRIPTS", "").strip()
    if env_bypass:
        cleaned = [x.strip() for x in env_bypass.split(",") if x.strip()]
        if cleaned:
            bypass_scripts = cleaned
            sources.append("env:ALLHARNESS_DEPLOY_BYPASS_SCRIPTS")

    env_health = os.environ.get("ALLHARNESS_DEFAULT_HEALTH_URL", "").strip()
    if env_health:
        health_url = env_health
        sources.append("env:ALLHARNESS_DEFAULT_HEALTH_URL")

    allowed_observe = (frozenset(dev_ports) | frozenset(verify)) - frozenset(protected)
    return {
        "protectedPorts": frozenset(protected),
        "verifyPorts": frozenset(verify),
        "devPorts": frozenset(dev_ports),
        "allowedObservePorts": allowed_observe,
        "deployBypassScripts": tuple(bypass_scripts),
        "defaultHealthUrl": health_url,
        "worktreeSharedCaches": tuple(shared_caches),
        "sources": sources,
    }


def serialize_policy(policy: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe representation of a loaded project policy."""
    return {
        "protectedPorts": sorted(policy.get("protectedPorts") or ()),
        "verifyPorts": sorted(policy.get("verifyPorts") or ()),
        "devPorts": sorted(policy.get("devPorts") or ()),
        "allowedObservePorts": sorted(policy.get("allowedObservePorts") or ()),
        "deployBypassScripts": list(policy.get("deployBypassScripts") or ()),
        "defaultHealthUrl": str(policy.get("defaultHealthUrl") or DEFAULT_HEALTH_URL),
        "worktreeSharedCaches": list(policy.get("worktreeSharedCaches") or ()),
        "sources": list(policy.get("sources") or ()),
    }


def scan_host_coupling(src_root: str | Path, *, include_files: set[str] | None = None) -> dict[str, Any]:
    """Scan a directory tree for leftover host-specific identifiers."""
    root = Path(src_root).resolve()
    violations: list[dict[str, Any]] = []
    scanned = 0
    if not root.is_dir():
        return {"ok": False, "error": f"source root not found: {root}", "scannedFiles": 0, "violations": []}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SCAN_SKIP_DIRS]
        for fname in filenames:
            p = Path(dirpath) / fname
            if p.suffix.lower() not in _SCAN_EXTS:
                continue
            rel = p.relative_to(root).as_posix()
            if p.name in _SCAN_SELF_ALLOW or rel.startswith("tests/") or p.name.startswith("test_"):
                continue
            if include_files is not None and rel not in include_files:
                continue
            scanned += 1
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                for rule_id, pat in _HOST_COUPLING_PATTERNS:
                    if pat.search(line):
                        violations.append({
                            "file": rel,
                            "line": lineno,
                            "rule": rule_id,
                            "snippet": line.strip()[:140],
                        })
                        break
    return {
        "ok": len(violations) == 0,
        "root": str(root),
        "scannedFiles": scanned,
        "violationCount": len(violations),
        "violations": violations[:200],
    }
