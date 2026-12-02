"""Sandboxed project file & git tools for AllHarness Gateway MCP.

All file operations enforce:
1. Project-level permission check (`mcp_settings` + token `projects` scope).
2. Write permission check (role=operator, project writable, and remote write
   enabled if request is non-loopback).
3. Strict path containment within the project root (no `..` or symlink escape).
4. Built-in non-bypassable secret & build-artifact denylist.
5. Audit logging for remote and write operations.
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from functools import wraps
import time
from typing import Any

from . import mcp_dev, mcp_settings

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
ALLOWED_CHECK_ACTIONS = mcp_dev.ALLOWED_CHECK_ACTIONS
READONLY_CHECK_ACTIONS = mcp_dev.READONLY_CHECK_ACTIONS
exec_project_check = mcp_dev.exec_project_check
exec_project_info = mcp_dev.exec_project_info
exec_git_log = mcp_dev.exec_git_log
exec_git_show = mcp_dev.exec_git_show
exec_git_branch = mcp_dev.exec_git_branch
exec_git_restore = mcp_dev.exec_git_restore
exec_git_commit = mcp_dev.exec_git_commit

MAX_READ_BYTES = 128 * 1024
MAX_READ_LINES = 400
MAX_WRITE_BYTES = 512 * 1024
MAX_SEARCH_FILE_BYTES = 1024 * 1024

_FILE_LOCKS = tuple(threading.RLock() for _ in range(256))
_WORKTREE_CACHE_LOCK = threading.Lock()
_WORKTREE_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_WORKTREE_CACHE_TTL_SEC = 10.0
_WORKTREE_PROVISION_LOCK = threading.Lock()

_HIGH_IMPACT_BASENAMES = frozenset({
    "pom.xml",
    "package.json",
    "package-lock.json",
    "start.bat",
    "maintenance-gateway.py",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
})
_HIGH_IMPACT_PATH_PARTS = (
    "/security",
    "/auth/",
    "schemainitializer",
    "storage.py",
    "api.py",
    "mcp_http.py",
    "mcp_catalog.py",
    "mcp_fs.py",
    "mcp_dev.py",
    "mcp_oauth.py",
    "worktree_mgr.py",
    "application.yml",
    "application-prod.yml",
)


def invalidate_worktree_cache(root: str | Path | None = None) -> None:
    """Drop cached `git worktree list` entries after worktree create/remove."""
    with _WORKTREE_CACHE_LOCK:
        if root is None:
            _WORKTREE_CACHE.clear()
            return
        try:
            key = os.path.normcase(str(Path(root).resolve()))
        except OSError:
            key = os.path.normcase(str(root))
        _WORKTREE_CACHE.pop(key, None)


def _is_registered_worktree(root: Path, wt: Path) -> bool:
    """Check whether `wt` is registered in `git worktree list` using a short TTL cache."""
    root_resolved = root.resolve()
    root_key = os.path.normcase(str(root_resolved))
    expected = os.path.normcase(str(wt.resolve()))
    now = time.monotonic()
    with _WORKTREE_CACHE_LOCK:
        cached = _WORKTREE_CACHE.get(root_key)
        if cached is not None and (now - cached[0]) <= _WORKTREE_CACHE_TTL_SEC and expected in cached[1]:
            return True

    listed = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=str(root_resolved),
        capture_output=True,
        text=True,
        timeout=8,
        encoding="utf-8",
        errors="replace",
        creationflags=_CREATE_NO_WINDOW,
    )
    if listed.returncode != 0:
        return False
    registered = frozenset(
        os.path.normcase(line[8:].strip())
        for line in listed.stdout.splitlines()
        if line.startswith("worktree ")
    )
    with _WORKTREE_CACHE_LOCK:
        _WORKTREE_CACHE[root_key] = (time.monotonic(), registered)
    return expected in registered


def _file_lock(path: Path) -> threading.RLock:
    key = str(path.resolve()).casefold()
    # Fixed stripes keep the lock table bounded even when agents touch many
    # one-off files; unrelated paths may occasionally serialize harmlessly.
    return _FILE_LOCKS[hash(key) % len(_FILE_LOCKS)]


@contextmanager
def _serialize_file_mutation(*paths: Path):
    """Acquire striped file locks in deterministic index order to avoid deadlocks."""
    indices = sorted({hash(str(p.resolve()).casefold()) % len(_FILE_LOCKS) for p in paths})
    acquired: list[threading.RLock] = []
    try:
        for idx in indices:
            lk = _FILE_LOCKS[idx]
            lk.acquire()
            acquired.append(lk)
        yield
    finally:
        for lk in reversed(acquired):
            lk.release()


def _require_write_version(target: Path, expected_sha: str) -> tuple[bool, str, str]:
    """Require explicit compare-and-swap state; 'absent' is the create precondition."""
    if not expected_sha:
        return False, "expectedSha256 必填；新文件请使用 expectedSha256='absent'", ""
    exists = target.exists()
    if expected_sha == "absent":
        if exists:
            return False, "文件已存在（期望其不存在），请重新读取并提供当前 sha256", _file_sha256(target.read_bytes()) if target.is_file() else ""
        return True, "", ""
    if not exists or not target.is_file():
        return False, "文件不存在或类型已变化，请重新读取后再写入", ""
    current = _file_sha256(target.read_bytes())
    if current != expected_sha:
        return False, f"文件已变更（期望 sha256={expected_sha}，当前 sha256={current}），请重新 fs_read 后再写入", current
    return True, "", current

DENY_DIR_NAMES = frozenset({
    ".git",
    ".keys",
    ".flowops",
    ".allharness",
    "node_modules",
    "target",
    "backups",
    "var",
    "logs",
    "__pycache__",
    ".venv",
    "venv",
    ".idea",
})

DENY_PATH_PREFIXES = (
    "frontend/dist",
    "ops-app/src/main/resources/static",
    "backend/.keys",
)

DENY_FILE_NAMES = frozenset({
    "secrets.local.env",
    "secrets.env",
    ".env",
    ".env.local",
    ".env.production",
    "admin-token",
    "gateway-token",
    "mcp-tokens.json",
    "mcp-config.json",
    "mcp-audit.jsonl",
})

DENY_SUFFIXES = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".parquet",
    ".pkl",
})


def _list_registered_projects(board) -> list[dict[str, str]]:
    """Collect active registered projects from GatewayHub or SQLiteStore.

    GatewayHub.list_projects() returns a dict envelope `{"ok": True, "items": [...]}`
    whose rows use `rootPath` and `label`; unwrap both dict and list forms cleanly.
    """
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

    projects: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_items:
        if str(item.get("status") or "active").strip().lower() == "archived":
            continue
        key = str(item.get("key") or "").strip()
        root = str(item.get("rootPath") or item.get("root") or "").strip()
        name = str(item.get("label") or item.get("name") or key).strip()
        if key and root and key not in seen:
            seen.add(key)
            projects.append({"key": key, "name": name, "root": root})
    # 始终包含当前宿主 repo_root（若尚未按同路径或同 key 注册），避免切换宿主仓库或单测重写 repo_root 时丢失默认项目。
    repo_root_raw = getattr(board, "repo_root", None)
    if repo_root_raw:
        repo_root = str(Path(repo_root_raw).resolve())
        norm_roots: set[str] = set()
        for p in projects:
            try:
                norm_roots.add(str(Path(p["root"]).resolve()).lower())
            except Exception:
                norm_roots.add(str(p["root"]).lower())
        repo_key = Path(repo_root).name or "default"
        if repo_root.lower() not in norm_roots and repo_key not in seen:
            projects.insert(0, {"key": repo_key, "name": repo_key, "root": repo_root})
    return projects


def _token_allowed_projects(ctx) -> list[str]:
    meta = getattr(ctx, "token_meta", None) or {}
    projs = meta.get("projects")
    if isinstance(projs, list):
        return [str(p).strip() for p in projs if str(p).strip()]
    return []


def _audit(ctx, tool: str, project: str, path: str, action: str, ok: bool, detail: str = "") -> None:
    if ctx.is_local and action == "read":
        return
    try:
        meta = getattr(ctx, "token_meta", None) or {}
        mcp_settings.get_store(ctx.board).record_audit({
            "tool": tool,
            "project": project,
            "path": path,
            "action": action,
            "tokenLabel": meta.get("label") or ctx.agent or "",
            "tokenPrefix": meta.get("prefix") or "",
            "role": ctx.role,
            "isLocal": ctx.is_local,
            "clientIp": getattr(ctx, "client_ip", "") or "",
            "clientOrigin": getattr(ctx, "client_origin", "") or "",
            "clientHost": getattr(ctx, "client_host", "") or "",
            "ok": ok,
            "detail": detail,
        })
    except Exception:
        pass


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Crash-safe write: temp file in the same directory, fsync, then os.replace.

    A direct write_bytes() can leave a truncated file behind if the process dies
    mid-write; replace() keeps the old bytes intact until the new ones are durable.
    """
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        tmp = ""
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _claim_coverage(ctx, project_key: str, rel_posix: str):
    """Active board task owned by this session's agent whose scope covers rel_posix.

    Scope entries are normalized repo-relative paths (files or directories); a
    directory entry covers everything beneath it. External-project entries carry
    an `@project::` namespace prefix which is stripped before comparison.
    """
    try:
        res = ctx.board.query_tasks(status="", project=project_key, page=1, page_size=100, include_closed=False)
    except Exception:
        return None
    rows = res.get("items") or res.get("tasks") or []
    agent = str(getattr(ctx, "agent", "") or "")
    rel = rel_posix.replace("\\", "/").strip().strip("/")
    for row in rows:
        if agent and str(row.get("agent") or "") != agent:
            continue
        if str(row.get("intent") or "edit").strip().lower() != "edit":
            continue
        for entry in (row.get("scope") or row.get("fullScope") or []):
            e = str(entry or "").replace("\\", "/").strip().strip("/")
            if e.startswith("@") and "::" in e:
                e = e.split("::", 1)[1]
            if not e:
                continue
            if rel == e or rel.startswith(e + "/"):
                return row
    return None


