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
import json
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

from . import env_compat, mcp_dev, mcp_fs_cache, mcp_fs_io, mcp_settings, security, worktree_policy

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
exec_git_rm = mcp_dev.exec_git_rm
exec_git_fetch = mcp_dev.exec_git_fetch
exec_git_pull = mcp_dev.exec_git_pull
exec_git_push = mcp_dev.exec_git_push
exec_git_rebase = mcp_dev.exec_git_rebase
exec_git_tag = mcp_dev.exec_git_tag
exec_workspace_clean = mcp_dev.exec_workspace_clean

MAX_READ_BYTES = 128 * 1024
MAX_READ_LINES = 400
MAX_WRITE_BYTES = 512 * 1024
MAX_SEARCH_FILE_BYTES = 1024 * 1024

_FILE_LOCKS = tuple(threading.RLock() for _ in range(256))
_WORKTREE_CACHE_LOCK = threading.Lock()
_WORKTREE_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_WORKTREE_CACHE_TTL_SEC = 60.0
_WORKTREE_PROVISION_LOCK = threading.Lock()

_HIGH_IMPACT_BASENAMES = worktree_policy.HIGH_IMPACT_BASENAMES
_HIGH_IMPACT_PATH_PARTS = worktree_policy.HIGH_IMPACT_PATH_PARTS

_TASK_WS_LOCK = threading.Lock()
_TASK_WS_MODES: dict[tuple[str, int], dict[str, Any]] = {}
_TASK_WS_MAX_AGE_SEC = 86400.0
_NON_PROVISIONING_CHECK_TOOLS = frozenset({
    "project_check",
    "dev_service",
    "git_status",
    "git_diff",
    "git_log",
    "git_show",
})


def _task_ws_board_key(board: Any) -> str:
    bdir = getattr(board, "dir", None) if board is not None else None
    if not bdir:
        return ""
    try:
        return str(Path(bdir).resolve())
    except Exception:
        return str(bdir)


def _task_ws_file(board: Any) -> Path | None:
    bdir = getattr(board, "dir", None) if board is not None else None
    if not bdir:
        return None
    return Path(bdir) / "mcp-task-ws-modes.json"


def _load_task_ws_locked(board: Any) -> dict[str, dict[str, Any]]:
    fp = _task_ws_file(board)
    if fp is None or not fp.is_file():
        return {}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        rows = raw.get("modes") if isinstance(raw, dict) else None
        return dict(rows) if isinstance(rows, dict) else {}
    except Exception:
        return {}


def _save_task_ws_locked(board: Any, data: dict[str, dict[str, Any]]) -> None:
    fp = _task_ws_file(board)
    if fp is None:
        return
    now = time.time()
    pruned = {
        k: v for k, v in data.items()
        if isinstance(v, dict) and (now - float(v.get("at") or 0.0)) <= _TASK_WS_MAX_AGE_SEC
    }
    if len(pruned) > 500:
        ordered = sorted(pruned.items(), key=lambda item: float(item[1].get("at") or 0.0), reverse=True)[:500]
        pruned = dict(ordered)
    try:
        security.write_private_text(fp, json.dumps({"version": 1, "modes": pruned}, ensure_ascii=False))
    except Exception:
        pass


def get_task_workspace_mode(board: Any, task_id: int) -> str:
    if task_id <= 0:
        return ""
    bkey = _task_ws_board_key(board)
    now = time.time()
    with _TASK_WS_LOCK:
        cached = _TASK_WS_MODES.get((bkey, task_id))
        if cached is not None:
            if (now - float(cached.get("at") or 0.0)) <= _TASK_WS_MAX_AGE_SEC:
                return str(cached.get("mode") or "")
            _TASK_WS_MODES.pop((bkey, task_id), None)
        disk = _load_task_ws_locked(board)
        rec = disk.get(str(task_id))
        if isinstance(rec, dict) and (now - float(rec.get("at") or 0.0)) <= _TASK_WS_MAX_AGE_SEC:
            mode = str(rec.get("mode") or "")
            if mode in ("direct", "worktree"):
                _TASK_WS_MODES[(bkey, task_id)] = dict(rec)
                return mode
    return ""


def lock_task_workspace_mode(
    board: Any,
    task_id: int,
    mode: str,
    *,
    tool: str = "",
    reasons: list[str] | tuple[str, ...] = (),
) -> None:
    if task_id <= 0 or mode not in ("direct", "worktree"):
        return
    bkey = _task_ws_board_key(board)
    now = time.time()
    rec = {
        "mode": mode,
        "at": now,
        "tool": str(tool or ""),
        "reasons": [str(r) for r in (reasons or ())[:8]],
    }
    with _TASK_WS_LOCK:
        _TASK_WS_MODES[(bkey, task_id)] = rec
        disk = _load_task_ws_locked(board)
        disk[str(task_id)] = rec
        _save_task_ws_locked(board, disk)


