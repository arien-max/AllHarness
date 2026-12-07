"""Unified project discovery, matching, and read-only snapshot builder for global model APIs.

Allows OpenAI-compatible API models (which have no local shell) and CLI harnesses
to automatically recognize all imported gateway projects, their tech stacks,
running status, live URLs, and key structure.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

from . import env_compat, session_discovery

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CACHE_TTL_SEC = 30.0
_LOCK = threading.RLock()
_SNAPSHOT_CACHE: dict[str, tuple[float, str]] = {}

_IGNORE_DIRS = frozenset({
    ".git", "node_modules", "target", "dist", "build", "var", "logs",
    "work", "backups", "__pycache__", ".venv", "venv", ".idea", ".vscode",
})
_KEY_FILES = (
    "AGENTS.md", "CLAUDE.md", "README.md", "package.json", "pom.xml",
    "build.gradle", "pyproject.toml", "requirements.txt", "go.mod",
    "Cargo.toml", "docker-compose.yml", "docker-compose.yaml",
)


def invalidate_cache() -> None:
    with _LOCK:
        _SNAPSHOT_CACHE.clear()
    try:
        from deploy_queue import project_runtime

        project_runtime.invalidate_runtime_cache()
    except Exception:
        pass


def _raw_projects_from_board(board: Any) -> list[dict[str, Any]]:
    raw_items: list[dict[str, Any]] = []
    hub = getattr(board, "hub", None)
    if hub is not None and hasattr(hub, "list_projects"):
        try:
            res = hub.list_projects()
            if isinstance(res, dict):
                raw_items = [x for x in (res.get("items") or res.get("projects") or []) if isinstance(x, dict)]
            elif isinstance(res, list):
                raw_items = [x for x in res if isinstance(x, dict)]
        except Exception:
            raw_items = []
    if not raw_items:
        storage = getattr(board, "storage", None)
        if storage is not None and hasattr(storage, "list_projects"):
            try:
                raw_items = [x for x in (storage.list_projects() or []) if isinstance(x, dict)]
            except Exception:
                raw_items = []
    return raw_items


def _runtime_by_key(board: Any) -> dict[str, dict[str, Any]]:
    try:
        from deploy_queue import managed as managed_mod

        mgr = managed_mod.get_managed_manager(board=board)
        if mgr is not None:
            snap = mgr.runtime_snapshot(force=False)
            if isinstance(snap, dict) and isinstance(snap.get("byKey"), dict):
                return snap["byKey"]
    except Exception:
        pass
    return {}


def list_active_projects(
    board: Any,
    *,
    include_runtime: bool = True,
    include_paths: bool = True,
) -> list[dict[str, Any]]:
    """Collect active registered projects, normalized with stack, runtime status, and openUrl."""
    raw_items = _raw_projects_from_board(board)
    rt_map = _runtime_by_key(board) if include_runtime else {}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_roots: set[str] = set()

    for item in raw_items:
        if str(item.get("status") or "active").strip().lower() == "archived":
            continue
        key = str(item.get("key") or "").strip()
        root_raw = str(item.get("rootPath") or item.get("path") or "").strip()
        if not key or not root_raw or key in seen:
            continue
        p = Path(root_raw)
        if not p.is_absolute() or not p.is_dir():
            continue
        resolved = str(p.resolve())
        norm_r = os.path.normcase(resolved)
        seen.add(key)
        seen_roots.add(norm_r)
        rt = rt_map.get(key) or {}
        stack = str(rt.get("stack") or "")
        if not stack and include_runtime:
            try:
                from deploy_queue import project_runtime

                stack = str(project_runtime.cached_detect_stack(resolved).get("stack") or "")
            except Exception:
                stack = ""
        row: dict[str, Any] = {
            "key": key,
            "label": str(item.get("label") or item.get("name") or key).strip() or key,
            "stack": stack or "custom",
            "running": bool(rt.get("running")),
            "status": str(rt.get("status") or ("running" if rt.get("running") else "stopped")),
            "openUrl": str(rt.get("openUrl") or ""),
            "upstreamPort": int(rt.get("upstreamPort") or 0),
            "proxyUrl": str(rt.get("proxyUrl") or ""),
            "lastInjectedAt": str(item.get("lastInjectedAt") or ""),
        }
        if include_paths:
            row["rootPath"] = resolved
        out.append(row)

    repo_root_raw = getattr(board, "repo_root", None)
    if repo_root_raw:
        try:
            repo_res = str(Path(repo_root_raw).resolve())
            norm_repo = os.path.normcase(repo_res)
            repo_key = str(getattr(board, "default_project", "") or Path(repo_res).name or "default").strip()
            if norm_repo not in seen_roots and repo_key not in seen and Path(repo_res).is_dir():
                rt = rt_map.get(repo_key) or {}
                row = {
                    "key": repo_key,
                    "label": repo_key,
                    "stack": str(rt.get("stack") or "custom"),
                    "running": bool(rt.get("running")),
                    "status": str(rt.get("status") or ("running" if rt.get("running") else "stopped")),
                    "openUrl": str(rt.get("openUrl") or ""),
                    "upstreamPort": int(rt.get("upstreamPort") or 0),
                    "proxyUrl": str(rt.get("proxyUrl") or ""),
                    "lastInjectedAt": "",
                }
                if include_paths:
                    row["rootPath"] = repo_res
                out.insert(0, row)
        except Exception:
            pass
    return out


def match_projects_in_text(
    projects: list[dict[str, Any]],
    text: str,
    *,
    bound_key: str = "",
) -> list[dict[str, Any]]:
    """Auto-detect which imported project(s) the user prompt refers to."""
    if not projects:
        return []
    bkey = str(bound_key or "").strip()
    if bkey:
        for p in projects:
            if p.get("key") == bkey:
                return [p]

    low = str(text or "").lower()
    if not low.strip():
        return projects[:1] if len(projects) == 1 else []

    scored: list[tuple[int, dict[str, Any]]] = []
    for p in projects:
        score = 0
        key = str(p.get("key") or "").strip().lower()
        lbl = str(p.get("label") or "").strip().lower()
        root = str(p.get("rootPath") or "").strip()
        dir_name = Path(root).name.lower() if root else ""
        open_url = str(p.get("openUrl") or "").strip().lower()
        port = int(p.get("upstreamPort") or 0)

        if key and len(key) >= 2:
            if key in low:
                score += 10
            elif key.replace("-", " ") in low or key.replace("_", " ") in low:
                score += 7
        if lbl and len(lbl) >= 2 and lbl in low:
            score += 9
        if dir_name and len(dir_name) >= 2 and dir_name in low:
            score += 6
        if port > 0 and (f":{port}" in low or re.search(rf"\b{port}\b", low)):
            score += 8
        if open_url and open_url in low:
            score += 12
        if score > 0:
            scored.append((score, p))

    scored.sort(key=lambda item: item[0], reverse=True)
    if scored:
        return [p for _s, p in scored[:3]]
    return projects[:1] if len(projects) == 1 else []


def build_project_snapshot(project: dict[str, Any], *, max_chars: int = 1500) -> str:
    """Build a bounded, redacted read-only snapshot of an imported project."""
    root_str = str(project.get("rootPath") or "").strip()
    if not root_str:
        return ""
    root = Path(root_str)
    if not root.is_dir():
        return ""

    cache_key = f"{project.get('key')}|{os.path.normcase(root_str)}|{int(bool(project.get('running')))}|{project.get('openUrl') or ''}"
    now = time.monotonic()
    with _LOCK:
        hit = _SNAPSHOT_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _CACHE_TTL_SEC:
            return hit[1][:max_chars]

    lines = [f"### 项目快照：{project.get('label') or project.get('key')} (`{project.get('key')}`)"]
    lines.append(f"- 根目录: `{root_str}` | 技术栈: `{project.get('stack') or 'custom'}`")
    if project.get("running") and project.get("openUrl"):
        lines.append(f"- 运行状态: 运行中 · URL: {project['openUrl']}")
    elif project.get("openUrl"):
        lines.append(f"- 运行状态: 未运行 · 配置地址: {project['openUrl']}")

    top_dirs: list[str] = []
    key_files: list[str] = []
    try:
        for child in sorted(root.iterdir(), key=lambda c: c.name.lower()):
            if child.name.startswith(".") and child.name not in (env_compat.LEGACY_CONFIG_DIR_NAME, env_compat.CONFIG_DIR_NAME):
                continue
            if child.is_dir():
                if child.name not in _IGNORE_DIRS:
                    top_dirs.append(child.name)
            elif child.name in _KEY_FILES:
                key_files.append(child.name)
    except OSError:
        pass
    if top_dirs:
        lines.append("- 顶层目录: " + ", ".join(top_dirs[:14]))
    if key_files:
        lines.append("- 关键文件: " + ", ".join(key_files[:12]))

    pkg_path = root / "package.json"
    if pkg_path.is_file():
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="ignore") or "{}")
            scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
            if scripts:
                lines.append("- npm scripts: " + ", ".join(f"{k}=`{str(v)[:50]}`" for k, v in list(scripts.items())[:6]))
        except Exception:
            pass

    if (root / ".git").exists():
        try:
            br = subprocess.run(
                ["git", "-C", root_str, "rev-parse", "--abbrev-ref", "HEAD"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=4, creationflags=_CREATE_NO_WINDOW,
            )
            if br.returncode == 0 and br.stdout.strip():
                lines.append(f"- Git 分支: `{br.stdout.strip()}`")
        except Exception:
            pass

    readme = root / "README.md"
    if readme.is_file():
        try:
            snippet = readme.read_text(encoding="utf-8", errors="ignore")[:420].strip()
            if snippet:
                lines.append("- README 摘要:\n" + re.sub(r"\n{3,}", "\n\n", snippet))
        except OSError:
            pass

    raw_text = session_discovery._redact_secrets("\n".join(lines)).strip()[:max_chars]
    with _LOCK:
        _SNAPSHOT_CACHE[cache_key] = (now, raw_text)
    return raw_text


def build_global_api_projects_prompt(
    board: Any,
    user_text: str = "",
    *,
    bound_project_key: str = "",
    include_snapshot: bool = True,
    max_chars: int = 3400,
) -> dict[str, Any]:
    """Assemble compact imported-project directory + matched snapshot for global model APIs."""
    projects = list_active_projects(board, include_runtime=True, include_paths=True)
    if not projects:
        return {"prompt": "", "projects": [], "matchedKeys": [], "selectedProject": None}

    matched = match_projects_in_text(projects, user_text, bound_key=bound_project_key)
    matched_keys = [str(p["key"]) for p in matched if p.get("key")]
    selected = matched[0] if matched else None

    catalog_lines = ["## 网关已导入项目（自动识别）"]
    for p in projects[:24]:
        st = f"运行中 {p['openUrl']}" if (p.get("running") and p.get("openUrl")) else (
            f"未运行 ({p['openUrl']})" if p.get("openUrl") else "未运行"
        )
        mark = " [当前匹配]" if p.get("key") in matched_keys else ""
        catalog_lines.append(
            f"- `{p['key']}` ({p['label']}){mark} · stack=`{p['stack']}` · {st} · dir=`{p.get('rootPath', '')}`"
        )

    parts = ["\n".join(catalog_lines)]
    if include_snapshot and matched:
        remain = max(400, max_chars - len(parts[0]) - 32)
        per_limit = max(400, remain // len(matched))
        for proj in matched:
            snap = build_project_snapshot(proj, max_chars=per_limit)
            if snap:
                parts.append(snap)

    prompt = "\n\n".join(parts)[:max_chars]
    return {
        "prompt": prompt,
        "projects": projects,
        "matchedKeys": matched_keys,
        "selectedProject": selected,
    }