def _norm_scope_entry(entry: Any) -> str:
    s = str(entry or "").replace("\\", "/").strip().strip("/")
    if s.startswith("@") and "::" in s:
        s = s.split("::", 1)[1].strip().strip("/")
    return s


def assess_write_impact(
    ctx,
    project: dict[str, str],
    task: dict[str, Any],
    rel_path: str,
    *,
    tool: str = "",
    all_active_rows: list[dict[str, Any]] | None = None,
    edit_bytes: int = 0,
) -> dict[str, Any]:
    """Classify a remote write as low-impact direct vs worktree-isolated."""
    if str(task.get("worktree") or "").strip():
        return {"mode": "worktree", "level": "medium", "reasons": ["task_worktree_bound"]}

    cfg = mcp_settings.get_store(ctx.board).get() if getattr(ctx, "board", None) else {}
    policy_mode = str(cfg.get("isolationMode") or "smart").strip().lower()
    if policy_mode == "always":
        return {"mode": "worktree", "level": "medium", "reasons": ["policy_always_worktree"]}

    rel_norm = rel_path.replace("\\", "/").strip().strip("/")
    rel_parent = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
    tid = int(task.get("id") or 0)
    root_path = Path(project["root"]).resolve()

    overlap_reasons: list[str] = []
    for row in (all_active_rows or []):
        if int(row.get("id") or 0) == tid:
            continue
        for raw_sc in (row.get("scope") or row.get("fullScope") or []):
            sc = _norm_scope_entry(raw_sc)
            if not sc:
                continue
            sc_parent = sc.rsplit("/", 1)[0] if "/" in sc else ""
            if (
                sc == "*"
                or sc == "."
                or (rel_norm and (rel_norm == sc or rel_norm.startswith(sc + "/") or sc.startswith(rel_norm + "/")))
                or (rel_parent and (sc == rel_parent or sc_parent == rel_parent))
            ):
                overlap_reasons.append(f"concurrent_overlap:{row.get('id')}")
                break
        if overlap_reasons:
            break

    if policy_mode == "direct":
        if overlap_reasons:
            return {"mode": "worktree", "level": "high", "reasons": overlap_reasons}
        return {"mode": "direct", "level": "low", "reasons": ["policy_direct"]}

    reasons: list[str] = list(overlap_reasons)
    scopes = [_norm_scope_entry(s) for s in (task.get("scope") or task.get("fullScope") or []) if _norm_scope_entry(s)]
    if not rel_norm or not scopes or len(scopes) > 3:
        reasons.append("broad_or_missing_scope")
    else:
        for sc in scopes:
            sc_base = sc.rsplit("/", 1)[-1]
            if sc in (".", "*") or "." not in sc_base or (root_path / sc).is_dir():
                reasons.append(f"directory_scope:{sc}")
                break

    if rel_norm:
        base_low = rel_norm.rsplit("/", 1)[-1].lower()
        path_low = "/" + rel_norm.lower()
        if base_low in _HIGH_IMPACT_BASENAMES or any(p in path_low for p in _HIGH_IMPACT_PATH_PARTS):
            reasons.append("core_file")

    if tool in ("fs_delete", "fs_move"):
        reasons.append(f"structural_op:{tool}")
    if edit_bytes > 65536:
        reasons.append("large_payload")

    if reasons:
        level = "high" if (overlap_reasons or "core_file" in reasons) else "medium"
        return {"mode": "worktree", "level": level, "reasons": reasons}
    return {"mode": "direct", "level": "low", "reasons": ["isolated_single_file_low_impact"]}