def clear_task_workspace_mode(board: Any, task_id: int) -> None:
    if task_id <= 0:
        return
    bkey = _task_ws_board_key(board)
    with _TASK_WS_LOCK:
        _TASK_WS_MODES.pop((bkey, task_id), None)
        disk = _load_task_ws_locked(board)
        if str(task_id) in disk:
            disk.pop(str(task_id), None)
            _save_task_ws_locked(board, disk)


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


def _verify_worktree_gitdir_fast(root_resolved: Path, wt_resolved: Path) -> bool:
    """Verify worktree registration via .git gitdir backlink without spawning git."""
    git_file = wt_resolved / ".git"
    try:
        if not git_file.is_file() or git_file.stat().st_size > 4096:
            return False
        raw = git_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return False
    if not raw.lower().startswith("gitdir:"):
        return False
    gitdir_raw = raw.split(":", 1)[1].strip()
    if not gitdir_raw:
        return False
    gitdir_path = Path(gitdir_raw)
    if not gitdir_path.is_absolute():
        gitdir_path = wt_resolved / gitdir_path
    try:
        gitdir_resolved = gitdir_path.resolve(strict=True)
        worktrees_admin = (root_resolved / ".git" / "worktrees").resolve(strict=True)
        gitdir_resolved.relative_to(worktrees_admin)
        backlink = (gitdir_resolved / "gitdir").read_text(encoding="utf-8", errors="replace").strip()
        backlink_path = Path(backlink)
        if not backlink_path.is_absolute():
            backlink_path = gitdir_resolved / backlink_path
        return os.path.normcase(str(backlink_path.resolve())) == os.path.normcase(str(git_file.resolve()))
    except (OSError, ValueError):
        return False


def _is_registered_worktree(root: Path, wt: Path) -> bool:
    """Check whether `wt` is registered in `git worktree list` using zero-subprocess fast path + TTL cache."""
    root_resolved = root.resolve()
    wt_resolved = wt.resolve()
    if _verify_worktree_gitdir_fast(root_resolved, wt_resolved):
        return True
    root_key = os.path.normcase(str(root_resolved))
    expected = os.path.normcase(str(wt_resolved))
    now = time.monotonic()
    with _WORKTREE_CACHE_LOCK:
        cached = _WORKTREE_CACHE.get(root_key)
        if cached is not None and (now - cached[0]) <= _WORKTREE_CACHE_TTL_SEC and expected in cached[1]:
            return True

    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    listed = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=str(root_resolved),
        capture_output=True,
        text=True,
        timeout=8,
        env=env,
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
    return mcp_fs_cache.file_lock(path)


@contextmanager
def _serialize_file_mutation(*paths: Path):
    """Acquire striped file locks in deterministic index order to avoid deadlocks."""
    with mcp_fs_cache.serialize_file_mutation(*paths):
        yield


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
    env_compat.LEGACY_CONFIG_DIR_NAME,
    env_compat.CONFIG_DIR_NAME,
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

_SCAN_SKIP_DIR_NAMES = DENY_DIR_NAMES | frozenset({
    ".agents",
    ".verify",
    "dist",
    ".cache",
    ".next",
    ".nuxt",
    ".gradle",
    "allharness.egg-info",
})

DENY_PATH_PREFIXES = (
    "frontend/dist",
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
    "mcp-logs.db",
    "mcp-logs.db-wal",
    "mcp-logs.db-shm",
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

# `.allharness` 整目录拉黑是为了护住里面的 gateway-token 等凭据；但 gateway-rules.md
# 是网关要求每个 agent「改代码前先读」的公开协作文档（不含秘密），精确放行这一个文件。
ALLOW_PATHS = frozenset({
    f"{env_compat.CONFIG_DIR_NAME}/gateway-rules.md",
    f"{env_compat.LEGACY_CONFIG_DIR_NAME}/gateway-rules.md",
})


def _list_registered_projects_uncached(board) -> list[dict[str, str]]:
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


def _list_registered_projects(board) -> list[dict[str, str]]:
    return mcp_fs_cache.BOARD_CACHE.get_projects(
        board, lambda: _list_registered_projects_uncached(board)
    )


def _token_allowed_projects(ctx) -> list[str]:
    meta = getattr(ctx, "token_meta", None) or {}
    projs = meta.get("projects")
    if isinstance(projs, list):
        return [str(p).strip() for p in projs if str(p).strip()]
    return []


def _step(
    ctx,
    phase: str,
    title: str = "",
    *,
    target: str = "",
    status: str = "ok",
    duration_ms: float = 0.0,
    detail: str = "",
) -> None:
    rec = getattr(ctx, "step_recorder", None)
    if rec is not None:
        rec.add(phase, title or phase, target=target, status=status, duration_ms=duration_ms, detail=detail)


def _audit(ctx, tool: str, project: str, path: str, action: str, ok: bool, detail: str = "") -> None:
    rec = getattr(ctx, "step_recorder", None)
    if rec is not None:
        rec.set_context(project=project, path=path, action=action)
        if not ok or action != "read":
            rec.add(
                "audit",
                f"{tool} ({action or 'op'})",
                target=f"{project}:{path}" if project else path,
                status="ok" if ok else "err",
                detail=detail,
            )
        return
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


def _resolve_active_tasks_cached(board: Any, project_key: str) -> list[dict[str, Any]]:
    def _load() -> list[dict[str, Any]]:
        res = board.query_tasks(status="", project=project_key, page=1, page_size=200, include_closed=False)
        return list(res.get("items") or res.get("tasks") or [])
    return mcp_fs_cache.BOARD_CACHE.get_active_tasks(board, project_key, _load)


def _is_mesh_subagent_for_task(board: Any, task_id: int, agent: str) -> bool:
    if task_id <= 0 or not agent or board is None:
        return False
    storage = getattr(board, "storage", None)
    if storage is None:
        return False
    try:
        with storage._db_lock:
            has_tbl = storage.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mesh_dispatches' LIMIT 1"
            ).fetchone()
            if has_tbl is None:
                return False
            row = storage.conn.execute(
                "SELECT 1 FROM mesh_dispatches WHERE task_id = ? AND agent_name = ? AND status IN ('queued','running','completed') LIMIT 1",
                (int(task_id), agent),
            ).fetchone()
            return row is not None
    except Exception:
        return False


