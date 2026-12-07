"""任务板低开销自愈与探测引擎：按需指纹短路 + 窄范围 Git 探测 + 事件驱动后台守护。

设计要点：
1. 零锁阻塞：所有 git 子进程与文件 stat 探测在 board.lock 之外执行，绝不阻塞 HTTP/SSE/MCP 读写。
2. 低资源占用：无活跃任务时后台守护线程完全休眠（0 CPU / 0 IO）；有活跃任务时先用
   .git/HEAD + 当前分支 ref + packed-refs + .git/index + scope 文件的 os.stat 指纹短路，
   无变动不拉起 git 子进程；确需核验时仅对活跃任务的窄 scope 批量跑一次 git status，绝不扫全仓。
3. 精准收敛：除进程退出 / 租约到期 / 超时干净外，新增「scope 已有新提交且工作区干净」与
   「独立 worktree 已清理」探测，并修复多项目、非源码路径（tools/docs/tests）及部署联动匹配盲区。
4. 保护长任务与独占锁：关联 queued/running 后台 Run、显式 long_running 与 exclusive 独占锁严格豁免。
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any

from . import env_compat, worktree_mgr
from .client_family import client_family
from .store_helpers import display_path, norm_project

LONG_RUNNING_KINDS = frozenset({"long_running", "long-running", "backfill", "batch"})

# 可通过环境变量微调（优先 ALLHARNESS_BOARD_*，回退 FLOWOPS_BOARD_*；测试可覆写模块常量）
COMMIT_DONE_QUIET_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_COMMIT_DONE_QUIET_SEC", "FLOWOPS_BOARD_COMMIT_DONE_QUIET_SEC", default=45.0, minimum=5.0
)
COMMIT_DONE_SETTLE_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_COMMIT_DONE_SETTLE_SEC", "FLOWOPS_BOARD_COMMIT_DONE_SETTLE_SEC", default=25.0, minimum=5.0
)
WORKTREE_GONE_QUIET_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_WORKTREE_GONE_QUIET_SEC", "FLOWOPS_BOARD_WORKTREE_GONE_QUIET_SEC", default=60.0, minimum=10.0
)
WATCH_INTERVAL_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_WATCH_INTERVAL_SEC", "FLOWOPS_BOARD_WATCH_INTERVAL_SEC", default=5.0, minimum=1.0
)
WATCH_SLOW_RECHECK_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_WATCH_SLOW_RECHECK_SEC", "FLOWOPS_BOARD_WATCH_SLOW_RECHECK_SEC", default=30.0, minimum=10.0
)
ORPHAN_WT_GC_INTERVAL_SEC = 300.0
ORPHAN_WT_MAX_IDLE_SEC = 1800.0
WORKTREE_PRUNE_INTERVAL_SEC = env_compat.env_float(
    "ALLHARNESS_BOARD_WORKTREE_PRUNE_INTERVAL_SEC", "FLOWOPS_BOARD_WORKTREE_PRUNE_INTERVAL_SEC", default=600.0, minimum=10.0
)
WATCH_IDLE_TIMEOUT_SEC = 300.0
PROBE_SNAPSHOT_TTL_SEC = 20.0

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_MAX_CACHE_ENTRIES = 256
_WT_PRUNE_LOCK = threading.Lock()


def active_run_task_ids(board) -> set[int]:
    """返回当前关联有 queued/running 后台 Run 的任务 ID 集合。"""
    storage = getattr(board, "storage", None)
    if storage is None:
        return set()
    fn = getattr(storage, "active_run_task_ids", None)
    if callable(fn):
        try:
            return {int(x) for x in (fn() or ())}
        except Exception:
            return set()
    active_fn = getattr(storage, "active_runs", None)
    if callable(active_fn):
        try:
            out: set[int] = set()
            for r in active_fn() or ():
                if not isinstance(r, dict):
                    continue
                tid = r.get("taskId")
                if tid is None:
                    tid = r.get("task_id")
                if tid is not None:
                    out.add(int(tid))
            return out
        except Exception:
            return set()
    return set()


def is_long_running_task(t: dict, live_run_ids: set[int] | None = None) -> bool:
    """判定是否为受保护的长任务：显式长任务类型/标记，或当前有活跃后台 Run。"""
    tid = t.get("id")
    if live_run_ids and tid is not None:
        try:
            if int(tid) in live_run_ids:
                return True
        except (TypeError, ValueError):
            pass
    kind = str(t.get("kind") or "").strip().lower()
    if kind in LONG_RUNNING_KINDS:
        return True
    return bool(t.get("long_running") or t.get("longRunning"))


def _has_custom_dirty_scope(board) -> bool:
    """检测测试或调用方是否覆盖/mock 了 board._dirty_scope，若覆盖则尊重其返回值。"""
    return "_dirty_scope" in getattr(board, "__dict__", {})


def cached_dirty_scope(board, ttl_sec: float = 15.0):
    """兼容旧路径/单测 mock：带内存缓存的脏文件集。"""
    now = time.time()
    if not _has_custom_dirty_scope(board):
        cached_at = getattr(board, "_dirty_cache_at", 0.0)
        if now - cached_at < ttl_sec and hasattr(board, "_dirty_cache_val"):
            return board._dirty_cache_val
    dirty = board._dirty_scope()
    val = set(dirty) if dirty is not None else None
    if not _has_custom_dirty_scope(board):
        board._dirty_cache_at = now
        board._dirty_cache_val = val
    return val


def scope_is_clean(scope: list[str], dirty_set) -> bool:
    if dirty_set is None or not scope:
        return False
    from .store import _claimed
    scope_set = set(scope)
    return not any(_claimed(d, scope_set) for d in dirty_set)


def _norm_rel(path: str) -> str:
    text = str(path or "").replace("\\", "/").strip().strip('"')
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def _scope_overlaps_dirty(task_scope: list[str], dirty_paths: set[str]) -> bool:
    """判断任意 dirty 路径是否命中任务 scope（支持文件精确匹配与目录前缀互相包含）。"""
    norm_scope = [_norm_rel(p).lower() for p in task_scope if _norm_rel(p)]
    if not norm_scope:
        return False
    for raw in dirty_paths:
        d = _norm_rel(raw).lower()
        if not d:
            continue
        for s in norm_scope:
            if d == s or d.startswith(s + "/") or s.startswith(d + "/"):
                return True
    return False


def _resolve_git_dirs(root: Path) -> tuple[Path, Path] | None:
    """解析仓库的 (git_dir, common_dir)，兼容标准 .git 目录与 linked worktree .git 文件。"""
    dot_git = root / ".git"
    try:
        if dot_git.is_dir():
            return dot_git, dot_git
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lower().startswith("gitdir:"):
                rel = raw.split(":", 1)[1].strip()
                gdir = Path(rel)
                if not gdir.is_absolute():
                    gdir = (root / gdir).resolve()
                if not gdir.is_dir():
                    return None
                common = gdir
                cm_file = gdir / "commondir"
                if cm_file.is_file():
                    cm_raw = cm_file.read_text(encoding="utf-8", errors="replace").strip()
                    if cm_raw:
                        cpath = Path(cm_raw)
                        common = cpath if cpath.is_absolute() else (gdir / cpath).resolve()
                return gdir, common
    except OSError:
        return None
    return None


def _stat_sig(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, 0)


def _git_stamps(root: Path) -> tuple[tuple, tuple] | None:
    """零子进程读取 (commit_stamp, index_stamp)；git commit/checkout/add 必引起变化。"""
    dirs = _resolve_git_dirs(root)
    if dirs is None:
        return None
    git_dir, common_dir = dirs
    head_file = git_dir / "HEAD"
    head_sig = _stat_sig(head_file)
    head_ref = ""
    ref_sig = (0, 0)
    try:
        head_txt = head_file.read_text(encoding="utf-8", errors="replace").strip()
        if head_txt.startswith("ref:"):
            head_ref = head_txt.split(":", 1)[1].strip()
            if head_ref:
                ref_sig = _stat_sig(common_dir / head_ref)
        else:
            head_ref = head_txt[:40]
    except OSError:
        pass
    packed_sig = _stat_sig(common_dir / "packed-refs")
    index_sig = _stat_sig(git_dir / "index")
    commit_stamp = (head_ref, head_sig, ref_sig, packed_sig)
    return commit_stamp, index_sig


def _worktree_scope_stamp(root: Path, scope_paths: list[str]) -> tuple[tuple, bool]:
    """对活跃任务声明的 scope 路径做轻量 stat 聚合，返回 (stamp, has_dir)。"""
    entries: list[tuple] = []
    has_dir = False
    for rel in sorted(set(scope_paths))[:48]:
        target = root / rel
        try:
            st = target.stat()
            if target.is_dir():
                has_dir = True
                entries.append((rel, "d", int(st.st_mtime_ns)))
            else:
                entries.append((rel, "f", int(st.st_size), int(st.st_mtime_ns)))
        except OSError:
            entries.append((rel, "m", 0))
    return tuple(entries), has_dir


def _run_git(root: Path, args: list[str], timeout: float = 4.0) -> tuple[bool, str]:
    if not shutil.which("git"):
        return False, ""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode == 0, proc.stdout or ""
    except Exception:
        return False, ""


def _git_status_for_paths(root: Path, paths: list[str]) -> set[str] | None:
    """窄范围只读 git status：使用 --no-optional-locks 避免争抢 .git/index.lock 或改写 index mtime。"""
    clean_paths = [p for p in dict.fromkeys(_norm_rel(x) for x in paths) if p]
    if not clean_paths:
        return set()
    ok, raw = _run_git(
        root,
        ["--no-optional-locks", "status", "--porcelain=v1", "-z", "-uall", "--", *clean_paths],
        timeout=4.0,
    )
    if not ok:
        return None
    dirty: set[str] = set()
    tokens = raw.split("\0")
    idx = 0
    n = len(tokens)
    while idx < n:
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        x, y = entry[0], entry[1]
        rel = _norm_rel(entry[3:])
        if x == "!" and y == "!":
            continue
        if rel:
            dirty.add(rel)
        if x in ("R", "C") and idx < n:
            orig = _norm_rel(tokens[idx])
            idx += 1
            if orig:
                dirty.add(orig)
    return dirty


def _git_latest_commit_for_paths(root: Path, paths: list[str], since_ts: float) -> tuple[str, float] | None:
    """窄范围 git log -n 1：检测任务创建后 scope 内是否有真实新提交。"""
    clean_paths = [p for p in dict.fromkeys(_norm_rel(x) for x in paths) if p]
    if not clean_paths or since_ts <= 0:
        return None
    since_epoch = max(0, int(since_ts - 5.0))
    ok, raw = _run_git(
        root,
        ["log", "-n1", "--no-show-signature", "--format=%h%x1f%ct", f"--since=@{since_epoch}", "--", *clean_paths],
        timeout=4.0,
    )
    if not ok:
        return None
    line = raw.strip().splitlines()[0] if raw.strip() else ""
    if "\x1f" not in line:
        return None
    short_hash, ts_text = line.split("\x1f", 1)
    try:
        commit_ts = float(ts_text.strip())
    except (TypeError, ValueError):
        return None
    if commit_ts < since_ts - 2.0:
        return None
    return short_hash.strip(), commit_ts


class RepoProbeCache:
    """线程安全的按仓库窄 scope 探测缓存，靠 stat 指纹短路避免重复拉起 git 子进程。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status_cache: dict[tuple, tuple[float, set[str] | None]] = {}
        self._commit_cache: dict[tuple, tuple[str, float] | None] = {}
        self.git_status_calls = 0
        self.git_log_calls = 0
        self.stat_skips = 0

    def status_for_scope(self, root: Path, scope_paths: list[str], *, force: bool = False) -> tuple[set[str] | None, tuple | None]:
        stamps = _git_stamps(root)
        if stamps is None:
            return None, None
        commit_stamp, index_stamp = stamps
        wt_stamp, has_dir = _worktree_scope_stamp(root, scope_paths)
        key = (str(root), tuple(sorted(set(scope_paths))))
        sig = (commit_stamp, index_stamp, wt_stamp)
        now = time.monotonic()
        with self._lock:
            hit = self._status_cache.get((key, sig))
            if not force and hit is not None:
                cached_at, cached_val = hit
                # 单文件 scope 靠 stat 100% 感知改动，可缓存更久；目录 scope 定期复核防深层新文件
                max_age = WATCH_SLOW_RECHECK_SEC if has_dir else max(60.0, WATCH_SLOW_RECHECK_SEC * 2)
                if now - cached_at < max_age:
                    self.stat_skips += 1
                    return (set(cached_val) if cached_val is not None else None), commit_stamp
        dirty = _git_status_for_paths(root, scope_paths)
        post_stamps = _git_stamps(root)
        if post_stamps is not None:
            commit_stamp, index_stamp = post_stamps
            sig = (commit_stamp, index_stamp, wt_stamp)
        with self._lock:
            self.git_status_calls += 1
            if len(self._status_cache) >= _MAX_CACHE_ENTRIES:
                self._status_cache.clear()
            self._status_cache[(key, sig)] = (now, set(dirty) if dirty is not None else None)
        return dirty, commit_stamp

    def latest_commit(
        self,
        root: Path,
        scope_paths: list[str],
        since_ts: float,
        commit_stamp: tuple | None,
        *,
        force: bool = False,
    ) -> tuple[str, float] | None:
        if commit_stamp is None:
            stamps = _git_stamps(root)
            if stamps is None:
                return None
            commit_stamp = stamps[0]
        key = (str(root), commit_stamp, tuple(sorted(set(scope_paths))), int(since_ts // 10))
        with self._lock:
            if not force and key in self._commit_cache:
                self.stat_skips += 1
                return self._commit_cache[key]
        res = _git_latest_commit_for_paths(root, scope_paths, since_ts)
        with self._lock:
            self.git_log_calls += 1
            if len(self._commit_cache) >= _MAX_CACHE_ENTRIES:
                self._commit_cache.clear()
            self._commit_cache[key] = res
        return res


def _get_probe_cache(board) -> RepoProbeCache:
    cache = getattr(board, "_repo_probe_cache", None)
    if cache is None:
        cache = RepoProbeCache()
        board._repo_probe_cache = cache
    return cache


def _resolve_task_repo_and_scope(board, task: dict, project_roots: dict[str, Path]) -> tuple[Path | None, list[str], bool]:
    """解析任务的 (真实仓库根目录, 仓库相对 scope 列表, 独立 worktree 是否已删除)。"""
    raw_scope = list(task.get("scope") or [])
    wt_raw = str(task.get("worktree") or "").strip()
    default_root = Path(getattr(board, "repo_root", Path.cwd())).expanduser().resolve()
    proj = norm_project(task.get("project") or "") or getattr(board, "default_project", "default")
    base_root = project_roots.get(proj) or default_root

    wt_missing = False
    target_root: Path | None = base_root
    if wt_raw:
        wt_path = Path(wt_raw)
        if not wt_path.is_absolute():
            wt_path = (base_root / wt_path)
        try:
            wt_resolved = wt_path.expanduser().resolve()
        except OSError:
            wt_resolved = wt_path
        if wt_resolved.is_dir():
            target_root = wt_resolved
        elif wt_resolved != base_root:
            wt_missing = True
            target_root = None

    rel_paths: list[str] = []
    for raw in raw_scope:
        shown = display_path(str(raw or ""))
        rel = _norm_rel(shown)
        if not rel or rel.startswith("_abs/"):
            continue
        if rel not in rel_paths:
            rel_paths.append(rel)
    return target_root, rel_paths, wt_missing


def _project_roots_map(board) -> dict[str, Path]:
    out: dict[str, Path] = {}
    default_proj = getattr(board, "default_project", "default")
    default_root = Path(getattr(board, "repo_root", Path.cwd())).expanduser().resolve()
    out[default_proj] = default_root
    storage = getattr(board, "storage", None)
    if storage is not None and hasattr(storage, "list_projects"):
        try:
            for row in storage.list_projects() or ():
                key = norm_project(row.get("key") or "")
                rp = str(row.get("rootPath") or row.get("root_path") or "").strip()
                if key and rp:
                    p = Path(rp).expanduser()
                    if p.is_dir():
                        out[key] = p.resolve()
        except Exception:
            pass
    return out


def get_worktree_heal_summary(board) -> dict[str, Any]:
    """读取最近一次失效 worktree prune 与孤儿巡检状态摘要。"""
    existing = getattr(board, "_worktree_heal_summary", None)
    if isinstance(existing, dict):
        return dict(existing)
    return {
        "ok": True,
        "throttled": False,
        "checkedAt": 0.0,
        "prunedCount": 0,
        "prunedTotal": int(getattr(board, "_wt_pruned_total", 0) or 0),
        "orphanCount": 0,
        "managedOrphanCount": 0,
        "externalOrphanCount": 0,
        "orphanWorktrees": [],
    }


def prune_stale_worktrees(
    board,
    *,
    force: bool = False,
    tasks: list[dict[str, Any]] | None = None,
    interval_sec: float | None = None,
) -> dict[str, Any]:
    """安全清理磁盘目录已不存在的幽灵 git worktree 注册记录，并统计孤儿 worktree 摘要（节流默认 600s）。

    严格安全边界：仅执行 `git worktree prune --expire now` 清除已丢失目录的 `.git/worktrees/*` 元数据，
    绝不删除磁盘上仍存在的任何目录（尤其保护外部或含未提交修改的目录）。
    """
    min_gap = max(0.0, float(WORKTREE_PRUNE_INTERVAL_SEC if interval_sec is None else interval_sec))
    now_mono = time.monotonic()
    with _WT_PRUNE_LOCK:
        last_mono = float(getattr(board, "_last_wt_prune_mono", 0.0) or 0.0)
        if not force and last_mono > 0.0 and (now_mono - last_mono) < min_gap:
            cached = get_worktree_heal_summary(board)
            cached["throttled"] = True
            return cached
        board._last_wt_prune_mono = now_mono

    if tasks is None:
        with board.lock:
            active_tasks = [
                {
                    "id": t.get("id"),
                    "title": t.get("title"),
                    "status": t.get("status"),
                    "agent": t.get("agent"),
                    "project": t.get("project"),
                    "worktree": t.get("worktree"),
                }
                for t in board.state.get("tasks", ())
                if t.get("status") in ("active", "waiting")
            ]
    else:
        active_tasks = list(tasks)

    roots_map = _project_roots_map(board)
    seen_roots: set[str] = set()
    unique_roots: list[Path] = []
    for cand_root in roots_map.values():
        try:
            resolved = Path(cand_root).resolve()
        except OSError:
            continue
        norm_key = os.path.normcase(str(resolved))
        if norm_key not in seen_roots:
            seen_roots.add(norm_key)
            unique_roots.append(resolved)

    total_pruned = 0
    total_orphans = 0
    managed_orphans = 0
    external_orphans = 0
    orphan_items: list[dict[str, Any]] = []
    has_git = bool(shutil.which("git"))

    for root in unique_roots:
        dirs = _resolve_git_dirs(root)
        if dirs is None:
            continue
        _, common_dir = dirs
        wt_admin = common_dir / "worktrees"
        before_entries: set[str] = set()
        if wt_admin.is_dir():
            try:
                before_entries = {p.name for p in wt_admin.iterdir() if p.is_dir()}
            except OSError:
                before_entries = set()

        pruned_here = 0
        try:
            from . import worktree_api, worktree_heal
            ghost_res = worktree_heal.heal_stale_locked_ghosts(
                root, dry_run=False, pending_paths=worktree_api.pending_worktree_paths(),
            )
            pruned_here += int(ghost_res.get("count") or 0)
        except Exception:
            pass
        if has_git and before_entries:
            try:
                proc = subprocess.run(
                    ["git", "worktree", "prune", "-v", "--expire", "now"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5.0,
                    creationflags=_CREATE_NO_WINDOW,
                )
                after_entries: set[str] = set()
                if wt_admin.is_dir():
                    try:
                        after_entries = {p.name for p in wt_admin.iterdir() if p.is_dir()}
                    except OSError:
                        after_entries = before_entries
                pruned_by_dir = len(before_entries - after_entries)
                pruned_by_out = sum(
                    1 for ln in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines()
                    if "removing worktrees/" in ln.strip().lower()
                )
                if proc.returncode == 0:
                    pruned_here = max(pruned_here, pruned_by_dir, pruned_by_out)
            except Exception:
                pass

        total_pruned += pruned_here
        if pruned_here > 0 or force:
            try:
                worktree_mgr.invalidate_list_cache(root)
            except Exception:
                pass
            try:
                from . import mcp_fs
                mcp_fs.invalidate_worktree_cache(root)
            except Exception:
                pass

        try:
            wt_rows = worktree_mgr.list_worktrees(root, tasks=active_tasks, include_stats=False)
        except Exception:
            wt_rows = []
        for row in wt_rows:
            if row.get("isMain") or not row.get("orphan"):
                continue
            total_orphans += 1
            is_managed = bool(row.get("managed"))
            if is_managed:
                managed_orphans += 1
            else:
                external_orphans += 1
            if len(orphan_items) < 10:
                orphan_items.append({
                    "name": row.get("name") or "",
                    "path": row.get("path") or "",
                    "branch": row.get("branch") or "",
                    "source": row.get("source") or "",
                    "managed": is_managed,
                    "exists": bool(row.get("exists", True)),
                })

    now_ts = time.time()
    prev_summary = getattr(board, "_worktree_heal_summary", None) or {}
    prev_orphans = int(prev_summary.get("orphanCount", 0) or 0)
    with _WT_PRUNE_LOCK:
        pruned_total = int(getattr(board, "_wt_pruned_total", 0) or 0) + total_pruned
        board._wt_pruned_total = pruned_total
        summary = {
            "ok": True,
            "throttled": False,
            "checkedAt": round(now_ts, 3),
            "prunedCount": total_pruned,
            "prunedTotal": pruned_total,
            "orphanCount": total_orphans,
            "managedOrphanCount": managed_orphans,
            "externalOrphanCount": external_orphans,
            "orphanWorktrees": orphan_items,
        }
        board._worktree_heal_summary = summary

    if total_pruned > 0 or (total_orphans > 0 and total_orphans != prev_orphans):
        try:
            board.log(
                f"worktree-auto-heal pruned={total_pruned} orphans={total_orphans} "
                f"(managed={managed_orphans}, external={external_orphans})"
            )
        except Exception:
            pass
        emit_fn = getattr(board, "_emit", None)
        if callable(emit_fn):
            try:
                emit_fn(
                    "worktree_heal",
                    agent="board",
                    harness="board",
                    outcome="warn" if total_orphans > 0 else "ok",
                    reason=f"检测到孤儿worktree({total_orphans})" if total_orphans > 0 else "清理幽灵worktree注册",
                    detail=f"pruned={total_pruned} orphans={total_orphans}",
                )
            except Exception:
                pass
    return summary


def collect_probe_snapshot(
    board,
    *,
    force: bool = False,
    task_ids: set[int] | None = None,
    stale_after: float = 600.0,
) -> dict[int, dict[str, Any]]:
    """在 board.lock 之外批量探测活跃任务的 git 干净态与提交锚点（按仓库合并路径，零锁阻塞）。"""
    now = time.time()
    with board.lock:
        raw_tasks = [
            {
                "id": int(t.get("id") or 0),
                "status": t.get("status"),
                "mode": t.get("mode"),
                "intent": t.get("intent") or "edit",
                "kind": t.get("kind") or "dev",
                "long_running": bool(t.get("long_running") or t.get("longRunning")),
                "project": t.get("project") or board.default_project,
                "worktree": t.get("worktree") or "",
                "scope": list(t.get("scope") or []),
                "created_at": float(t.get("created_at") or now),
                "updated_at": float(t.get("updated_at") or now),
                "beat_at": float(t.get("beat_at") or t.get("updated_at") or t.get("created_at") or now),
                "expires_at": float(t.get("expires_at") or 0),
                "pid": t.get("pid"),
                "host": t.get("host") or "",
            }
            for t in board.state["tasks"]
            if t.get("status") in ("active", "waiting")
            and (task_ids is None or int(t.get("id") or 0) in task_ids)
        ]

    if not raw_tasks:
        board._probe_snapshot = {}
        board._probe_snapshot_at = now
        if task_ids is None and not _has_custom_dirty_scope(board) and not _watcher_running(board):
            prune_stale_worktrees(board, force=False, tasks=[])
        return {}

    live_run_ids = active_run_task_ids(board)
    snapshot: dict[int, dict[str, Any]] = {}

    if _has_custom_dirty_scope(board):
        dirty_set = cached_dirty_scope(board)
        for t in raw_tasks:
            tid = t["id"]
            snapshot[tid] = {
                "clean": scope_is_clean(t["scope"], dirty_set),
                "commitHash": "",
                "commitTs": 0.0,
                "worktreeMissing": False,
                "probedAt": now,
            }
        board._probe_snapshot = snapshot
        board._probe_snapshot_at = now
        return snapshot

    project_roots = _project_roots_map(board)
    cache = _get_probe_cache(board)

    # 按仓库分组，把同一仓库下需要探测的活跃任务 scope 合并成一次窄范围 git status
    grouped: dict[Path, list[tuple[dict, list[str]]]] = {}
    for t in raw_tasks:
        tid = t["id"]
        if tid in live_run_ids:
            continue
        root, rel_scope, wt_missing = _resolve_task_repo_and_scope(board, t, project_roots)
        if wt_missing:
            snapshot[tid] = {
                "clean": True,
                "commitHash": "",
                "commitTs": 0.0,
                "worktreeMissing": True,
                "probedAt": now,
            }
            continue
        if root is None or not rel_scope:
            continue
        # 只要满足「可能进入完成/超时判定或强制探测」，就纳入本次分组探测
        beat_age = now - t["beat_at"]
        created_age = now - t["created_at"]
        need_probe = (
            force
            or task_ids is not None
            or t["expires_at"] <= now
            or bool(t["pid"])
            or beat_age >= min(COMMIT_DONE_QUIET_SEC, float(stale_after))
            or (created_age >= COMMIT_DONE_QUIET_SEC and t["mode"] != "exclusive")
        )
        if not need_probe:
            continue
        grouped.setdefault(root, []).append((t, rel_scope))

    for root, entries in grouped.items():
        merged_paths: list[str] = []
        for _t, rels in entries:
            for p in rels:
                if p not in merged_paths:
                    merged_paths.append(p)
        dirty_set, commit_stamp = cache.status_for_scope(root, merged_paths, force=force)
        for t, rels in entries:
            tid = t["id"]
            clean = None if dirty_set is None else (not _scope_overlaps_dirty(rels, dirty_set))
            commit_hash = ""
            commit_ts = 0.0
            # 仅在工作区已干净、非独占、非长任务、非只读且达到冷静期时才查 git log（带 commit_stamp 缓存）
            if (
                clean is True
                and t["status"] == "active"
                and t["mode"] != "exclusive"
                and t["intent"] != "read"
                and not is_long_running_task(t, live_run_ids)
                and (force or (now - t["beat_at"]) >= COMMIT_DONE_QUIET_SEC)
            ):
                hit = cache.latest_commit(root, rels, t["created_at"], commit_stamp, force=force)
                if hit is not None:
                    commit_hash, commit_ts = hit
            snapshot[tid] = {
                "clean": clean,
                "commitHash": commit_hash,
                "commitTs": commit_ts,
                "worktreeMissing": False,
                "probedAt": now,
            }

    if task_ids is None:
        board._probe_snapshot = snapshot
        board._probe_snapshot_at = now
        if not _has_custom_dirty_scope(board) and not _watcher_running(board):
            prune_stale_worktrees(board, force=False)
    else:
        existing = dict(getattr(board, "_probe_snapshot", None) or {})
        existing.update(snapshot)
        board._probe_snapshot = existing
        board._probe_snapshot_at = now
    return snapshot


def _probe_for_task_sync(board, t: dict, project_roots: dict[str, Path] | None = None) -> dict[str, Any]:
    """无后台 watcher 场景（如单测直接调用）下的单任务同步精准探测。"""
    now = time.time()
    if _has_custom_dirty_scope(board):
        dirty_set = cached_dirty_scope(board)
        return {
            "clean": scope_is_clean(t.get("scope") or [], dirty_set),
            "commitHash": "",
            "commitTs": 0.0,
            "worktreeMissing": False,
            "probedAt": now,
        }
    roots = project_roots if project_roots is not None else _project_roots_map(board)
    root, rels, wt_missing = _resolve_task_repo_and_scope(board, t, roots)
    if wt_missing:
        return {"clean": True, "commitHash": "", "commitTs": 0.0, "worktreeMissing": True, "probedAt": now}
    if root is None or not rels:
        return {"clean": False, "commitHash": "", "commitTs": 0.0, "worktreeMissing": False, "probedAt": now}
    cache = _get_probe_cache(board)
    dirty_set, commit_stamp = cache.status_for_scope(root, rels, force=False)
    clean = None if dirty_set is None else (not _scope_overlaps_dirty(rels, dirty_set))
    commit_hash = ""
    commit_ts = 0.0
    if (
        clean is True
        and t.get("status") == "active"
        and t.get("mode") != "exclusive"
        and (t.get("intent") or "edit") != "read"
        and not is_long_running_task(t)
    ):
        created_at = float(t.get("created_at") or now)
        hit = cache.latest_commit(root, rels, created_at, commit_stamp, force=False)
        if hit is not None:
            commit_hash, commit_ts = hit
    return {
        "clean": clean,
        "commitHash": commit_hash,
        "commitTs": commit_ts,
        "worktreeMissing": False,
        "probedAt": now,
    }


def _watcher_running(board) -> bool:
    watcher = getattr(board, "_reap_watcher", None)
    return bool(watcher is not None and watcher.is_running())


def mark_auto_done(board, t: dict, reason: str, now: float) -> None:
    t["status"] = "done"
    t["closed_at"] = now
    t["updated_at"] = now
    t["result"] = "done"
    t["expire_reason"] = reason
    t["note"] = ((t.get("note") or "") + f" [自动收工:{reason}]")[:400]
    rec = board.state["agents"].get(t.get("agent") or "")
    if rec is not None:
        rec["done"] = int(rec.get("done") or 0) + 1
    board.log(f"auto-done#{t['id']} agent={t.get('agent')} why={reason}")
    board._emit("reap", agent=t.get("agent"), task_id=t["id"], outcome="auto_done", reason=reason)


def reap_tasks(
    board,
    stale_after: int,
    host: str,
    pid_alive_fn,
    *,
    probe_snapshot: dict[int, dict[str, Any]] | None = None,
    allow_sync_probe: bool = True,
) -> int:
    """回收或自动收敛任务：
    - 关联有 queued/running 后台 Run 的任务豁免回收，并自动续租防掉线误判；
    - 进程退出 / 租约到期且工作区干净 → 自动 done，否则 expired；
    - 非独占非长任务的 edit 任务：若 scope 已有新提交且工作区已干净并过冷静期 → 自动 done；
    - 绑定独立 worktree 且目录已删除并过冷静期 → 自动 done；
    - 超时无心跳且工作区干净 → 自动 done。

    在线上已启动 BoardReapWatcher 时，请求热路径只消费锁外预采快照（零子进程阻塞）；
    若快照缺失则轻戳 watcher 异步刷新。
    """
    now = time.time()
    live_run_ids = active_run_task_ids(board)
    n = 0

    snap = probe_snapshot
    if snap is None:
        cached_at = float(getattr(board, "_probe_snapshot_at", 0.0) or 0.0)
        if now - cached_at <= PROBE_SNAPSHOT_TTL_SEC and hasattr(board, "_probe_snapshot"):
            snap = getattr(board, "_probe_snapshot") or {}
        else:
            snap = {}

    can_sync = allow_sync_probe and (_has_custom_dirty_scope(board) or not _watcher_running(board))
    project_roots: dict[str, Path] | None = None
    need_async_poke = False

    def _get_probe(task_row: dict) -> dict[str, Any] | None:
        nonlocal project_roots, need_async_poke
        tid_val = int(task_row.get("id") or 0)
        info = snap.get(tid_val)
        if info is not None:
            return info
        if can_sync:
            if project_roots is None and not _has_custom_dirty_scope(board):
                project_roots = _project_roots_map(board)
            info = _probe_for_task_sync(board, task_row, project_roots)
            snap[tid_val] = info
            return info
        need_async_poke = True
        return None

    for t in board.state["tasks"]:
        if t.get("status") not in ("active", "waiting"):
            continue
        tid = int(t.get("id") or 0)
        if tid in live_run_ids:
            if t.get("status") == "active":
                beat = float(t.get("beat_at") or t.get("updated_at") or 0)
                expires = float(t.get("expires_at") or 0)
                if (now - beat) > max(60.0, stale_after * 0.5) or (expires - now) < 600:
                    ttl_sec = max(3600, int(t.get("ttl") or 60) * 60)
                    t["beat_at"] = now
                    t["updated_at"] = now
                    t["expires_at"] = max(expires, now + ttl_sec)
            continue

        beat = float(t.get("beat_at") or t.get("updated_at") or t.get("created_at") or now)
        created = float(t.get("created_at") or beat)
        beat_age = now - beat
        created_age = now - created
        is_stale = beat_age > stale_after
        long_running = is_long_running_task(t, live_run_ids)

        hard_reason = ""
        if float(t.get("expires_at") or 0) <= now:
            hard_reason = "排队超时" if t.get("status") == "waiting" else "租约到期"
        elif t.get("pid") and (t.get("host") or host) == host and not pid_alive_fn(t.get("pid")):
            hard_reason = "进程已退出"

        if hard_reason:
            can_done = (
                t.get("status") == "active"
                and t.get("mode") != "exclusive"
                and bool(t.get("scope"))
            )
            if can_done:
                info = _get_probe(t)
                # 只有存在真实新提交（或 worktree 已拆除）且工作区干净时才记 done；否则如实记 expired 以便接管
                if info and info.get("clean") is True and (info.get("commitHash") or info.get("worktreeMissing")):
                    suffix = f"({info['commitHash']})" if info.get("commitHash") else ""
                    mark_auto_done(board, t, f"{hard_reason}且已提交{suffix}工作区干净", now)
                    n += 1
                    continue
            t["status"] = "expired"
            t["closed_at"] = now
            t["updated_at"] = now
            t["result"] = "expired"
            t["expire_reason"] = hard_reason
            t["note"] = ((t.get("note") or "") + f" [自动回收:{hard_reason}]")[:400]
            n += 1
            board.log(f"reap#{t['id']} agent={t.get('agent')} mode={t.get('mode')} why={hard_reason}")
            board._emit("reap", agent=t.get("agent"), task_id=t["id"], outcome="auto_fixed", reason=hard_reason)
            continue

        # 非硬到期路径：独占锁与长任务不做静默自动收工
        if t.get("status") != "active" or t.get("mode") == "exclusive" or long_running:
            continue

        # 通道 1：独立 worktree 已被清理（分支合并拆除）
        if str(t.get("worktree") or "").strip() and beat_age >= WORKTREE_GONE_QUIET_SEC:
            info = _get_probe(t)
            if info and info.get("worktreeMissing"):
                mark_auto_done(board, t, "关联worktree已清理", now)
                n += 1
                continue

        # 通道 2：只读评审/调研任务不产生 commit，超过 STALE_AFTER 无活动自动收工
        if (t.get("intent") or "edit") == "read" and is_stale and created_age > stale_after:
            from . import liveness as _liveness
            if _liveness.is_task_verified_working(board, tid):
                continue
            mark_auto_done(board, t, "只读任务超时无活动自动收工", now)
            n += 1
            continue

        if not t.get("scope"):
            continue

        # 通道 3：edit 任务在创建后 scope 内已有新 git commit、已过短冷静期且当前 scope 完全干净
        if (
            (t.get("intent") or "edit") != "read"
            and beat_age >= COMMIT_DONE_QUIET_SEC
            and created_age >= COMMIT_DONE_QUIET_SEC
        ):
            info = _get_probe(t)
            if info and info.get("clean") is True and info.get("commitHash"):
                commit_ts = float(info.get("commitTs") or 0.0)
                if commit_ts >= created - 2.0 and (now - commit_ts) >= COMMIT_DONE_SETTLE_SEC:
                    mark_auto_done(board, t, f"scope已提交({info['commitHash']})且工作区干净", now)
                    n += 1
                    continue

    if need_async_poke:
        watcher = getattr(board, "_reap_watcher", None)
        if watcher is not None:
            watcher.poke()

    if n:
        board._grant_next_locked()
        board._break_cycles_locked()
    return n


def reap_stale_clean_blockers(board, blockers: list[dict], stale_after: int) -> int:
    """在冲突拦截前回收已超时且 scope 干净的非独占阻塞者（复用精准多项目/非源码探测）。"""
    now = time.time()
    live_run_ids = active_run_task_ids(board)
    cands = [
        b for b in blockers
        if b.get("mode") != "exclusive"
        and not is_long_running_task(b, live_run_ids)
        and (now - float(b.get("beat_at") or b.get("updated_at") or now)) > stale_after
    ]
    if not cands:
        return 0
    project_roots = None if _has_custom_dirty_scope(board) else _project_roots_map(board)
    reaped = 0
    for b in cands:
        info = _probe_for_task_sync(board, b, project_roots)
        if info.get("clean") is True:
            if info.get("commitHash"):
                mark_auto_done(board, b, f"已提交({info['commitHash']})且超时无心跳", now)
            else:
                b["status"] = "expired"
                b["closed_at"] = now
                b["updated_at"] = now
                b["result"] = "expired"
                b["expire_reason"] = "超时无心跳且工作区干净（自动交接）"
                b["note"] = ((b.get("note") or "") + " [自动回收:超时无心跳且工作区干净]")[:400]
                board.log(f"reap#{b['id']} agent={b.get('agent')} mode={b.get('mode')} why=stale_clean_handoff")
                board._emit("reap", agent=b.get("agent"), task_id=b["id"], outcome="auto_fixed", reason="stale_clean_handoff")
            reaped += 1
    return reaped


def heal_old_agent_tasks(board, agent: str, project: str, title: str, scope: list[str], now: float) -> int:
    """同一 agent 开启新任务时，自动收尾名下旧任务：
    - 超过 2 分钟无心跳且工作区已干净；或
    - 已产生新 commit 且工作区已干净（只需超过 15 秒，快速收敛连续任务切换）。
    长任务（kind=long_running 等）或关联有 queued/running 后台 Run 的任务豁免。
    """
    live_run_ids = active_run_task_ids(board)
    cands = [
        t for t in board.state["tasks"]
        if t.get("status") == "active" and t.get("agent") == agent
        and t.get("mode") != "exclusive" and t.get("project") == project
        and not is_long_running_task(t, live_run_ids)
        and (t.get("title") != title or set(t.get("scope") or []) != set(scope))
        and (now - float(t.get("beat_at") or t.get("updated_at") or now)) > 15
    ]
    if not cands:
        return 0

    project_roots = None if _has_custom_dirty_scope(board) else _project_roots_map(board)
    healed = 0
    for ot in cands:
        beat_age = now - float(ot.get("beat_at") or ot.get("updated_at") or now)
        info = _probe_for_task_sync(board, ot, project_roots)
        if not info.get("clean"):
            continue
        if info.get("commitHash"):
            mark_auto_done(board, ot, f"同agent开启新任务且旧scope已提交({info['commitHash']})", now)
            healed += 1
        elif beat_age > 120:
            mark_auto_done(board, ot, "同agent开启新任务且旧scope已干净", now)
            healed += 1
    if healed:
        board._grant_next_locked()
        board._save(event_type="reap", actor="board", payload={"autoDone": healed})
    return healed


def _participant_families(participants: list[dict]) -> set[str]:
    fams: set[str] = set()
    for p in participants or []:
        if not isinstance(p, dict):
            continue
        c = p.get("client") if isinstance(p.get("client"), dict) else {}
        for raw in (c.get("harness"), p.get("harness"), p.get("agent"), p.get("requester")):
            val = str(raw or "").strip()
            if not val:
                continue
            fam = client_family(val)
            if fam and fam != "other":
                fams.add(fam)
    return fams


def _task_family(t: dict) -> str:
    c = t.get("client") if isinstance(t.get("client"), dict) else {}
    for raw in (t.get("active_harness"), c.get("harness"), t.get("agent")):
        val = str(raw or "").strip()
        if not val:
            continue
        fam = client_family(val)
        if fam and fam != "other":
            return fam
    return ""


def complete_by_deploy(
    board,
    round_id: int | None,
    participants: list[dict],
    *,
    only_clean: bool = False,
    reason_prefix: str = "",
) -> int:
    """部署轮次 done（或 noop 检查通过）时联动收工：将已覆盖或干净的 active 任务自动标为 done。

    修复点：
    1. 兼容 participant 的 agent 与历史 requester 字段；
    2. 支持 harness 家族匹配 + scope 重叠（解决 deployq='antigravity' vs board='antigravity-quiet-tapir'）；
    3. 锁外刷新精确 scope 探测，豁免独占锁、活跃 Run 与显式长任务。
    """
    agents = {
        str(p.get("agent") or p.get("requester") or "").strip()
        for p in (participants or [])
        if isinstance(p, dict) and (p.get("agent") or p.get("requester"))
    }
    part_families = _participant_families(participants or [])
    deploy_scopes: list[str] = []
    for p in (participants or []):
        if isinstance(p, dict):
            for s in (p.get("scope") or []):
                rel = _norm_rel(display_path(str(s or "")))
                if rel and rel not in deploy_scopes:
                    deploy_scopes.append(rel)
    if not agents and not deploy_scopes and not part_families:
        return 0

    from .store import _lock_overlap
    now = time.time()
    live_run_ids = active_run_task_ids(board)

    # 先锁外收集活跃任务精准干净态快照（避免持锁跑 git）
    with board.lock:
        cand_ids = {
            int(t.get("id") or 0)
            for t in board.state["tasks"]
            if t.get("status") == "active"
            and t.get("mode") != "exclusive"
            and int(t.get("id") or 0) not in live_run_ids
            and not is_long_running_task(t, live_run_ids)
        }
    if not cand_ids:
        return 0
    snap = collect_probe_snapshot(board, force=True, task_ids=cand_ids)

    with board.lock:
        closed_ids: list[int] = []
        reason = reason_prefix or (f"发布#{round_id}完成自动收工" if round_id else "发布检查完成且工作区已干净")
        for t in board.state["tasks"]:
            tid = int(t.get("id") or 0)
            if tid not in cand_ids or t.get("status") != "active" or t.get("mode") == "exclusive":
                continue
            if tid in live_run_ids or is_long_running_task(t, live_run_ids):
                continue
            t_agent = str(t.get("agent") or "").strip()
            t_scope_raw = t.get("scope") or []
            t_scope_disp = [_norm_rel(display_path(str(s or ""))) for s in t_scope_raw if _norm_rel(display_path(str(s or "")))]
            info = snap.get(tid) or {}
            clean = info.get("clean") is True
            covered = bool(t_scope_disp and deploy_scopes and _lock_overlap(t_scope_disp, deploy_scopes))
            exact_agent = bool(t_agent and t_agent in agents)
            same_family = bool(_task_family(t) and _task_family(t) in part_families)

            if only_clean:
                matched = clean and (exact_agent or (same_family and covered) or covered)
            else:
                matched = (
                    (exact_agent and (clean or covered))
                    or (same_family and covered)
                    or (covered and clean)
                )
            if matched:
                mark_auto_done(board, t, reason, now)
                closed_ids.append(t["id"])
        if closed_ids:
            board._grant_next_locked()
            board._save(
                event_type="close",
                actor="deployq",
                payload={"roundId": round_id, "autoDone": closed_ids},
            )
        return len(closed_ids)


class BoardReapWatcher:
    """事件驱动 + 自适应休眠的后台轻量探测器。

    - 无 active/waiting 任务时完全阻塞在 Event.wait()，0 CPU / 0 磁盘 stat / 0 git 子进程；
    - 有活跃任务时每 interval_sec（默认 5s）在锁外以 stat 指纹驱动按需窄范围 git 探测；
    - 一旦收敛任何任务立刻调用 board._save() 推进 revision，毫秒级通过 SSE 推送所有前端。
    """

    def __init__(self, board, *, interval_sec: float | None = None, stale_after: int = 600, host: str = "", pid_alive_fn=None) -> None:
        self.board = board
        self.interval_sec = max(0.5, float(interval_sec if interval_sec is not None else WATCH_INTERVAL_SEC))
        self.stale_after = int(stale_after)
        self.host = host
        self.pid_alive_fn = pid_alive_fn
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._ticks = 0
        self._healed_total = 0
        self._orphan_gc_total = 0
        self._last_orphan_gc_mono = 0.0
        self._last_radar_mono = 0.0
        self._last_tick_ms = 0.0
        self._idle = True

    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        with self._lock:
            if self.is_running():
                return
            self._stop.clear()
            self._wake.clear()
            t = threading.Thread(target=self._loop, name="board-reap-watcher", daemon=True)
            self._thread = t
            t.start()

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._stop.set()
            self._wake.set()
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def poke(self) -> None:
        self._wake.set()

    def _has_open_tasks(self) -> bool:
        with self.board.lock:
            for t in self.board.state["tasks"]:
                if t.get("status") in ("active", "waiting"):
                    return True
        return False

    def run_once(self, *, force: bool = False) -> int:
        with self._run_lock:
            t0 = time.monotonic()
            snapshot = collect_probe_snapshot(self.board, force=force, stale_after=float(self.stale_after))
            from . import liveness as _liveness
            _liveness.refresh_board_liveness(self.board, force=force, pid_alive_fn=self.pid_alive_fn)
            healed = 0
            tasks_snapshot: list[dict[str, Any]] = []
            due_gc = force or self._last_orphan_gc_mono <= 0.0 or (t0 - self._last_orphan_gc_mono) >= ORPHAN_WT_GC_INTERVAL_SEC
            last_prune_mono = float(getattr(self.board, "_last_wt_prune_mono", 0.0) or 0.0)
            due_prune = force or last_prune_mono <= 0.0 or (t0 - last_prune_mono) >= WORKTREE_PRUNE_INTERVAL_SEC
            radar_repo = getattr(self.board, "repo_root", None)
            from . import worktree_lifecycle, worktree_policy
            radar_interval = float(worktree_policy.load_worktree_policy(radar_repo).get("radarIntervalSec") or 300) if radar_repo else 300.0
            due_radar = force or self._last_radar_mono <= 0.0 or (t0 - self._last_radar_mono) >= radar_interval
            with self.board.lock:
                healed = reap_tasks(
                    self.board,
                    self.stale_after,
                    self.host,
                    self.pid_alive_fn,
                    probe_snapshot=snapshot,
                    allow_sync_probe=False,
                )
                if healed:
                    self.board._save(event_type="reap", actor="board", payload={"autoHealed": True, "count": healed})
                if due_gc or due_prune or due_radar:
                    tasks_snapshot = [
                        {
                            "id": t.get("id"),
                            "title": t.get("title"),
                            "status": t.get("status"),
                            "agent": t.get("agent"),
                            "project": t.get("project"),
                            "worktree": t.get("worktree"),
                            "scope": t.get("fullScope") or t.get("scope"),
                        }
                        for t in self.board.state["tasks"]
                        if t.get("status") in ("active", "waiting")
                    ]
            if due_prune:
                try:
                    prune_stale_worktrees(self.board, force=force, tasks=tasks_snapshot)
                except Exception as exc:
                    try:
                        self.board.log(f"worktree-prune-error: {type(exc).__name__}: {exc}")
                    except Exception:
                        pass
            gc_cleaned = 0
            if due_gc:
                self._last_orphan_gc_mono = time.monotonic()
                try:
                    from . import worktree_heal, worktree_api
                    heal_sum = worktree_heal.auto_heal_board_worktrees(
                        self.board,
                        dry_run=False,
                        mode="safe",
                        pending_paths=worktree_api.pending_worktree_paths(),
                        path_lock_fn=worktree_api._path_lock,
                        is_active_path_fn=lambda p: worktree_api.is_active_worktree_path(self.board, p),
                    )
                    gc_cleaned = int(heal_sum.get("removedCount") or 0)
                except Exception as exc:
                    try:
                        self.board.log(f"orphan-worktree-gc-error: {type(exc).__name__}: {exc}")
                    except Exception:
                        pass
            if due_radar and radar_repo:
                self._last_radar_mono = time.monotonic()
                try:
                    from . import worktree_auto, worktree_heal, worktree_ports
                    _, _, radar_roots = worktree_heal._collect_board_tasks_and_roots(self.board)
                    mem = worktree_policy.ConflictMemory(getattr(self.board, "dir", None))
                    port_paths: set[str] = set()
                    try:
                        all_rows = [
                            row
                            for rr in radar_roots
                            if (rr / ".git").exists()
                            for row in worktree_mgr.list_worktrees(rr, include_stats=False)
                        ]
                        for pt in worktree_ports.attribute_ports_to_worktrees(all_rows, strict=False):
                            if pt.get("worktreePath"):
                                port_paths.add(str(pt["worktreePath"]))
                    except Exception:
                        pass
                    def_proj = getattr(self.board, "default_project", "default")
                    roots_map = worktree_auto.all_project_roots(self.board)
                    proj_by_root = {worktree_mgr._norm_path(p): k for k, p in roots_map.items()}
                    for rr in radar_roots:
                        if not (rr / ".git").exists():
                            continue
                        p_key = proj_by_root.get(worktree_mgr._norm_path(rr), "")
                        rr_tasks = (
                            worktree_auto.filter_tasks_for_project(tasks_snapshot, p_key, def_proj)
                            if p_key
                            else tasks_snapshot
                        )
                        worktree_lifecycle.scan_radar(
                            rr,
                            rr_tasks,
                            memory=mem,
                            notify=lambda tid, msg: self.board.say(tid, "worktree-radar", msg),
                            auto_sync=True,
                            active_port_paths=port_paths,
                        )
                except Exception as exc:
                    try:
                        self.board.log(f"worktree-radar-error: {type(exc).__name__}: {exc}")
                    except Exception:
                        pass
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            with self._lock:
                self._ticks += 1
                self._healed_total += healed
                self._orphan_gc_total += gc_cleaned
                self._last_tick_ms = round(elapsed_ms, 2)
            return healed

    def _loop(self) -> None:
        last_run = 0.0
        while not self._stop.is_set():
            try:
                if not self._has_open_tasks():
                    with self._lock:
                        self._idle = True
                    prune_stale_worktrees(self.board, force=False, tasks=[])
                    now_idle = time.monotonic()
                    if self._last_orphan_gc_mono <= 0.0 or (now_idle - self._last_orphan_gc_mono) >= ORPHAN_WT_GC_INTERVAL_SEC:
                        self._last_orphan_gc_mono = now_idle
                        try:
                            from . import worktree_heal, worktree_api
                            worktree_heal.auto_heal_board_worktrees(
                                self.board,
                                dry_run=False,
                                mode="safe",
                                pending_paths=worktree_api.pending_worktree_paths(),
                                path_lock_fn=worktree_api._path_lock,
                                is_active_path_fn=lambda p: worktree_api.is_active_worktree_path(self.board, p),
                            )
                        except Exception:
                            pass
                    self._wake.wait(timeout=WATCH_IDLE_TIMEOUT_SEC)
                    self._wake.clear()
                    continue
                with self._lock:
                    self._idle = False
                # 对高频 poke 做轻量最小间隔防抖，避免连环事件打满 CPU
                min_gap = min(0.5, self.interval_sec * 0.5)
                since_last = time.monotonic() - last_run
                if last_run > 0 and since_last < min_gap:
                    if self._stop.wait(timeout=min_gap - since_last):
                        break
                self.run_once(force=False)
                last_run = time.monotonic()
            except Exception as exc:
                try:
                    self.board.log(f"watcher-error: {type(exc).__name__}: {exc}")
                except Exception:
                    pass
            self._wake.wait(timeout=self.interval_sec)
            self._wake.clear()

    def stats(self) -> dict[str, Any]:
        cache = _get_probe_cache(self.board)
        wt_heal = get_worktree_heal_summary(self.board)
        with self._lock:
            return {
                "running": self.is_running(),
                "idle": self._idle,
                "intervalSec": self.interval_sec,
                "ticks": self._ticks,
                "healedTotal": self._healed_total,
                "orphanWorktreesCleaned": self._orphan_gc_total,
                "ghostWorktreesPruned": int(wt_heal.get("prunedTotal", 0) or 0),
                "orphanWorktreeCount": int(wt_heal.get("orphanCount", 0) or 0),
                "worktreeHeal": wt_heal,
                "lastTickMs": self._last_tick_ms,
                "gitStatusCalls": cache.git_status_calls,
                "gitLogCalls": cache.git_log_calls,
                "statSkips": cache.stat_skips,
            }