def _agent_worktree(
    ctx,
    project: dict[str, str],
    rel_path: str = "",
    *,
    write: bool = False,
    require_worktree: bool = False,
    tool: str = "",
    edit_bytes: int = 0,
) -> tuple[dict[str, str], str]:
    """Resolve task worktree or smart direct-write mode based on impact assessment."""
    if ctx.is_local or not getattr(ctx, "token_meta", None):
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    try:
        res = ctx.board.query_tasks(status="", project=project["key"], page=1, page_size=200, include_closed=False)
        rows = res.get("items") or res.get("tasks") or []
        owned = [r for r in rows if str(r.get("agent") or "") == str(getattr(ctx, "agent", ""))]
    except Exception:
        if require_worktree:
            return project, "无法查询当前 agent 的活跃任务，拒绝回退到共享工作树"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    rel = rel_path.replace("\\", "/").strip().strip("/")
    if rel:
        matches = []
        for row in owned:
            intent = str(row.get("intent") or "edit").strip().lower()
            if write and intent != "edit":
                continue
            for entry in (row.get("scope") or row.get("fullScope") or []):
                scope = str(entry or "").replace("\\", "/").strip().strip("/")
                if scope.startswith("@") and "::" in scope:
                    scope = scope.split("::", 1)[1]
                if scope and (rel == scope or rel.startswith(scope + "/")):
                    matches.append(row)
                    break
    else:
        if write:
            edit_owned = [r for r in owned if str(r.get("intent") or "edit").strip().lower() == "edit"]
            matches = edit_owned if len(edit_owned) == 1 else []
            if len(edit_owned) > 1:
                return project, "当前 agent 在该项目有多个活跃任务，无法唯一确定任务 worktree；请按任务路径分开操作"
        else:
            matches = owned if len(owned) == 1 else []
    unique = {str(row.get("id") or id(row)): row for row in matches}
    if len(unique) > 1 or (write and not rel and len(owned) > 1):
        return project, "当前 agent 在该项目有多个活跃任务，无法唯一确定任务 worktree；请按任务路径分开操作"
    if len(unique) != 1:
        if require_worktree:
            return project, "远程写操作要求先认领任务并用 git_branch(action='create') 创建独立 worktree"
        return project, ""
    task = next(iter(unique.values()))
    root = Path(project["root"]).resolve()
    impact_level = "medium"
    impact_reasons = ["task_worktree_bound"]
    if not str(task.get("worktree") or "").strip():
        if not require_worktree:
            return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
        impact = assess_write_impact(
            ctx, project, task, rel, tool=tool, all_active_rows=rows, edit_bytes=edit_bytes
        )
        if impact["mode"] == "direct":
            return {
                **project,
                "isolationMode": "direct",
                "impactLevel": impact["level"],
                "impactReasons": impact["reasons"],
            }, ""
        impact_level = impact["level"]
        impact_reasons = impact["reasons"]
        tid = int(task.get("id") or 0)
        if tid <= 0:
            return project, "远程写操作必须先认领任务并绑定独立 worktree"
        with _WORKTREE_PROVISION_LOCK:
            try:
                fresh_row, _, _ = ctx.board.storage.get_task_full(tid)
            except Exception:
                fresh_row = None
            if fresh_row and str(fresh_row.get("worktree") or "").strip():
                task = fresh_row
            else:
                if not (root / ".git").exists():
                    return project, "远程写操作自动创建独立 worktree 失败: 项目不是 Git 仓库"
                from . import worktree_mgr
                task_scopes = [
                    _norm_scope_entry(s)
                    for s in (task.get("scope") or task.get("fullScope") or [])
                    if _norm_scope_entry(s)
                ]
                wt_res = worktree_mgr.ensure_worktree(
                    root, tid, branch=f"mcp/task-{tid}", base_ref="HEAD",
                    run_setup=False, sparse_paths=task_scopes,
                )
                if not wt_res.get("ok"):
                    return project, f"远程写操作自动创建独立 worktree 失败: {wt_res.get('error') or '未知错误'}"
                ctx.board.set_task_worktree(
                    tid,
                    str(wt_res["path"]),
                    actor=str(getattr(ctx, "agent", "") or "mcp"),
                    note=f"MCP 自动分配独立 worktree ({wt_res.get('branch')}, impact={impact_level})",
                )
                invalidate_worktree_cache(root)
                task = {**task, "worktree": str(wt_res["path"])}
    wt = Path(str(task.get("worktree") or ""))
    if not wt.is_absolute():
        wt = root / wt
    try:
        wt = wt.resolve(strict=True)
        wt.relative_to(root)
    except (OSError, ValueError):
        if require_worktree:
            return project, "任务绑定的 worktree 不存在或越界，拒绝回退到共享工作树"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    if not wt.is_dir() or not (wt / ".git").is_file():
        if require_worktree:
            return project, "任务绑定的 worktree 目录无效（缺少 .git 链接），拒绝回退到共享工作树"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    try:
        if not _is_registered_worktree(root, wt):
            if require_worktree:
                return project, "任务绑定的 worktree 未在 git worktree 列表中注册，拒绝回退到共享工作树"
            return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    except Exception:
        if require_worktree:
            return project, "校验任务 worktree 状态失败，拒绝回退到共享工作树"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    return {
        **project,
        "root": str(wt),
        "isolationMode": "worktree",
        "impactLevel": impact_level,
        "impactReasons": impact_reasons,
    }, ""