def _is_same_task_actor(ctx, row: dict[str, Any], *, explicit_task_id: int = 0) -> bool:
    """True if ctx belongs to the task owner or a concurrent subagent bound to the same task."""
    agent = str(getattr(ctx, "agent", "") or "")
    owner = str(row.get("agent") or "")
    if not agent:
        return True
    if owner == agent:
        return True
    parent_agent = str(getattr(ctx, "parent_agent", "") or "")
    if parent_agent and owner == parent_agent:
        return True
    row_id = int(row.get("id") or 0)
    if explicit_task_id > 0 and row_id == explicit_task_id and owner:
        if (
            agent.startswith(f"{owner}-")
            or agent.startswith(f"{owner}:")
            or agent.startswith(f"{owner}.")
            or _is_mesh_subagent_for_task(getattr(ctx, "board", None), explicit_task_id, agent)
        ):
            return True
    return False


def _claim_coverage(ctx, project_key: str, rel_posix: str, *, task_id: int = 0):
    """Active board task owned by this session's agent (or same-task subagent) whose scope covers rel_posix."""
    try:
        rows = _resolve_active_tasks_cached(ctx.board, project_key)
    except Exception:
        return None
    eff_tid = int(task_id or getattr(ctx, "task_id", 0) or 0)
    rel = rel_posix.replace("\\", "/").strip().strip("/")
    if rel == ".":
        rel = ""
    for row in rows:
        if eff_tid > 0 and int(row.get("id") or 0) != eff_tid:
            continue
        if not _is_same_task_actor(ctx, row, explicit_task_id=eff_tid):
            continue
        if str(row.get("intent") or "edit").strip().lower() != "edit":
            continue
        for entry in (row.get("fullScope") or row.get("scope") or []):
            e = str(entry or "").replace("\\", "/").strip().strip("/")
            if e.startswith("@") and "::" in e:
                e = e.split("::", 1)[1]
            if not e:
                continue
            if rel == e or rel.startswith(e + "/"):
                return row
    return None


_norm_scope_entry = worktree_policy.norm_scope_entry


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
    cfg = mcp_settings.get_store(ctx.board).get() if getattr(ctx, "board", None) else {}
    policy_mode = str(cfg.get("isolationMode") or "smart").strip().lower()
    dec = worktree_policy.decide_isolation(
        repo_root=project["root"],
        task=task,
        active_tasks=all_active_rows or (),
        rel_path=rel_path,
        tool=tool,
        edit_bytes=edit_bytes,
        purpose="write",
        gateway_mode=policy_mode,
        state_dir=getattr(getattr(ctx, "board", None), "dir", None),
    )
    return {
        "mode": "worktree" if dec["mode"] == "worktree" else "direct",
        "level": dec["level"],
        "reasons": dec["reasons"],
        "score": dec["score"],
    }