def _resolve_project(
    ctx,
    project_arg: str,
    *,
    write: bool,
    tool: str,
    rel_path: str = "",
    allow_shared_root: bool = False,
    edit_bytes: int = 0,
) -> tuple[dict[str, str] | None, str]:
    projects = _list_registered_projects(ctx.board)
    by_key = {p["key"]: p for p in projects}
    token_projects = _token_allowed_projects(ctx)

    chosen_key = str(project_arg or "").strip()
    if not chosen_key:
        if len(token_projects) == 1 and token_projects[0] in by_key:
            chosen_key = token_projects[0]
        elif getattr(ctx, "project", "") and ctx.project in by_key:
            chosen_key = ctx.project
        elif projects:
            chosen_key = projects[0]["key"]

    proj = by_key.get(chosen_key)
    if proj is None:
        msg = f"未找到已注册项目 '{chosen_key}'。可用项目: {', '.join(by_key.keys())}"
        _audit(ctx, tool, chosen_key, rel_path, "write" if write else "read", False, msg)
        return None, msg

    if token_projects and chosen_key not in token_projects:
        msg = f"当前 MCP 密钥无权访问项目 '{chosen_key}'（仅允许: {', '.join(token_projects)}）"
        _audit(ctx, tool, chosen_key, rel_path, "write" if write else "read", False, msg)
        return None, msg

    store = mcp_settings.get_store(ctx.board)
    cfg = store.get()
    policy = store.project_policy(chosen_key)
    if not policy.get("enabled", True):
        msg = f"项目 '{chosen_key}' 在网关 MCP 设置中未启用访问"
        _audit(ctx, tool, chosen_key, rel_path, "write" if write else "read", False, msg)
        return None, msg

    if write:
        if ctx.readonly or ctx.role != "operator":
            msg = "当前会话为只读权限，无法修改项目文件"
            _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
            return None, msg
        if not ctx.is_local and not (cfg.get("allowRemote") and cfg.get("allowRemoteWrite")):
            msg = "网关未开启「允许远程修改本地文件」开关，请在本地 Cockpit -> MCP 服务中开启"
            _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
            return None, msg
        if not policy.get("writable", False):
            msg = f"项目 '{chosen_key}' 当前为只读模式，请在 Cockpit -> MCP 服务 -> 项目权限中开启「允许编辑」"
            _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
            return None, msg
        # Collaboration contract: scoped ahmcp token sessions may only write paths
        # covered by one of their own active board claims. The raw maintenance key
        # (trusted local operator) is exempt; every delegated agent is not.
        if getattr(ctx, "token_meta", None) and rel_path:
            rel_norm = rel_path.replace("\\", "/").strip().strip("/")
            claim = _claim_coverage(ctx, chosen_key, rel_norm) if rel_norm else None
            if rel_norm and not claim:
                agent = str(getattr(ctx, "agent", "") or "未知")
                msg = (
                    f"CLAIM_REQUIRED: 路径 '{rel_norm}' 不在你（agent={agent}）任何活跃任务的 scope 内。"
                    f"请先调用 task_claim 认领覆盖该路径的 scope，完成后再写入；写完后 task_release。"
                )
                _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
                return None, msg

    require_worktree = bool(write and not ctx.is_local and getattr(ctx, "token_meta", None) and not allow_shared_root)
    proj, worktree_err = _agent_worktree(
        ctx, proj, rel_path, write=write, require_worktree=require_worktree, tool=tool, edit_bytes=edit_bytes
    )
    if worktree_err:
        _audit(ctx, tool, chosen_key, rel_path, "write" if write else "read", False, worktree_err)
        return None, worktree_err

    return proj, ""


def _resolve_project_for_paths(
    ctx,
    project_arg: str,
    paths: list[str],
    *,
    write: bool,
    tool: str,
) -> tuple[dict[str, str] | None, str]:
    """Resolve project/worktree across multiple paths, rejecting cross-worktree spans."""
    clean_paths = [str(p or "").strip() for p in (paths or []) if str(p or "").strip()]
    if not clean_paths:
        return _resolve_project(ctx, project_arg, write=write, tool=tool)
    first_proj: dict[str, str] | None = None
    first_root = ""
    for rel in clean_paths:
        proj, err = _resolve_project(ctx, project_arg, write=write, tool=tool, rel_path=rel)
        if err or proj is None:
            return None, err
        norm_root = os.path.normcase(str(Path(proj["root"]).resolve()))
        if first_proj is None:
            first_proj = proj
            first_root = norm_root
        elif norm_root != first_root:
            msg = "所选路径跨越多个任务 worktree，请按任务拆开操作"
            _audit(ctx, tool, proj["key"], rel, "write" if write else "read", False, msg)
            return None, msg
    return first_proj, ""