def _agent_worktree(
    ctx,
    project: dict[str, str],
    rel_path: str = "",
    *,
    write: bool = False,
    require_worktree: bool = False,
    tool: str = "",
    edit_bytes: int = 0,
    task_id: int = 0,
    workspace_mode: str = "auto",
) -> tuple[dict[str, str], str]:
    """Resolve task worktree or smart direct-write mode based on impact assessment."""
    ws_mode = str(workspace_mode or "auto").strip().lower()
    if (ctx.is_local or not getattr(ctx, "token_meta", None)) and ws_mode != "worktree":
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    eff_tid = int(task_id or getattr(ctx, "task_id", 0) or 0)
    rel = rel_path.replace("\\", "/").strip().strip("/")
    if rel == ".":
        rel = ""
    if not rel and not write and eff_tid == 0 and ws_mode != "worktree" and tool not in ("git_status", "git_diff", "git_log"):
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    try:
        rows = _resolve_active_tasks_cached(ctx.board, project["key"])
        owned = [r for r in rows if _is_same_task_actor(ctx, r, explicit_task_id=eff_tid)]
        if eff_tid > 0:
            tid_owned = [r for r in owned if int(r.get("id") or 0) == eff_tid]
            if tid_owned:
                owned = tid_owned
    except Exception:
        if require_worktree:
            return project, "无法查询当前 agent 的活跃任务，拒绝回退到共享工作树"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    if rel:
        matches = []
        for row in owned:
            intent = str(row.get("intent") or "edit").strip().lower()
            if write and intent != "edit":
                continue
            for entry in (row.get("fullScope") or row.get("scope") or []):
                scope = str(entry or "").replace("\\", "/").strip().strip("/")
                if scope.startswith("@") and "::" in scope:
                    scope = scope.split("::", 1)[1]
                if scope and (rel == scope or rel.startswith(scope + "/")):
                    matches.append(row)
                    break
        if not matches and not write and ws_mode == "worktree" and len(owned) == 1:
            matches = owned
    else:
        if write:
            edit_owned = [r for r in owned if str(r.get("intent") or "edit").strip().lower() == "edit"]
            matches = edit_owned if len(edit_owned) == 1 else []
            if len(edit_owned) > 1:
                cands = ", ".join(f"#{r.get('id')}({str(r.get('title') or '')[:24]})" for r in edit_owned[:5])
                return project, f"当前 agent 在该项目有多个活跃任务 [{cands}]，无法唯一确定任务 worktree；请按任务路径分开操作或传入 taskId"
        else:
            matches = owned if len(owned) == 1 else []
    unique = {str(row.get("id") or id(row)): row for row in matches}
    if len(unique) > 1 or ((write or ws_mode == "worktree") and not rel and len(owned) > 1):
        cands = ", ".join(f"#{r.get('id')}({str(r.get('title') or '')[:24]})" for r in (list(unique.values()) or owned)[:5])
        return project, f"当前 agent 在该项目有多个活跃任务 [{cands}]，无法唯一确定任务 worktree；请按任务路径分开操作或传入 taskId"
    if len(unique) != 1:
        if require_worktree:
            return project, "远程写操作要求先认领任务并用 git_branch(action='create') 创建独立 worktree"
        return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
    task = next(iter(unique.values()))
    root = Path(project["root"]).resolve()
    impact_level = "medium"
    impact_reasons = ["task_worktree_bound"]
    tid = int(task.get("id") or 0)
    if not str(task.get("worktree") or "").strip():
        if not require_worktree:
            return {**project, "isolationMode": "direct", "impactLevel": "low"}, ""
        cfg_iso = mcp_settings.get_store(ctx.board).get() if getattr(ctx, "board", None) else {}
        policy_mode = str(cfg_iso.get("isolationMode") or "smart").strip().lower()
        locked_mode = get_task_workspace_mode(ctx.board, tid) if tid > 0 else ""
        if ws_mode != "worktree" and policy_mode != "always" and locked_mode == "direct":
            if not write or tool in _NON_PROVISIONING_CHECK_TOOLS:
                return {
                    **project,
                    "isolationMode": "direct",
                    "impactLevel": "low",
                    "impactReasons": ["task_workspace_mode_locked_direct"],
                    "workspaceModeLocked": "direct",
                }, ""
            recheck = assess_write_impact(
                ctx, project, task, rel, tool=tool, all_active_rows=rows, edit_bytes=edit_bytes
            )
            high_risk_prefixes = (
                "same_file_overlap", "concurrent_overlap", "known_overlap",
                "dir_concurrency", "core_file", "hotspot_contention",
            )
            recheck_reasons = recheck.get("reasons") or ()
            if recheck["mode"] == "worktree" and (
                recheck["level"] == "high"
                or any(str(r).startswith(high_risk_prefixes) for r in recheck_reasons)
            ):
                return project, (
                    f"当前任务 #{tid} 已锁定主仓直写模式，但本次写入命中高风险/并发冲突隔离规则 "
                    f"({', '.join(str(r) for r in recheck_reasons[:3])})；"
                    "请先提交当前主仓改动后传 workspace='worktree'，或拆分新任务隔离修改"
                )
            return {
                **project,
                "isolationMode": "direct",
                "impactLevel": "low",
                "impactReasons": ["task_workspace_mode_locked_direct"],
                "workspaceModeLocked": "direct",
            }, ""
        if ws_mode != "worktree" and policy_mode != "always" and tool in _NON_PROVISIONING_CHECK_TOOLS:
            return {
                **project,
                "isolationMode": "direct",
                "impactLevel": "low",
                "impactReasons": ["check_uses_existing_main_workspace"],
            }, ""
        impact = assess_write_impact(
            ctx, project, task, rel, tool=tool, all_active_rows=rows, edit_bytes=edit_bytes
        )
        if impact["mode"] == "direct":
            if tid > 0:
                lock_task_workspace_mode(ctx.board, tid, "direct", tool=tool, reasons=impact["reasons"])
            return {
                **project,
                "isolationMode": "direct",
                "impactLevel": impact["level"],
                "impactReasons": impact["reasons"],
                **({"workspaceModeLocked": "direct"} if tid > 0 else {}),
            }, ""
        impact_level = impact["level"]
        impact_reasons = impact["reasons"]
        if tid <= 0:
            return project, "远程写操作必须先认领任务并绑定独立 worktree"
        with mcp_fs_cache.task_provision_lock(tid):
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
                    for s in (task.get("fullScope") or task.get("scope") or [])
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
    if tid > 0 and str(task.get("worktree") or "").strip():
        lock_task_workspace_mode(ctx.board, tid, "worktree", tool=tool, reasons=impact_reasons)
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
        "mainRoot": str(root),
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
    workspace_mode: str = "auto",
    task_id: int = 0,
) -> tuple[dict[str, str] | None, str]:
    t_res = time.perf_counter()
    projects = _list_registered_projects(ctx.board)
    by_key = {p["key"]: p for p in projects}
    token_projects = _token_allowed_projects(ctx)

    chosen_key = str(project_arg or "").strip()
    if not chosen_key:
        default_proj = (
            getattr(ctx.board, "default_project", "")
            or env_compat.env_str("ALLHARNESS_DEFAULT_PROJECT", "FLOWOPS_DEFAULT_PROJECT", default="")
        ).strip()
        if len(token_projects) == 1 and token_projects[0] in by_key:
            chosen_key = token_projects[0]
        elif getattr(ctx, "project", "") and ctx.project in by_key:
            chosen_key = ctx.project
        elif default_proj and default_proj in by_key:
            chosen_key = default_proj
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
            # 本机多Agent协作高权限成员（operator + bypass/read-write + collab_full_access）
            # 在已启用项目内自动获得工作区写权限，避免每个项目反复手工翻 MCP 开关；仍受路径沙箱与凭据黑名单约束。
            if not (ctx.is_local and ctx.role == "operator" and not ctx.readonly and getattr(ctx, "collab_full_access", False)):
                msg = f"项目 '{chosen_key}' 当前为只读模式，请在 Cockpit -> MCP 服务 -> 项目权限中开启「允许编辑」"
                _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
                return None, msg
        # Collaboration contract: scoped ahmcp token sessions may only write paths
        # covered by one of their own active board claims. The raw maintenance key
        # (trusted local operator) is exempt; every delegated agent is not.
        if getattr(ctx, "token_meta", None) and rel_path and tool != "project_check":
            rel_norm = rel_path.replace("\\", "/").strip().strip("/")
            if rel_norm == ".":
                rel_norm = ""
            claim = _claim_coverage(ctx, chosen_key, rel_norm, task_id=task_id) if rel_norm else None
            if rel_norm and not claim:
                agent = str(getattr(ctx, "agent", "") or "未知")
                msg = (
                    f"CLAIM_REQUIRED: 路径 '{rel_norm}' 不在你（agent={agent}）任何活跃任务的 scope 内。"
                    f"请先调用 task_claim 认领覆盖该路径的 scope，完成后再写入；写完后 task_release。"
                )
                _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
                return None, msg

    ws_mode = str(workspace_mode or "auto").strip().lower()
    ws_override = str(getattr(ctx, "workspace_root_override", "") or "").strip()
    if ws_override and ctx.is_local and ctx.role == "operator" and Path(ws_override).is_dir():
        resolved_ws = str(Path(ws_override).resolve())
        _step(
            ctx,
            "resolve_workspace",
            "解析协作隔离 Worktree",
            target=chosen_key,
            status="ok",
            duration_ms=(time.perf_counter() - t_res) * 1000.0,
            detail=f"isolation=worktree ({resolved_ws})",
        )
        return {**proj, "root": resolved_ws, "isolationMode": "worktree", "worktreePath": resolved_ws}, ""
    if ws_mode == "main":
        if write and str(cfg.get("isolationMode") or "smart").strip().lower() == "always":
            msg = "当前网关策略 isolationMode=always 禁止远程直接修改主工作区"
            _audit(ctx, tool, chosen_key, rel_path, "write", False, msg)
            return None, msg
        _step(
            ctx,
            "resolve_workspace",
            "解析项目工作区 (main)",
            target=chosen_key,
            status="ok",
            duration_ms=(time.perf_counter() - t_res) * 1000.0,
            detail="isolation=direct",
        )
        return {**proj, "isolationMode": "direct", "impactLevel": "low"}, ""

    require_worktree = bool(write and not ctx.is_local and getattr(ctx, "token_meta", None) and not allow_shared_root)
    proj, worktree_err = _agent_worktree(
        ctx,
        proj,
        rel_path,
        write=write,
        require_worktree=require_worktree,
        tool=tool,
        edit_bytes=edit_bytes,
        task_id=task_id,
        workspace_mode=ws_mode,
    )
    if worktree_err:
        _audit(ctx, tool, chosen_key, rel_path, "write" if write else "read", False, worktree_err)
        return None, worktree_err

    _step(
        ctx,
        "resolve_workspace",
        f"解析项目工作区 ({ws_mode})",
        target=chosen_key,
        status="ok",
        duration_ms=(time.perf_counter() - t_res) * 1000.0,
        detail=f"isolation={proj.get('isolationMode', 'direct')}",
    )
    return proj, ""