def _is_denied_rel(rel_posix: str) -> str:
    norm = rel_posix.strip("/").lower()
    if not norm:
        return ""
    parts = [p for p in norm.split("/") if p]
    for p in parts:
        if p in DENY_DIR_NAMES:
            return f"路径包含受保护目录 '{p}'"
    if parts[-1] in DENY_FILE_NAMES or parts[-1].startswith(".env."):
        return f"受保护的敏感文件 '{parts[-1]}'"
    for prefix in DENY_PATH_PREFIXES:
        if norm == prefix or norm.startswith(prefix + "/"):
            return f"受保护的构建/凭据目录 '{prefix}'"
    suffix = Path(parts[-1]).suffix.lower()
    if suffix in DENY_SUFFIXES:
        return f"受保护的文件类型 '{suffix}'"
    return ""


def _resolve_safe_path(root_str: str, rel_path: str, *, allow_root: bool = False) -> tuple[Path | None, str, str]:
    root = Path(root_str).resolve()
    raw = str(rel_path or "").strip().replace("\\", "/")
    if raw in ("", "."):
        if allow_root:
            return root, "", ""
        return None, "", "请提供相对路径 path"
    if os.path.isabs(raw) or (len(raw) >= 2 and raw[1] == ":"):
        return None, "", "禁止使用绝对路径，请使用相对于项目根目录的路径"

    candidate = (root / raw).resolve()
    if candidate != root and root not in candidate.parents:
        return None, "", "路径越界：不允许访问项目根目录之外的路径"

    rel_posix = "." if candidate == root else candidate.relative_to(root).as_posix()
    if rel_posix != ".":
        denied = _is_denied_rel(rel_posix)
        if denied:
            return None, rel_posix, f"安全策略拒绝访问：{denied}"
    return candidate, ("" if rel_posix == "." else rel_posix), ""


def exec_fs_list(args: dict[str, Any], ctx) -> dict[str, Any]:
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="fs_list", rel_path=str(args.get("path") or ""))
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], args.get("path", "."), allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"目录不存在: {rel_posix or '.'}"}

    max_depth = max(1, min(int(args.get("depth") or 2), 4))
    limit = max(1, min(int(args.get("limit") or 200), 500))
    root = Path(proj["root"]).resolve()

    entries: list[dict[str, Any]] = []
    truncated = False

    def _walk(cur: Path, depth: int) -> None:
        nonlocal truncated
        if truncated or depth > max_depth:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            if len(entries) >= limit:
                truncated = True
                return
            rel = child.relative_to(root).as_posix()
            if _is_denied_rel(rel):
                continue
            is_dir = child.is_dir()
            item: dict[str, Any] = {"path": rel, "type": "dir" if is_dir else "file"}
            if not is_dir:
                try:
                    item["size"] = child.stat().st_size
                except OSError:
                    pass
            entries.append(item)
            if is_dir and depth < max_depth and not child.is_symlink():
                _walk(child, depth + 1)

    _walk(target, 1)
    _audit(ctx, "fs_list", proj["key"], rel_posix or ".", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix or ".",
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def _file_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _compact_diff(before: str, after: str, rel_posix: str, max_chars: int = 4000) -> str:
    lines = list(difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{rel_posix}",
        tofile=f"b/{rel_posix}",
        n=2,
    ))
    text = "".join(lines).strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "\n... (diff truncated)"
    return text


def exec_fs_find(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Find files or directories by glob/substring pattern inside an authorized project."""
    rel_arg = str(args.get("path") or ".")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="fs_find", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"目录不存在: {rel_posix or '.'}"}

    raw_pattern = str(args.get("pattern") or "*").strip()
    if not raw_pattern:
        raw_pattern = "*"
    has_wildcard = any(ch in raw_pattern for ch in ("*", "?", "["))
    pat_lower = raw_pattern.lower()
    kind_filter = str(args.get("type") or "file").strip().lower()
    if kind_filter not in ("file", "dir", "all"):
        kind_filter = "file"
    limit = max(1, min(int(args.get("limit") or 120), 500))
    root = Path(proj["root"]).resolve()

    matches: list[dict[str, Any]] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in DENY_DIR_NAMES)
        cur_dir = Path(dirpath)
        if kind_filter in ("dir", "all"):
            for dname in dirnames:
                dpath = cur_dir / dname
                try:
                    rel = dpath.resolve().relative_to(root).as_posix()
                except Exception:
                    continue
                if _is_denied_rel(rel):
                    continue
                hit = fnmatch.fnmatch(dname.lower(), pat_lower) or fnmatch.fnmatch(rel.lower(), pat_lower) if has_wildcard else (pat_lower in rel.lower())
                if hit:
                    matches.append({"path": rel, "type": "dir"})
                    if len(matches) >= limit:
                        truncated = True
                        break
        if truncated:
            break
        if kind_filter in ("file", "all"):
            for fname in sorted(filenames):
                fpath = cur_dir / fname
                try:
                    rel = fpath.resolve().relative_to(root).as_posix()
                except Exception:
                    continue
                if _is_denied_rel(rel):
                    continue
                hit = fnmatch.fnmatch(fname.lower(), pat_lower) or fnmatch.fnmatch(rel.lower(), pat_lower) if has_wildcard else (pat_lower in rel.lower())
                if hit:
                    item: dict[str, Any] = {"path": rel, "type": "file"}
                    try:
                        item["size"] = fpath.stat().st_size
                    except OSError:
                        pass
                    matches.append(item)
                    if len(matches) >= limit:
                        truncated = True
                        break
        if truncated:
            break

    _audit(ctx, "fs_find", proj["key"], rel_posix or ".", "read", True, raw_pattern[:60])
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix or ".",
        "pattern": raw_pattern,
        "count": len(matches),
        "truncated": truncated,
        "entries": matches,
    }


def exec_fs_read(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="fs_read", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"文件不存在: {rel_posix}"}

    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"读取失败: {exc}"}

    if b"\x00" in raw_bytes[:8192]:
        return {"ok": False, "error": f"不支持读取二进制文件: {rel_posix}"}

    line_ending = "CRLF" if b"\r\n" in raw_bytes[:16384] else "LF"
    digest = _file_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    start_line = max(1, int(args.get("startLine") or 1))
    end_req = int(args.get("endLine") or (start_line + 249))
    end_line = min(total_lines, max(start_line, min(end_req, start_line + MAX_READ_LINES - 1)))

    slice_lines = lines[start_line - 1:end_line] if total_lines > 0 else []
    numbered: list[str] = []
    acc_bytes = 0
    clipped_by_bytes = False
    for idx, ln in enumerate(slice_lines, start=start_line):
        formatted = f"{idx}: {ln}"
        acc_bytes += len(formatted.encode("utf-8")) + 1
        if acc_bytes > MAX_READ_BYTES and numbered:
            clipped_by_bytes = True
            end_line = idx - 1
            break
        numbered.append(formatted)

    _audit(ctx, "fs_read", proj["key"], rel_posix, "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "sha256": digest,
        "bytes": len(raw_bytes),
        "lineEnding": line_ending,
        "totalLines": total_lines,
        "startLine": start_line,
        "endLine": end_line if numbered else start_line - 1,
        "truncated": end_line < total_lines or clipped_by_bytes,
        "content": "\n".join(numbered),
    }


def exec_fs_search(args: dict[str, Any], ctx) -> dict[str, Any]:
    query = str(args.get("query") or "")
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    rel_arg = str(args.get("path") or ".")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="fs_search", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists():
        return {"ok": False, "error": f"路径不存在: {rel_posix or '.'}"}

    max_results = max(1, min(int(args.get("maxResults") or 50), 150))
    glob_pat = str(args.get("glob") or "").strip()
    is_regex = bool(args.get("isRegex", False))
    root = Path(proj["root"]).resolve()
    matches: list[dict[str, Any]] = []

    rg_bin = shutil.which("rg")
    if rg_bin:
        cmd = [rg_bin, "--line-number", "--no-heading", "--color", "never", "--max-count", "10"]
        if not is_regex:
            cmd.append("--fixed-strings")
        if glob_pat:
            cmd.extend(["--glob", glob_pat])
        for d in DENY_DIR_NAMES:
            cmd.extend(["--glob", f"!{d}/**"])
        for p in DENY_PATH_PREFIXES:
            cmd.extend(["--glob", f"!{p}/**"])
        cmd.extend(["--", query, str(target)])
        try:
            proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace", creationflags=_CREATE_NO_WINDOW)
            for raw_ln in proc.stdout.splitlines():
                parts = raw_ln.split(":", 2)
                if len(parts) < 3:
                    continue
                fpath_raw, ln_no, snippet = parts[0], parts[1], parts[2]
                try:
                    rel = Path(fpath_raw).resolve().relative_to(root).as_posix()
                except Exception:
                    rel = fpath_raw.replace("\\", "/")
                if _is_denied_rel(rel):
                    continue
                matches.append({
                    "path": rel,
                    "line": int(ln_no) if ln_no.isdigit() else 0,
                    "text": snippet[:240],
                })
                if len(matches) >= max_results:
                    break
            _audit(ctx, "fs_search", proj["key"], rel_posix or ".", "read", True, query[:60])
            return {"ok": True, "project": proj["key"], "query": query, "count": len(matches), "matches": matches}
        except Exception:
            matches = []

    import re
    pattern = re.compile(query if is_regex else re.escape(query))
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = [d for d in dirnames if d not in DENY_DIR_NAMES]
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                rel = fpath.resolve().relative_to(root).as_posix()
            except Exception:
                continue
            if _is_denied_rel(rel):
                continue
            if glob_pat and not Path(rel).match(glob_pat):
                continue
            try:
                if fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                raw = fpath.read_bytes()
                if b"\x00" in raw[:4096]:
                    continue
                for idx, ln in enumerate(raw.decode("utf-8", errors="replace").splitlines(), start=1):
                    if pattern.search(ln):
                        matches.append({"path": rel, "line": idx, "text": ln[:240]})
                        if len(matches) >= max_results:
                            _audit(ctx, "fs_search", proj["key"], rel_posix or ".", "read", True, query[:60])
                            return {"ok": True, "project": proj["key"], "query": query, "count": len(matches), "matches": matches}
            except OSError:
                continue

    _audit(ctx, "fs_search", proj["key"], rel_posix or ".", "read", True, query[:60])
    return {"ok": True, "project": proj["key"], "query": query, "count": len(matches), "matches": matches}


def _apply_edit_list(content: str, edits: list[dict[str, Any]]) -> tuple[str, int, str]:
    """Apply one or more exact string replacements on LF-normalized text atomically."""
    cur = content
    total_replaced = 0
    for idx, item in enumerate(edits, start=1):
        old_str = item.get("target")
        new_str = item.get("replacement")
        if not isinstance(old_str, str) or not old_str:
            return "", 0, f"第 {idx} 项 edit 的 target 必须是非空字符串"
        if not isinstance(new_str, str):
            return "", 0, f"第 {idx} 项 edit 的 replacement 必须是字符串"
        old_norm = old_str.replace("\r\n", "\n")
        new_norm = new_str.replace("\r\n", "\n")
        count = cur.count(old_norm)
        if count == 0:
            return "", 0, f"第 {idx} 项 edit 未在文件中找到完全匹配的 target 文本（请先用 fs_read 确认缩进和内容）"
        replace_all = bool(item.get("replaceAll", False))
        if count > 1 and not replace_all:
            return "", 0, f"第 {idx} 项 edit 的 target 匹配到 {count} 处，请提供更长的上下文或设置 replaceAll=true"
        cur = cur.replace(old_norm, new_norm) if replace_all else cur.replace(old_norm, new_norm, 1)
        total_replaced += count if replace_all else 1
    return cur, total_replaced, ""


def exec_fs_edit(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_edit", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        _audit(ctx, "fs_edit", proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        msg = f"文件不存在: {rel_posix}"
        _audit(ctx, "fs_edit", proj["key"], rel_posix, "write", False, msg)
        return {"ok": False, "error": msg}

    old_str = args.get("target")
    new_str = args.get("replacement")
    if not isinstance(old_str, str) or not old_str:
        return {"ok": False, "error": "target 必须是非空字符串"}
    if not isinstance(new_str, str):
        return {"ok": False, "error": "replacement 必须是字符串"}

    expected_sha = str(args.get("expectedSha256") or "").strip().lower()
    with _serialize_file_mutation(target):
        ok_ver, ver_err, cur_sha = _require_write_version(target, expected_sha)
        if not ok_ver:
            _audit(ctx, "fs_edit", proj["key"], rel_posix, "write", False, ver_err)
            res_err: dict[str, Any] = {"ok": False, "error": ver_err}
            if cur_sha:
                res_err["currentSha256"] = cur_sha
            return res_err
        try:
            raw_bytes = target.read_bytes()
            raw_text = raw_bytes.decode("utf-8")
        except Exception as exc:
            msg = f"读取 UTF-8 文本失败: {exc}"
            _audit(ctx, "fs_edit", proj["key"], rel_posix, "write", False, msg)
            return {"ok": False, "error": msg}

        use_crlf = "\r\n" in raw_text
        lf_before = raw_text.replace("\r\n", "\n")
        lf_after, replaced, apply_err = _apply_edit_list(
            lf_before, [{"target": old_str, "replacement": new_str, "replaceAll": bool(args.get("replaceAll", False))}]
        )
        if apply_err:
            _audit(ctx, "fs_edit", proj["key"], rel_posix, "write", False, apply_err)
            return {"ok": False, "error": apply_err}

        final_text = lf_after.replace("\n", "\r\n") if use_crlf else lf_after
        final_bytes = final_text.encode("utf-8")
        if len(final_bytes) > MAX_WRITE_BYTES:
            return {"ok": False, "error": "修改后文件超过 512KB 上限"}

        _atomic_write_bytes(target, final_bytes)
        new_sha = _file_sha256(final_bytes)
    _audit(ctx, "fs_edit", proj["key"], rel_posix, "write", True, f"replaced {replaced} block(s)")
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "replacements": replaced,
        "bytes": len(final_bytes),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
        "diff": _compact_diff(lf_before, lf_after, rel_posix),
    }


def exec_fs_multi_edit(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Apply multiple exact replacements to a single file atomically (all-or-nothing)."""
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_multi_edit", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        _audit(ctx, "fs_multi_edit", proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        msg = f"文件不存在: {rel_posix}"
        _audit(ctx, "fs_multi_edit", proj["key"], rel_posix, "write", False, msg)
        return {"ok": False, "error": msg}

    edits = args.get("edits")
    if not isinstance(edits, list) or not edits or len(edits) > 30:
        return {"ok": False, "error": "edits 必须为 1..30 项数组"}

    expected_sha = str(args.get("expectedSha256") or "").strip().lower()
    with _serialize_file_mutation(target):
        ok_ver, ver_err, cur_sha = _require_write_version(target, expected_sha)
        if not ok_ver:
            _audit(ctx, "fs_multi_edit", proj["key"], rel_posix, "write", False, ver_err)
            res_err: dict[str, Any] = {"ok": False, "error": ver_err}
            if cur_sha:
                res_err["currentSha256"] = cur_sha
            return res_err
        try:
            raw_bytes = target.read_bytes()
            raw_text = raw_bytes.decode("utf-8")
        except Exception as exc:
            msg = f"读取 UTF-8 文本失败: {exc}"
            _audit(ctx, "fs_multi_edit", proj["key"], rel_posix, "write", False, msg)
            return {"ok": False, "error": msg}

        use_crlf = "\r\n" in raw_text
        lf_before = raw_text.replace("\r\n", "\n")
        lf_after, replaced, apply_err = _apply_edit_list(lf_before, edits)
        if apply_err:
            _audit(ctx, "fs_multi_edit", proj["key"], rel_posix, "write", False, apply_err)
            return {"ok": False, "error": apply_err}

        final_text = lf_after.replace("\n", "\r\n") if use_crlf else lf_after
        final_bytes = final_text.encode("utf-8")
        if len(final_bytes) > MAX_WRITE_BYTES:
            return {"ok": False, "error": "修改后文件超过 512KB 上限"}

        _atomic_write_bytes(target, final_bytes)
        new_sha = _file_sha256(final_bytes)
    _audit(ctx, "fs_multi_edit", proj["key"], rel_posix, "write", True, f"applied {len(edits)} edit(s), {replaced} block(s)")
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "editsApplied": len(edits),
        "replacements": replaced,
        "bytes": len(final_bytes),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
        "diff": _compact_diff(lf_before, lf_after, rel_posix),
    }