def _resolve_project_for_paths(
    ctx,
    project_arg: str,
    paths: list[str],
    *,
    write: bool,
    tool: str,
    workspace_mode: str = "auto",
    task_id: int = 0,
) -> tuple[dict[str, str] | None, str]:
    """Resolve project/worktree across multiple paths, rejecting cross-worktree spans."""
    clean_paths = [str(p or "").strip() for p in (paths or []) if str(p or "").strip()]
    if not clean_paths:
        return _resolve_project(ctx, project_arg, write=write, tool=tool, workspace_mode=workspace_mode, task_id=task_id)
    first_proj: dict[str, str] | None = None
    first_root = ""
    for rel in clean_paths:
        proj, err = _resolve_project(ctx, project_arg, write=write, tool=tool, rel_path=rel, workspace_mode=workspace_mode, task_id=task_id)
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
    if norm in ALLOW_PATHS:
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
    return mcp_fs_io.fast_fs_list(args, ctx)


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


def _build_diff_preview(lf_before: str, lf_after: str, *, context: int = 3, max_chars: int = 1200) -> str:
    """Build a compact `<line>: <content>` window around the first modified line."""
    after_lines = lf_after.splitlines()
    if not after_lines:
        return ""
    before_lines = lf_before.splitlines()
    common = 0
    min_len = min(len(before_lines), len(after_lines))
    while common < min_len and before_lines[common] == after_lines[common]:
        common += 1
    if common == len(before_lines) == len(after_lines):
        start_idx = 0
        end_idx = min(len(after_lines), 1 + context)
    else:
        anchor = min(common, len(after_lines) - 1)
        hunk_end = anchor + 1
        sm = difflib.SequenceMatcher(
            None,
            before_lines[common : common + 120],
            after_lines[common : common + 120],
            autojunk=False,
        )
        for tag, _i1, _i2, _j1, j2 in sm.get_opcodes():
            if tag != "equal":
                hunk_end = max(anchor + 1, common + j2)
                break
        start_idx = max(0, anchor - context)
        end_idx = min(len(after_lines), min(hunk_end + context, start_idx + 30))
    preview = "\n".join(f"{ln_no}: {after_lines[ln_no - 1]}" for ln_no in range(start_idx + 1, end_idx + 1))
    if len(preview) > max_chars:
        suffix = "\n... (truncated)"
        preview = preview[: max_chars - len(suffix)] + suffix
    return preview


def exec_fs_find(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Find files or directories by glob/substring/fuzzy pattern inside an authorized project."""
    from . import mcp_fast_search
    return mcp_fast_search.fast_fs_find_v2(args, ctx)


def exec_fs_read(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fs_io.fast_fs_read(args, ctx)


def exec_fs_search(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fs_io.fast_fs_search(args, ctx)


def _apply_edit_list(content: str, edits: list[dict[str, Any]]) -> tuple[str, int, str]:
    """Apply one or more exact string replacements on LF-normalized text atomically."""
    from . import mcp_tool_ergonomics
    cur, total_replaced, err, _ = mcp_tool_ergonomics.apply_smart_edits_v2(content, edits, match_mode="exact")
    return cur, total_replaced, err


def exec_fs_edit(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fs_io.exec_fs_edit_v2(args, ctx)


def exec_fs_multi_edit(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fs_io.exec_fs_multi_edit_v2(args, ctx)


def exec_fs_write(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fs_io.exec_fs_write_v2(args, ctx)


def exec_fs_move(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Safely rename or move a single file within the same authorized project root."""
    from_arg = str(args.get("fromPath") or "")
    to_arg = str(args.get("toPath") or "")
    task_id = int(args.get("taskId") or 0)
    proj_from, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_move", rel_path=from_arg, task_id=task_id)
    if err or proj_from is None:
        return {"ok": False, "error": err}
    proj_to, err_to = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_move", rel_path=to_arg, task_id=task_id)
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
        mcp_fs_cache.FILE_CACHE.invalidate(src)
        mcp_fs_cache.FILE_CACHE.invalidate(dst)
    _step(ctx, "apply_write", "移动/重命名文件", target=f"{src_rel} -> {dst_rel}", status="ok")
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
    task_id = int(args.get("taskId") or 0)
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_mkdir", rel_path=rel_arg, task_id=task_id)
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
    _step(ctx, "apply_write", "创建目录", target=rel_posix, detail="exists" if existed else "created")
    _audit(ctx, "fs_mkdir", proj["key"], rel_posix, "write", True, "exists" if existed else "created")
    return {"ok": True, "project": proj["key"], "path": rel_posix, "created": not existed}


def exec_fs_delete(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    task_id = int(args.get("taskId") or 0)
    proj, err = _resolve_project(ctx, args.get("project", ""), write=True, tool="fs_delete", rel_path=rel_arg, task_id=task_id)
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
        mcp_fs_cache.FILE_CACHE.invalidate(target)
    _step(ctx, "apply_write", "删除文件", target=rel_posix, status="ok")
    _audit(ctx, "fs_delete", proj["key"], rel_posix, "delete", True, "deleted")
    return {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "deleted": True,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
    }


exec_fs_stat = mcp_fs_io.exec_fs_stat
exec_fs_read_batch = mcp_fs_io.exec_fs_read_batch
exec_fs_patch = mcp_fs_io.exec_fs_patch
exec_fs_tx_apply = mcp_fs_io.exec_fs_tx_apply
exec_fs_stream_read = mcp_fs_io.exec_fs_stream_read
exec_fs_stream_write = mcp_fs_io.exec_fs_stream_write


def _parse_task_id(args: dict[str, Any]) -> int:
    try:
        return max(0, int(args.get("taskId") or 0))
    except (TypeError, ValueError):
        return 0


def _scope_covers_path(scopes: list[str], rel_posix: str) -> bool:
    if not scopes or any(sc in (".", "*") for sc in scopes):
        return True
    norm = str(rel_posix or "").replace("\\", "/").strip().strip("/")
    for sc in scopes:
        if norm == sc or norm.startswith(sc + "/"):
            return True
        if any(ch in sc for ch in "*?[") and fnmatch.fnmatch(norm, sc):
            return True
    return False


def _resolve_claimed_scopes(
    ctx,
    project_key: str,
    root: str,
    *,
    task_id: int = 0,
) -> tuple[list[str], list[int], str]:
    eff_tid = int(task_id or getattr(ctx, "task_id", 0) or 0)
    try:
        rows = _resolve_active_tasks_cached(ctx.board, project_key)
    except Exception as exc:
        return [], [], f"查询当前任务认领范围失败: {exc}"
    owned = [r for r in rows if _is_same_task_actor(ctx, r, explicit_task_id=eff_tid)]
    if eff_tid > 0:
        owned = [r for r in owned if int(r.get("id") or 0) == eff_tid]
        if not owned:
            return [], [], f"未找到当前 agent 认领的活跃任务 #{eff_tid}，无法按认领范围过滤"
    elif not owned:
        return [], [], f"当前 agent 在项目 '{project_key}' 没有活跃认领任务，请先 task_claim 或关闭 claimedOnly"

    scopes: list[str] = []
    seen: set[str] = set()
    task_ids: list[int] = []
    for row in owned:
        tid_val = int(row.get("id") or 0)
        if tid_val > 0 and tid_val not in task_ids:
            task_ids.append(tid_val)
        for entry in (row.get("fullScope") or row.get("scope") or ()):
            sc = _norm_scope_entry(entry)
            if not sc:
                continue
            if sc in (".", "*"):
                norm_sc = sc
            elif any(ch in sc for ch in "*?["):
                sc_clean = sc.replace("\\", "/").strip().strip("/")
                parts = [p for p in sc_clean.split("/") if p]
                if not sc_clean or sc.startswith("/") or ".." in parts or (len(sc_clean) >= 2 and sc_clean[1] == ":"):
                    continue
                lit_prefix = sc_clean.split("*", 1)[0].split("?", 1)[0].split("[", 1)[0].rstrip("/")
                if lit_prefix and _is_denied_rel(lit_prefix):
                    continue
                norm_sc = sc_clean
            else:
                _, norm_sc, p_err = _resolve_safe_path(root, sc, allow_root=True)
                if p_err:
                    continue
            if norm_sc and norm_sc not in seen:
                seen.add(norm_sc)
                scopes.append(norm_sc)
    if not scopes:
        return [], task_ids, "当前活跃任务未声明有效文件路径 scope，无法按认领范围过滤"
    return scopes, task_ids, ""


def exec_git_status(args: dict[str, Any], ctx) -> dict[str, Any]:
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    claimed_only = bool(args.get("claimedOnly", False))
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="git_status", workspace_mode=ws_mode, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}

    explicit_paths: list[str] = []
    raw_paths = args.get("paths")
    if isinstance(raw_paths, list):
        for item in raw_paths[:100]:
            raw_p = str(item or "").strip()
            if not raw_p:
                continue
            _, clean_rel, p_err = _resolve_safe_path(proj["root"], raw_p, allow_root=True)
            if p_err:
                return {"ok": False, "error": p_err}
            if clean_rel and clean_rel not in explicit_paths:
                explicit_paths.append(clean_rel)

    claimed_scopes: list[str] = []
    claimed_tids: list[int] = []
    if claimed_only:
        claimed_scopes, claimed_tids, sc_err = _resolve_claimed_scopes(ctx, proj["key"], proj["root"], task_id=task_id)
        if sc_err:
            return {"ok": False, "error": sc_err}
        for ep in explicit_paths:
            if not _scope_covers_path(claimed_scopes, ep):
                return {"ok": False, "error": f"指定路径 '{ep}' 不在当前任务认领范围内"}

    has_repo_wide = any(sc in (".", "*") for sc in claimed_scopes)
    pathspecs = explicit_paths if explicit_paths else ([] if (not claimed_only or has_repo_wide) else list(claimed_scopes))
    cmd = ["git", "status", "--short", "--branch"]
    if pathspecs:
        cmd.extend(["--", *pathspecs])

    try:
        t_git = time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=proj["root"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        lines = proc.stdout.splitlines()
        changed_count = sum(1 for ln in lines if ln.strip() and not ln.startswith("## "))
        _step(ctx, "git_inspect", "git status --short --branch", target=proj["key"], status="ok" if proc.returncode == 0 else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=f"lines={len(lines)} changed={changed_count}")
        _audit(ctx, "git_status", proj["key"], ",".join(pathspecs[:3]) or ".", "read", proc.returncode == 0)
        out: dict[str, Any] = {
            "ok": proc.returncode == 0,
            "project": proj["key"],
            "isolationMode": proj.get("isolationMode", "direct"),
            "claimedOnly": claimed_only,
            "changedCount": changed_count,
            "output": proc.stdout.strip() or "(clean)",
            "error": proc.stderr.strip() if proc.returncode != 0 else "",
        }
        if claimed_only:
            out["claimedTaskIds"] = claimed_tids
            out["claimedScopes"] = claimed_scopes
        if pathspecs:
            out["filteredPaths"] = pathspecs
        return out
    except Exception as exc:
        return {"ok": False, "error": f"git status 执行失败: {exc}"}


def exec_git_diff(args: dict[str, Any], ctx) -> dict[str, Any]:
    rel_arg = str(args.get("path") or "")
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    claimed_only = bool(args.get("claimedOnly", False))
    proj, err = _resolve_project(ctx, args.get("project", ""), write=False, tool="git_diff", rel_path=rel_arg, workspace_mode=ws_mode, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_posix = ""
    if rel_arg and rel_arg != ".":
        _, rel_posix, path_err = _resolve_safe_path(proj["root"], rel_arg, allow_root=True)
        if path_err:
            return {"ok": False, "error": path_err}

    explicit_paths: list[str] = []
    raw_paths = args.get("paths")
    if isinstance(raw_paths, list):
        for item in raw_paths[:100]:
            raw_p = str(item or "").strip()
            if not raw_p:
                continue
            _, clean_rel, p_err = _resolve_safe_path(proj["root"], raw_p, allow_root=True)
            if p_err:
                return {"ok": False, "error": p_err}
            if clean_rel and clean_rel not in explicit_paths:
                explicit_paths.append(clean_rel)

    claimed_scopes: list[str] = []
    claimed_tids: list[int] = []
    if claimed_only:
        claimed_scopes, claimed_tids, sc_err = _resolve_claimed_scopes(ctx, proj["key"], proj["root"], task_id=task_id)
        if sc_err:
            return {"ok": False, "error": sc_err}
        if rel_posix and not _scope_covers_path(claimed_scopes, rel_posix):
            return {"ok": False, "error": f"指定路径 '{rel_posix}' 不在当前任务认领范围内"}
        for ep in explicit_paths:
            if not _scope_covers_path(claimed_scopes, ep):
                return {"ok": False, "error": f"指定路径 '{ep}' 不在当前任务认领范围内"}

    pathspecs: list[str] = []
    if rel_posix:
        pathspecs.append(rel_posix)
    for ep in explicit_paths:
        if ep not in pathspecs:
            pathspecs.append(ep)
    if not pathspecs and claimed_only:
        has_repo_wide = any(sc in (".", "*") for sc in claimed_scopes)
        pathspecs = [] if has_repo_wide else list(claimed_scopes)

    cmd = ["git", "diff"]
    if bool(args.get("staged", False)):
        cmd.append("--cached")
    if pathspecs:
        cmd.extend(["--", *pathspecs])
    max_chars = max(1000, min(int(args.get("maxChars") or 24000), 60000))
    try:
        t_git = time.perf_counter()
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
        target_label = rel_posix or (",".join(pathspecs[:3]) if pathspecs else ".")
        _step(ctx, "git_inspect", "git diff", target=target_label, status="ok" if proc.returncode == 0 else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=f"chars={len(out)} truncated={truncated}")
        _audit(ctx, "git_diff", proj["key"], target_label, "read", proc.returncode == 0)
        res: dict[str, Any] = {
            "ok": proc.returncode == 0,
            "project": proj["key"],
            "isolationMode": proj.get("isolationMode", "direct"),
            "claimedOnly": claimed_only,
            "path": rel_posix or ".",
            "truncated": truncated,
            "diff": out or "(no diff)",
            "error": proc.stderr.strip() if proc.returncode != 0 else "",
        }
        if claimed_only:
            res["claimedTaskIds"] = claimed_tids
            res["claimedScopes"] = claimed_scopes
        if pathspecs:
            res["filteredPaths"] = pathspecs
        return res
    except Exception as exc:
        return {"ok": False, "error": f"git diff 执行失败: {exc}"}