def exec_fs_write(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_write", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        _audit(ctx, "fs_write", proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}

    content = args.get("content")
    if not isinstance(content, str):
        return {"ok": False, "error": "content 必须是字符串"}
    raw = content.encode("utf-8")
    if len(raw) > MAX_WRITE_BYTES:
        return {"ok": False, "error": "写入内容超过 512KB 上限"}

    create_only = bool(args.get("createOnly", False))
    expected_sha = str(args.get("expectedSha256") or "").strip().lower()
    with _serialize_file_mutation(target):
        existed = target.exists()
        if create_only and existed:
            msg = f"文件已存在且 createOnly=true: {rel_posix}"
            _audit(ctx, "fs_write", proj["key"], rel_posix, "write", False, msg)
            return {"ok": False, "error": msg}

        ok_ver, ver_err, cur_sha = _require_write_version(target, expected_sha)
        if not ok_ver:
            _audit(ctx, "fs_write", proj["key"], rel_posix, "write", False, ver_err)
            res_err: dict[str, Any] = {"ok": False, "error": ver_err}
            if cur_sha:
                res_err["currentSha256"] = cur_sha
            return res_err

        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(target, raw)
        new_sha = _file_sha256(raw)
    action_detail = "overwritten" if existed else "created"
    _audit(ctx, "fs_write", proj["key"], rel_posix, "write", True, action_detail)
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "created": not existed,
        "bytes": len(raw),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
    }


def exec_fs_move(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Safely rename or move a single file within the same authorized project root."""
    from_arg = str(args.get("fromPath") or "")
    to_arg = str(args.get("toPath") or "")
    proj_from, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_move", rel_path=from_arg)
    if err or proj_from is None:
        return {"ok": False, "error": err}
    proj_to, err_to = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_move", rel_path=to_arg)
    if err_to or proj_to is None:
        return {"ok": False, "error": err_to}
    if os.path.normcase(str(Path(proj_from["root"]).resolve())) != os.path.normcase(str(Path(proj_to["root"]).resolve())):
        msg = "fromPath 与 toPath 不属于同一个任务 worktree，拒绝跨工作树移动"
        _audit(ctx, "fs_move", proj_from["key"], f"{from_arg} -> {to_arg}", "write", False, msg)
        return {"ok": False, "error": msg}
    proj = proj_from

    src, src_rel, src_err = _resolve_safe_path(proj["root"], from_arg, allow_root=False)
    if src_err or src is None:
        _audit(ctx, "fs_move", proj["key"], from_arg, "write", False, src_err)
        return {"ok": False, "error": src_err}
    dst, dst_rel, dst_err = _resolve_safe_path(proj["root"], to_arg, allow_root=False)
    if dst_err or dst is None:
        _audit(ctx, "fs_move", proj["key"], to_arg, "write", False, dst_err)
        return {"ok": False, "error": dst_err}
    with _serialize_file_mutation(src, dst):
        if not src.exists():
            return {"ok": False, "error": f"源文件不存在: {src_rel}"}
        if src.is_dir():
            return {"ok": False, "error": "安全策略仅允许移动单个文件，不支持直接移动目录"}
        overwrite = bool(args.get("overwrite", False))
        if dst.exists() and not overwrite:
            return {"ok": False, "error": f"目标文件已存在且 overwrite=false: {dst_rel}"}
        if dst.exists() and dst.is_dir():
            return {"ok": False, "error": f"目标路径是目录: {dst_rel}"}

        dst.parent.mkdir(parents=True, exist_ok=True)
        src.replace(dst)
    _audit(ctx, "fs_move", proj["key"], f"{src_rel} -> {dst_rel}", "write", True, "moved")
    return {
        "ok": True,
        "project": proj["key"],
        "fromPath": src_rel,
        "toPath": dst_rel,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
    }


def exec_fs_mkdir(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Safely create a directory inside an authorized project root."""
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_mkdir", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        _audit(ctx, "fs_mkdir", proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}
    if target.exists() and target.is_file():
        return {"ok": False, "error": f"同名文件已存在: {rel_posix}"}
    existed = target.is_dir()
    target.mkdir(parents=True, exist_ok=True)
    _audit(ctx, "fs_mkdir", proj["key"], rel_posix, "write", True, "exists" if existed else "created")
    return {"ok": True, "project": proj["key"], "path": rel_posix, "created": not existed}


def exec_fs_delete(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_delete", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    target, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        _audit(ctx, "fs_delete", proj["key"], rel_arg, "delete", False, path_err)
        return {"ok": False, "error": path_err}
    with _serialize_file_mutation(target):
        if not target.exists():
            return {"ok": False, "error": f"文件不存在: {rel_posix}"}
        if target.is_dir():
            return {"ok": False, "error": "安全策略禁止删除目录，仅允许删除单个文件"}

        target.unlink()
    _audit(ctx, "fs_delete", proj["key"], rel_posix, "delete", True, "deleted")
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "deleted": True,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
    }


def exec_git_status(args: dict[str, Any], ctx) -> dict[str, Any]:
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="git_status")
    if err or proj is None:
        return {"ok": False, "error": err}
    try:
        proc = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=proj["root"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        _audit(ctx, "git_status", proj["key"], ".", "read", proc.returncode == 0)
        return {
            "ok": proc.returncode == 0,
            "project": proj["key"],
            "output": proc.stdout.strip() or "(clean)",
            "error": proc.stderr.strip() if proc.returncode != 0 else "",
        }
    except Exception as exc:
        return {"ok": False, "error": f"git status 执行失败: {exc}"}


def exec_git_diff(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="git_diff", rel_path=rel_arg)
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_posix = ""
    if rel_arg and rel_arg != ".":
        _, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=True)
        if path_err:
            return {"ok": False, "error": path_err}

    cmd = ["git", "diff"]
    if bool(args.get("staged", False)):
        cmd.append("--cached")
    if rel_posix:
        cmd.extend(["--", rel_posix])
    max_chars = max(1000, min(int(args.get("maxChars") or 24000), 60000))
    try:
        proc = subprocess.run(
            cmd,
            cwd=proj["root"],
            capture_output=True,
            text=True,
            timeout=12,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        out = proc.stdout
        truncated = len(out) > max_chars
        if truncated:
            out = out[:max_chars] + "\n... (diff truncated)"
        _audit(ctx, "git_diff", proj["key"], rel_posix or ".", "read", proc.returncode == 0)
        return {
            "ok": proc.returncode == 0,
            "project": proj["key"],
            "path": rel_posix or ".",
            "truncated": truncated,
            "diff": out or "(no diff)",
            "error": proc.stderr.strip() if proc.returncode != 0 else "",
        }
    except Exception as exc:
        return {"ok": False, "error": f"git diff 执行失败: {exc}"}
