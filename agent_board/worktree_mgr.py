"""Zero-dependency Git Worktree lifecycle manager for Agent Board.

Provides lightweight physical workspace isolation, setup hooks (symlinks/copies/commands),
external/orphan worktree discovery, clean diff inspection, conflict-checked integration,
and safe cleanup using only the Python standard library.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

from . import env_compat
from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SAFE_WT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_POOL_WARM_PREFIX = "_pool-warm-"
_MAX_PATCH_CHARS = 24_000
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[str, threading.RLock] = {}
_INTEGRATE_REPO_LOCKS_GUARD = threading.Lock()
_INTEGRATE_REPO_LOCKS: dict[str, threading.RLock] = {}
_POOL_REPLENISH_GUARD = threading.Lock()
_POOL_REPLENISH_THREADS: dict[str, threading.Thread] = {}
_LIST_CACHE_LOCK = threading.Lock()
_LIST_CACHE: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}
_LIST_CACHE_TTL_SEC = 10.0


def invalidate_list_cache(repo_root: str | Path | None = None) -> None:
    """Drop cached `list_worktrees` entries after worktree mutations."""
    with _LIST_CACHE_LOCK:
        if repo_root is None:
            _LIST_CACHE.clear()
            return
        key_prefix = _norm_path(repo_root)
        for k in [k for k in _LIST_CACHE if k[0] == key_prefix]:
            _LIST_CACHE.pop(k, None)


def git_repo_lock(repo_root: str | Path) -> threading.RLock:
    """Per-repository reentrant lock to serialize Git index/worktree mutations."""
    key = _norm_path(repo_root)
    with _REPO_LOCKS_GUARD:
        lk = _REPO_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _REPO_LOCKS[key] = lk
        return lk


def integrate_repo_lock(repo_root: str | Path) -> threading.RLock:
    """Per-repository lock serializing mutating worktree integrations without blocking fork/claim."""
    key = _norm_path(repo_root)
    with _INTEGRATE_REPO_LOCKS_GUARD:
        lk = _INTEGRATE_REPO_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _INTEGRATE_REPO_LOCKS[key] = lk
        return lk


def wait_pool_replenish(repo_root: str | Path, timeout: float = 5.0) -> None:
    """Wait for any background warm-pool replenishment thread for `repo_root` to finish."""
    key = _norm_path(repo_root)
    with _POOL_REPLENISH_GUARD:
        th = _POOL_REPLENISH_THREADS.get(key)
    if th is not None and th.is_alive():
        th.join(timeout=max(0.1, float(timeout)))


def _norm_path(p: str | Path) -> str:
    try:
        resolved = str(Path(p).resolve())
    except OSError:
        resolved = str(p)
    return os.path.normcase(resolved).replace("\\", "/").rstrip("/")


def _git(
    repo_root: str | Path,
    args: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: int = 20,
    input_bytes: bytes | None = None,
    read_only: bool = True,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    env = os.environ.copy()
    if read_only:
        env["GIT_OPTIONAL_LOCKS"] = "0"
    if extra_env:
        env.update(extra_env)
    cmd = ["git", "-c", "core.quotepath=false", "-C", str(cwd or repo_root), *args]
    if read_only:
        try:
            proc = subprocess.run(
                cmd, input=input_bytes, capture_output=True, timeout=timeout,
                env=env, creationflags=_CREATE_NO_WINDOW,
            )
            return proc.returncode, proc.stdout or b"", proc.stderr or b""
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, b"", str(exc).encode("utf-8", errors="replace")

    with git_repo_lock(repo_root):
        for attempt in range(3):
            try:
                proc = subprocess.run(
                    cmd, input=input_bytes, capture_output=True, timeout=timeout,
                    env=env, creationflags=_CREATE_NO_WINDOW,
                )
                err = proc.stderr or b""
                if proc.returncode != 0 and attempt < 2 and (b"index.lock" in err or b"Unable to create" in err):
                    time.sleep(0.08 * (attempt + 1))
                    continue
                return proc.returncode, proc.stdout or b"", err
            except (OSError, subprocess.SubprocessError) as exc:
                return 1, b"", str(exc).encode("utf-8", errors="replace")
        return 1, b"", b"git command failed after retries"


def _git_text(
    repo_root: str | Path,
    args: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: int = 20,
    read_only: bool = True,
) -> tuple[int, str, str]:
    code, out, err = _git(repo_root, args, cwd=cwd, timeout=timeout, read_only=read_only)
    return code, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


def _classify_worktree(repo_root: Path, wt_path: Path, is_main: bool) -> tuple[str, bool]:
    if is_main:
        return "main", False
    norm = _norm_path(wt_path)
    root_norm = _norm_path(repo_root)
    managed_root = _norm_path(repo_root / ".agents" / "worktrees")
    if norm.startswith(managed_root + "/"):
        return "board", True
    if "/.claude/worktrees/" in norm or norm.endswith("/.claude/worktrees"):
        return "claude", False
    if "/.cursor/worktrees/" in norm or norm.endswith("/.cursor/worktrees"):
        return "cursor", False
    codex_home = str(os.environ.get("CODEX_HOME") or "").strip()
    if "/.codex/worktrees/" in norm or norm.endswith("/.codex/worktrees") or "/codex-data/" in norm:
        return "codex", False
    if codex_home:
        ch_norm = _norm_path(codex_home)
        if norm.startswith(ch_norm + "/"):
            return "codex", False
    if not norm.startswith(root_norm + "/"):
        try:
            tmp_norm = _norm_path(tempfile.gettempdir())
        except Exception:
            tmp_norm = ""
        if (tmp_norm and norm.startswith(tmp_norm + "/")) or norm.startswith("/tmp/") or "/appdata/local/temp/" in norm:
            return "temp", False
    return "external", False


def _resolve_common_git_dir(repo_root: Path) -> Path | None:
    c_gd, out_gd, _ = _git_text(repo_root, ["rev-parse", "--git-common-dir"], timeout=6)
    if c_gd == 0 and out_gd.strip():
        gd = Path(out_gd.strip())
        if not gd.is_absolute():
            gd = (repo_root / gd).resolve()
        return gd
    cand = repo_root / ".git"
    return cand if cand.is_dir() else None


def _admin_worktree_map(repo_root: Path) -> dict[str, dict[str, Any]]:
    common_dir = _resolve_common_git_dir(repo_root)
    if not common_dir:
        return {}
    wt_admin = common_dir / "worktrees"
    if not wt_admin.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        entries = list(wt_admin.iterdir())
    except OSError:
        return {}
    for entry in entries:
        if not entry.is_dir():
            continue
        gitdir_file = entry / "gitdir"
        if not gitdir_file.is_file():
            continue
        try:
            raw_gd = gitdir_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not raw_gd:
            continue
        gd_path = Path(raw_gd)
        if not gd_path.is_absolute():
            gd_path = (entry / gd_path).resolve()
        wt_dir = gd_path.parent if gd_path.name == ".git" else gd_path
        locked_file = entry / "locked"
        is_locked = locked_file.is_file()
        lock_reason = ""
        lock_mtime = 0.0
        if is_locked:
            try:
                lock_reason = locked_file.read_text(encoding="utf-8", errors="replace").strip()
                lock_mtime = locked_file.stat().st_mtime
            except OSError:
                pass
        out[_norm_path(wt_dir)] = {
            "adminDir": str(entry),
            "adminName": entry.name,
            "locked": is_locked,
            "lockReason": lock_reason,
            "lockMtime": lock_mtime,
        }
    return out


def _parse_porcelain(repo_root: Path) -> list[dict[str, Any]]:
    code, out, _ = _git_text(repo_root, ["worktree", "list", "--porcelain"], timeout=10)
    if code != 0 or not out.strip():
        return []
    admin_map = _admin_worktree_map(repo_root)
    items: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}

    def _flush() -> None:
        if not cur.get("path"):
            return
        meta = admin_map.get(_norm_path(cur["path"]))
        if meta:
            cur["adminDir"] = meta["adminDir"]
            cur["adminName"] = meta["adminName"]
            if meta.get("locked") and not cur.get("locked"):
                cur["locked"] = True
                cur["lockReason"] = meta.get("lockReason") or ""
            cur["lockMtime"] = float(meta.get("lockMtime") or 0.0)
        items.append(cur.copy())

    for line in out.splitlines():
        if not line.strip():
            _flush()
            cur = {}
            continue
        if line.startswith("worktree "):
            cur["path"] = line[9:].strip()
        elif line.startswith("HEAD "):
            cur["head"] = line[5:].strip()[:12]
        elif line.startswith("branch "):
            ref = line[7:].strip()
            cur["branchRef"] = ref
            cur["branch"] = ref.removeprefix("refs/heads/")
        elif line == "bare":
            cur["bare"] = True
        elif line == "detached":
            cur["detached"] = True
        elif line == "locked":
            cur["locked"] = True
            cur["lockReason"] = ""
        elif line.startswith("locked "):
            cur["locked"] = True
            cur["lockReason"] = line[7:].strip()
        elif line.startswith("prunable"):
            cur["prunable"] = True
    _flush()
    return items


def _build_task_map(root: Path, tasks: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    task_map: dict[str, list[dict[str, Any]]] = {}
    for t in tasks or ():
        wt_val = str(t.get("worktree") or "").strip()
        if not wt_val:
            continue
        wt_p = Path(wt_val)
        if not wt_p.is_absolute():
            wt_p = root / wt_p
        key = _norm_path(wt_p)
        task_map.setdefault(key, []).append({
            "id": t.get("id"),
            "title": str(t.get("title") or "")[:80],
            "status": str(t.get("status") or ""),
            "agent": str(t.get("agent") or ""),
        })
    return task_map


def _attach_tasks_to_rows(rows: list[dict[str, Any]], task_map: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for base in rows:
        item = dict(base)
        if item.get("isMain"):
            item["linkedTaskIds"] = []
            item["linkedTasks"] = []
            item["pooled"] = False
            item["orphan"] = False
            item["clientHistory"] = False
            item["idleSec"] = 0.0
            item["autoAction"] = "main"
        else:
            p_norm = _norm_path(item["path"])
            is_pool = Path(item["path"]).name.startswith((_POOL_WARM_PREFIX, "_verify-"))
            is_client_history = item.get("source") == "codex"
            linked = list(task_map.get(p_norm, []))
            linked_ids = [int(t["id"]) for t in linked if t.get("id") is not None]
            item["linkedTaskIds"] = linked_ids
            item["linkedTasks"] = linked
            item["pooled"] = is_pool
            item["clientHistory"] = is_client_history
            item["orphan"] = (not is_pool) and (len(linked_ids) == 0) and (not is_client_history)
            idle_sec = 0.0
            if item.get("exists", True):
                try:
                    idle_sec = max(0.0, time.time() - Path(item["path"]).stat().st_mtime)
                except OSError:
                    idle_sec = 0.0
            item["idleSec"] = round(idle_sec, 1)
            if is_client_history:
                auto_action = "ignore_client_history"
            elif not item["orphan"]:
                auto_action = "active_linked"
            elif item.get("unregistered"):
                auto_action = "auto_reclaim_zombie"
            elif item.get("prunable") or not item.get("exists", True):
                auto_action = "auto_prune_missing"
            elif item.get("source") == "temp":
                auto_action = (
                    "auto_reclaim_temp"
                    if (int(item.get("dirtyCount") or 0) == 0 or (item.get("locked") and item.get("lockReason") == "initializing" and idle_sec >= 600.0))
                    else "manual_review"
                )
            elif item.get("managed"):
                if int(item.get("dirtyCount") or 0) == 0 and int(item.get("aheadCount") or 0) == 0:
                    auto_action = "auto_reclaim_clean"
                elif idle_sec >= 1800.0:
                    auto_action = "archive_and_reclaim"
                else:
                    auto_action = "wait_grace"
            else:
                auto_action = "manual_review"
            item["autoAction"] = auto_action
        out.append(item)
    return out


def list_worktrees(
    repo_root: str | Path,
    *,
    tasks: list[dict[str, Any]] | None = None,
    include_stats: bool = True,
) -> list[dict[str, Any]]:
    root = Path(repo_root).resolve()
    root_norm = _norm_path(root)
    task_map = _build_task_map(root, tasks)
    cache_key = (root_norm, bool(include_stats))
    now_mono = time.monotonic()
    with _LIST_CACHE_LOCK:
        cached = _LIST_CACHE.get(cache_key)
        if cached is not None and (now_mono - cached[0]) <= _LIST_CACHE_TTL_SEC:
            return _attach_tasks_to_rows(cached[1], task_map)

    raw_items = _parse_porcelain(root)
    if not raw_items:
        return [{"name": "repo-root", "path": str(root), "branch": "", "source": "main", "managed": False, "isMain": True, "orphan": False, "linkedTaskIds": [], "linkedTasks": []}]

    main_branch = ""
    for idx, entry in enumerate(raw_items):
        p_norm = _norm_path(entry["path"])
        if idx == 0 or p_norm == root_norm:
            main_branch = str(entry.get("branch") or "")
            break

    enriched: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for idx, entry in enumerate(raw_items):
        wt_path = Path(entry["path"])
        p_norm = _norm_path(wt_path)
        seen_paths.add(p_norm)
        is_main = idx == 0 or p_norm == root_norm
        source, managed = _classify_worktree(root, wt_path, is_main)
        if is_main:
            label = "repo-root"
        elif source == "board":
            label = f"worktree:{wt_path.name}"
        else:
            label = f"{source}:{wt_path.name}"
        enriched.append({
            "name": label,
            "path": str(wt_path),
            "branch": str(entry.get("branch") or ""),
            "head": str(entry.get("head") or ""),
            "detached": bool(entry.get("detached")),
            "locked": bool(entry.get("locked")),
            "lockReason": str(entry.get("lockReason") or ""),
            "lockMtime": float(entry.get("lockMtime") or 0.0),
            "adminDir": str(entry.get("adminDir") or ""),
            "adminName": str(entry.get("adminName") or ""),
            "unregistered": False,
            "ephemeral": source == "temp",
            "prunable": bool(entry.get("prunable")),
            "exists": wt_path.is_dir(),
            "isMain": is_main,
            "source": source,
            "managed": managed,
            "dirtyCount": 0,
            "aheadCount": 0,
            "behindCount": 0,
        })

    managed_dir = root / ".agents" / "worktrees"
    if managed_dir.is_dir():
        try:
            for child in sorted(managed_dir.iterdir()):
                if not child.is_dir():
                    continue
                if child.name.startswith((_POOL_WARM_PREFIX, "_verify-")):
                    continue
                c_norm = _norm_path(child)
                if c_norm in seen_paths:
                    continue
                seen_paths.add(c_norm)
                dirty_est = 0
                try:
                    dirty_est = sum(1 for _i, _x in zip(range(200), child.iterdir()) if _x.name != ".git")
                except OSError:
                    dirty_est = 0
                enriched.append({
                    "name": f"worktree:{child.name}",
                    "path": str(child),
                    "branch": "",
                    "head": "",
                    "detached": False,
                    "locked": False,
                    "lockReason": "",
                    "lockMtime": 0.0,
                    "adminDir": "",
                    "adminName": "",
                    "unregistered": True,
                    "ephemeral": False,
                    "prunable": False,
                    "exists": True,
                    "isMain": False,
                    "source": "board",
                    "managed": True,
                    "dirtyCount": dirty_est,
                    "aheadCount": 0,
                    "behindCount": 0,
                })
        except OSError:
            pass

    if include_stats:
        def _probe_stats(row: dict[str, Any]) -> None:
            if not row["exists"] or row["prunable"] or row.get("unregistered"):
                return
            c_st, out_st, _ = _git_text(root, ["--no-optional-locks", "status", "--porcelain=v1"], cwd=row["path"], timeout=6)
            if c_st == 0:
                row["dirtyCount"] = len([ln for ln in out_st.splitlines() if ln.strip()])
            if not row["isMain"] and main_branch:
                if row["branch"] and row["branch"] != main_branch:
                    c_lr, out_lr, _ = _git_text(
                        root, ["--no-optional-locks", "rev-list", "--left-right", "--count", f"{main_branch}...HEAD"], cwd=row["path"], timeout=6,
                    )
                    parts = out_lr.strip().split()
                    if c_lr == 0 and len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                        row["behindCount"] = int(parts[0])
                        row["aheadCount"] = int(parts[1])
                else:
                    c_bh, out_bh, _ = _git_text(
                        root, ["--no-optional-locks", "rev-list", "--count", f"HEAD..{main_branch}"], cwd=row["path"], timeout=6,
                    )
                    if c_bh == 0 and out_bh.strip().isdigit():
                        row["behindCount"] = int(out_bh.strip())

        if len(enriched) <= 1:
            for row in enriched:
                _probe_stats(row)
        else:
            with ThreadPoolExecutor(max_workers=min(8, len(enriched))) as pool:
                list(pool.map(_probe_stats, enriched))

    with _LIST_CACHE_LOCK:
        _LIST_CACHE[cache_key] = (time.monotonic(), [dict(r) for r in enriched])
    return _attach_tasks_to_rows(enriched, task_map)


def _safe_rel(base: Path, rel: str) -> Path | None:
    raw = str(rel or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ".." in Path(raw).parts:
        return None
    cand = (base / raw).resolve()
    try:
        cand.relative_to(base.resolve())
    except ValueError:
        return None
    return cand


_MAX_SHARED_DIRS = 100


def _load_worktreeinclude_patterns(repo_root: Path) -> list[str]:
    """Read .worktreeinclude patterns (gitignored env/secret files to copy into new worktrees)."""
    inc = repo_root / ".worktreeinclude"
    if not inc.is_file():
        return []
    out: list[str] = []
    try:
        for raw in inc.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            norm = line.replace("\\", "/")
            if norm.startswith("./"):
                norm = norm[2:]
            if not norm or norm.startswith("/") or ":" in norm or ".." in Path(norm).parts or norm == ".git" or norm.startswith(".git/"):
                continue
            out.append(norm)
    except OSError:
        return []
    return out[:200]


def _validate_shared_dirs(repo_root: Path, dirs: list[Any]) -> list[str]:
    """Validate sharedDirectories (cap 100; reject ., .., .git, absolute, or tracked paths)."""
    valid: list[str] = []
    for raw in dirs[:_MAX_SHARED_DIRS]:
        rel = str(raw or "").strip().replace("\\", "/").strip("/")
        if not rel or rel in (".", "..") or rel.startswith("/") or ".." in Path(rel).parts:
            continue
        if rel == ".git" or rel.startswith(".git/"):
            continue
        c_ign, _, _ = _git_text(repo_root, ["check-ignore", "-q", rel], timeout=5)
        if c_ign == 0:
            valid.append(rel)
    return valid


def _run_setup_hook(repo_root: Path, wt_path: Path, setup_hook: str = "") -> list[dict[str, Any]]:
    log: list[dict[str, Any]] = []
    cfg_path = env_compat.resolve_workspace_config_file(repo_root, "worktree-setup.json")
    cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception as exc:
            log.append({"action": "config", "target": str(cfg_path), "ok": False, "detail": str(exc)})

    # 1) Symlinks
    for rel in cfg.get("symlinks") or ():
        src = _safe_rel(repo_root, str(rel))
        dst = _safe_rel(wt_path, str(rel))
        if not src or not dst or not src.exists() or dst.exists():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if os.name == "nt" and src.is_dir():
                res = subprocess.run(
                    ["cmd.exe", "/c", "mklink", "/J", str(dst), str(src)],
                    capture_output=True, text=True, timeout=10,
                    stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
                )
                ok = res.returncode == 0
                detail = (res.stdout or res.stderr or "").strip()[:200]
            else:
                os.symlink(src, dst, target_is_directory=src.is_dir())
                ok = True
                detail = "symlinked"
            log.append({"action": "symlink", "target": str(rel), "ok": ok, "detail": detail})
        except OSError as exc:
            log.append({"action": "symlink", "target": str(rel), "ok": False, "detail": str(exc)})

    # 2) Validated gitignored sharedDirectories
    for rel in _validate_shared_dirs(repo_root, list(cfg.get("sharedDirectories") or ())):
        src = _safe_rel(repo_root, rel)
        dst = _safe_rel(wt_path, rel)
        if not src or not dst or not src.is_dir() or dst.exists():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                res = subprocess.run(
                    ["cmd.exe", "/c", "mklink", "/J", str(dst), str(src)],
                    capture_output=True, text=True, timeout=10,
                    stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
                )
                ok = res.returncode == 0
            else:
                os.symlink(src, dst, target_is_directory=True)
                ok = True
            log.append({"action": "shared_dir", "target": rel, "ok": ok, "detail": "linked" if ok else "failed"})
        except OSError as exc:
            log.append({"action": "shared_dir", "target": rel, "ok": False, "detail": str(exc)})

    # 3) .worktreeinclude + explicit copies (capped at 500 files, skipping .git/node_modules)
    copy_targets: list[str] = []
    for pat in _load_worktreeinclude_patterns(repo_root):
        if len(copy_targets) >= 500:
            break
        if any(ch in pat for ch in ("*", "?", "[")):
            try:
                for m in repo_root.glob(pat):
                    if len(copy_targets) >= 500:
                        break
                    if not m.is_file():
                        continue
                    try:
                        rel_m = str(m.relative_to(repo_root)).replace("\\", "/")
                    except ValueError:
                        continue
                    parts_m = Path(rel_m).parts
                    if ".git" in parts_m or "node_modules" in parts_m:
                        continue
                    copy_targets.append(rel_m)
            except Exception as exc:
                log.append({"action": "worktreeinclude_glob", "target": pat[:120], "ok": False, "detail": str(exc)[:200]})
        else:
            copy_targets.append(pat)
    for rel in cfg.get("copies") or ():
        copy_targets.append(str(rel))
    seen_copies: set[str] = set()
    for rel in copy_targets:
        if rel in seen_copies:
            continue
        seen_copies.add(rel)
        src = _safe_rel(repo_root, str(rel))
        dst = _safe_rel(wt_path, str(rel))
        if not src or not dst or not src.is_file() or dst.exists():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            log.append({"action": "copy", "target": str(rel), "ok": True, "detail": "copied"})
        except OSError as exc:
            log.append({"action": "copy", "target": str(rel), "ok": False, "detail": str(exc)})

    # 4) Setup commands
    commands = [str(c).strip() for c in (cfg.get("commands") or ()) if str(c).strip()]
    if str(setup_hook or "").strip():
        commands.append(str(setup_hook).strip())
    for cmd_str in commands[:5]:
        try:
            res = subprocess.run(
                cmd_str, shell=True, cwd=str(wt_path), capture_output=True, text=True,
                timeout=60, stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
            )
            log.append({
                "action": "command", "target": cmd_str[:120],
                "ok": res.returncode == 0,
                "detail": ((res.stdout or "") + (res.stderr or "")).strip()[:300],
            })
        except (OSError, subprocess.SubprocessError) as exc:
            log.append({"action": "command", "target": cmd_str[:120], "ok": False, "detail": str(exc)})
    return log


def _normalize_sparse_paths(root: Path, sparse_paths: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in (sparse_paths or []):
        p = str(raw or "").replace("\\", "/").strip().strip("/")
        if p.startswith("@") and "::" in p:
            p = p.split("::", 1)[1].strip().strip("/")
        if not p or p in (".", "*") or ".." in p.split("/"):
            continue
        pat = f"/{p}/" if (root / p).is_dir() else f"/{p}"
        if pat not in seen:
            seen.add(pat)
            out.append(pat)
    return out


def warm_worktree_pool(
    repo_root: str | Path,
    *,
    pool_size: int = 2,
    base_ref: str = "HEAD",
) -> dict[str, Any]:
    """Pre-create detached `--no-checkout` warm worktrees under `.agents/worktrees/_pool-warm-<n>`."""
    root = Path(repo_root).resolve()
    if not root.is_dir() or not (root / ".git").exists():
        return {"ok": False, "error": "repo missing"}
    size = max(0, min(8, int(pool_size)))
    base = str(base_ref or "HEAD").strip()
    if base.startswith("-"):
        return {"ok": False, "error": "非法 Git 引用"}

    created: list[str] = []
    ready: list[str] = []
    errors: list[str] = []
    wt_parent = root / ".agents" / "worktrees"
    parent_norm = _norm_path(wt_parent)

    with git_repo_lock(root):
        existing = {_norm_path(w["path"]): w for w in _parse_porcelain(root)}
        for norm_p, entry in sorted(existing.items()):
            if not norm_p.startswith(parent_norm + "/"):
                continue
            wt_p = Path(entry["path"])
            if wt_p.name.startswith(_POOL_WARM_PREFIX) and not entry.get("prunable") and wt_p.is_dir():
                ready.append(str(wt_p))

        slot_idx = 1
        while len(ready) < size and slot_idx <= max(size * 2, 8):
            slot_dir = wt_parent / f"{_POOL_WARM_PREFIX}{slot_idx}"
            slot_idx += 1
            s_norm = _norm_path(slot_dir)
            if s_norm in existing and not existing[s_norm].get("prunable") and slot_dir.is_dir():
                if str(slot_dir) not in ready:
                    ready.append(str(slot_dir))
                continue
            if slot_dir.exists() or s_norm in existing:
                shutil.rmtree(slot_dir, ignore_errors=True)
                _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)
            if not root.is_dir() or not (root / ".git").exists():
                break
            try:
                wt_parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                errors.append(str(exc)[:300])
                break
            code, _, err = _git_text(
                root,
                ["worktree", "add", "--no-checkout", "--detach", str(slot_dir), base],
                timeout=30,
                read_only=False,
            )
            if code == 0:
                _git_text(root, ["sparse-checkout", "init", "--no-cone"], cwd=slot_dir, timeout=10, read_only=False)
                created.append(str(slot_dir))
                ready.append(str(slot_dir))
            else:
                errors.append((err or "warm worktree add 失败").strip()[:300])

    if created:
        invalidate_list_cache(root)
    return {
        "ok": len(ready) > 0 or size == 0,
        "poolSize": size,
        "readyCount": len(ready),
        "created": created,
        "ready": ready,
        "errors": errors,
    }


def acquire_pooled_worktree(
    repo_root: str | Path,
    target_path: str | Path,
    *,
    target_branch: str = "",
    base_ref: str = "HEAD",
    sparse_list: list[str] | None = None,
) -> dict[str, Any]:
    """Claim a ready `_pool-warm-*` worktree via `git worktree move` and materialize sparse checkout."""
    root = Path(repo_root).resolve()
    target = Path(target_path)
    if not target.is_absolute():
        target = (root / target).resolve()
    base = str(base_ref or "HEAD").strip()
    if base.startswith("-") or (target_branch and target_branch.startswith("-")):
        return {"ok": False, "pooled": False, "error": "非法 Git 引用"}

    wt_parent_norm = _norm_path(root / ".agents" / "worktrees")
    with git_repo_lock(root):
        candidates: list[Path] = []
        for entry in _parse_porcelain(root):
            wt_p = Path(entry["path"])
            if not _norm_path(wt_p).startswith(wt_parent_norm + "/"):
                continue
            if wt_p.name.startswith(_POOL_WARM_PREFIX) and not entry.get("prunable") and wt_p.is_dir():
                candidates.append(wt_p)
        candidates.sort(key=lambda p: p.name)
        if not candidates:
            return {"ok": False, "pooled": False, "error": "no warm worktree available"}

        warm_dir = candidates[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        c_mv, _, err_mv = _git_text(
            root, ["worktree", "move", str(warm_dir), str(target)], timeout=15, read_only=False,
        )
        if c_mv != 0:
            return {"ok": False, "pooled": False, "error": (err_mv or "git worktree move 失败").strip()[:300]}

        if sparse_list:
            c_sp, _, err_sp = _git_text(
                root, ["sparse-checkout", "set", "--no-cone", *sparse_list],
                cwd=target, timeout=20, read_only=False,
            )
            if c_sp != 0:
                remove_worktree(root, target, force=True, delete_branch=False, snapshot=False)
                return {"ok": False, "pooled": False, "error": (err_sp or "git sparse-checkout 失败").strip()[:300]}
        else:
            _git_text(root, ["sparse-checkout", "disable"], cwd=target, timeout=15, read_only=False)

        if target_branch:
            c_ex, _, _ = _git_text(
                root, ["rev-parse", "--verify", f"refs/heads/{target_branch}"], cwd=target, timeout=8,
            )
            if c_ex != 0:
                c_br, _, err_br = _git_text(
                    root, ["checkout", "-b", target_branch, base], cwd=target, timeout=20, read_only=False,
                )
            else:
                c_br, _, err_br = _git_text(
                    root, ["checkout", target_branch], cwd=target, timeout=20, read_only=False,
                )
            if c_br != 0:
                remove_worktree(root, target, force=True, delete_branch=False, snapshot=False)
                return {"ok": False, "pooled": False, "error": (err_br or "git checkout 分支失败").strip()[:300]}

        c_co, _, err_co = _git_text(root, ["checkout"], cwd=target, timeout=20, read_only=False)
        if c_co != 0:
            remove_worktree(root, target, force=True, delete_branch=False, snapshot=False)
            return {"ok": False, "pooled": False, "error": (err_co or "git checkout 失败").strip()[:300]}

    invalidate_list_cache(root)
    return {
        "ok": True,
        "pooled": True,
        "fromWarm": str(warm_dir),
        "path": str(target),
        "branch": target_branch,
    }


def _is_reparse_or_symlink(p: Path) -> tuple[bool, bool]:
    """Return ``(is_link, is_windows_reparse)`` without following symlinks/junctions."""
    try:
        if p.is_symlink():
            return True, False
        st = os.lstat(p)
        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
        if attrs & int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            return True, True
    except OSError:
        return False, False
    return False, False


def link_shared_caches(
    repo_root: str | Path,
    worktree_path: str | Path,
    cache_dirs: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Mount read-only/shared dependency caches (node_modules, .venv) into a worktree."""
    root = Path(repo_root).resolve()
    wt = Path(worktree_path).resolve()
    if not root.is_dir() or not wt.is_dir() or _norm_path(root) == _norm_path(wt):
        return []
    if cache_dirs is None:
        from . import project_policy
        candidates = list(project_policy.load_project_policy(root).get("worktreeSharedCaches") or ("node_modules", ".venv", "venv"))
    else:
        candidates = list(cache_dirs)
    mounted: list[dict[str, Any]] = []
    for rel in candidates[:12]:
        rel_clean = str(rel or "").strip().replace("\\", "/").strip("/")
        if not rel_clean or ".." in rel_clean.split("/") or ":" in rel_clean:
            continue
        src = _safe_rel(root, rel_clean)
        dst = _safe_rel(wt, rel_clean)
        if not src or not dst or not src.is_dir():
            continue
        if dst.exists() or _is_reparse_or_symlink(dst)[0]:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                proc = subprocess.run(
                    ["cmd.exe", "/c", "mklink", "/J", str(dst), str(src)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if proc.returncode == 0:
                    mounted.append({"dir": rel_clean, "kind": "junction", "target": str(src)})
            else:
                os.symlink(str(src), str(dst), target_is_directory=True)
                mounted.append({"dir": rel_clean, "kind": "symlink", "target": str(src)})
        except OSError:
            continue
    return mounted


def unlink_shared_caches(worktree_path: str | Path) -> list[str]:
    """Safely detach symlinks/NTFS junctions inside a worktree before removal."""
    wt = Path(worktree_path)
    if not wt.exists():
        return []
    unlinked: list[str] = []
    for dirpath, dirnames, _filenames in os.walk(wt, topdown=True, followlinks=False):
        dp = Path(dirpath)
        if dp.name == ".git":
            dirnames[:] = []
            continue
        keep_dirs: list[str] = []
        for dname in dirnames:
            if dname == ".git":
                continue
            cand = dp / dname
            is_link, is_reparse = _is_reparse_or_symlink(cand)
            if is_link:
                try:
                    if is_reparse:
                        os.rmdir(cand)
                    else:
                        cand.unlink()
                    unlinked.append(cand.relative_to(wt).as_posix())
                except OSError:
                    pass
                continue
            keep_dirs.append(dname)
        dirnames[:] = keep_dirs
    return unlinked


def ensure_worktree(
    repo_root: str | Path,
    task_id: int | str,
    *,
    name: str = "",
    branch: str = "",
    base_ref: str = "HEAD",
    setup_hook: str = "",
    run_setup: bool = True,
    sparse_paths: list[str] | None = None,
    share_deps: bool = False,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    raw_name = str(name or f"task-{task_id}").strip()
    if raw_name in (".", "..") or not _SAFE_WT_NAME.fullmatch(raw_name):
        return {"ok": False, "error": f"非法 worktree 名称: {raw_name}"}
    target = _safe_rel(root, f".agents/worktrees/{raw_name}")
    if not target:
        return {"ok": False, "error": "Worktree 路径越出仓库"}
    target_branch = str(branch or f"board/{raw_name}").strip()
    base = str(base_ref or "HEAD").strip()
    if target_branch.startswith("-") or base.startswith("-"):
        return {"ok": False, "error": "非法 Git 引用"}

    pooled_used = False
    with git_repo_lock(root):
        existing = { _norm_path(w["path"]): w for w in _parse_porcelain(root) }
        t_norm = _norm_path(target)
        if t_norm in existing and target.is_dir():
            return {
                "ok": True,
                "reused": True,
                "pooled": False,
                "path": str(target),
                "branch": str(existing[t_norm].get("branch") or target_branch),
                "name": f"worktree:{raw_name}",
                "setupLog": [],
            }
        if target.exists() and t_norm not in existing:
            unlink_shared_caches(target)
            shutil.rmtree(target, ignore_errors=True)
            _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)

        target.parent.mkdir(parents=True, exist_ok=True)
        sparse_list = _normalize_sparse_paths(root, sparse_paths)
        if sparse_list:
            acq = acquire_pooled_worktree(
                root,
                target,
                target_branch=target_branch,
                base_ref=base,
                sparse_list=sparse_list,
            )
            if acq.get("ok"):
                pooled_used = True
            else:
                code, _, err = _git_text(
                    root, ["worktree", "add", "--no-checkout", "-b", target_branch, str(target), base],
                    timeout=30, read_only=False,
                )
                if code != 0 and "already exists" in (err or ""):
                    code, _, err = _git_text(
                        root, ["worktree", "add", "--no-checkout", str(target), target_branch],
                        timeout=30, read_only=False,
                    )
                if code != 0:
                    return {"ok": False, "error": (err or "git worktree add 失败").strip()[:400]}
                c_sp, _, err_sp = _git_text(
                    root, ["sparse-checkout", "set", "--no-cone", *sparse_list],
                    cwd=target, timeout=20, read_only=False,
                )
                if c_sp != 0:
                    remove_worktree(root, target, force=True, delete_branch=False, snapshot=False)
                    return {"ok": False, "error": (err_sp or "git sparse-checkout 失败").strip()[:400]}
                c_co, _, err_co = _git_text(root, ["checkout"], cwd=target, timeout=30, read_only=False)
                if c_co != 0:
                    remove_worktree(root, target, force=True, delete_branch=False, snapshot=False)
                    return {"ok": False, "error": (err_co or "git sparse checkout 失败").strip()[:400]}
        else:
            has_warm = any(
                p.is_dir() and p.name.startswith(_POOL_WARM_PREFIX)
                for p in (target.parent.iterdir() if target.parent.is_dir() else ())
            )
            acq_full = (
                acquire_pooled_worktree(root, target, target_branch=target_branch, base_ref=base, sparse_list=None)
                if has_warm
                else {"ok": False}
            )
            if acq_full.get("ok"):
                pooled_used = True
            else:
                code, _, err = _git_text(
                    root, ["worktree", "add", "-b", target_branch, str(target), base], timeout=90, read_only=False,
                )
                if code != 0 and "already exists" in (err or ""):
                    code, _, err = _git_text(
                        root, ["worktree", "add", str(target), target_branch], timeout=90, read_only=False,
                    )
                if code != 0:
                    return {"ok": False, "error": (err or "git worktree add 失败").strip()[:400]}

    shared_mounts = link_shared_caches(root, target) if share_deps else []
    setup_log = _run_setup_hook(root, target, setup_hook=setup_hook) if run_setup else []
    invalidate_list_cache(root)
    if pooled_used:
        from . import worktree_policy
        pool_sz = int(worktree_policy.load_worktree_policy(root).get("poolSize") or 0)
        if pool_sz > 0:
            r_key = _norm_path(root)
            with _POOL_REPLENISH_GUARD:
                prev_th = _POOL_REPLENISH_THREADS.get(r_key)
                if prev_th is None or not prev_th.is_alive():
                    def _replenish() -> None:
                        try:
                            if root.is_dir() and (root / ".git").exists():
                                warm_worktree_pool(root, pool_size=pool_sz)
                        finally:
                            with _POOL_REPLENISH_GUARD:
                                if _POOL_REPLENISH_THREADS.get(r_key) is threading.current_thread():
                                    _POOL_REPLENISH_THREADS.pop(r_key, None)

                    th = threading.Thread(target=_replenish, name="wt-pool-replenish", daemon=True)
                    _POOL_REPLENISH_THREADS[r_key] = th
                    th.start()
    return {
        "ok": True,
        "reused": False,
        "pooled": pooled_used,
        "sparse": bool(sparse_list),
        "path": str(target),
        "branch": target_branch,
        "baseRef": base,
        "name": f"worktree:{raw_name}",
        "sharedCaches": shared_mounts,
        "setupLog": setup_log,
    }


def _find_registered(root: Path, worktree_path: str | Path) -> tuple[dict[str, Any] | None, str]:
    wt = Path(worktree_path)
    if not wt.is_absolute():
        wt = root / wt
    target_norm = _norm_path(wt)
    items = _parse_porcelain(root)
    for idx, entry in enumerate(items):
        if _norm_path(entry["path"]) == target_norm:
            if idx == 0 or target_norm == _norm_path(root):
                return entry, "main"
            return entry, "worktree"
    return None, "missing"


def _resolve_base_ref(root: Path, wt_path: str | Path, explicit_base: str = "") -> str:
    if explicit_base.strip():
        return explicit_base.strip()
    c_main, out_main, _ = _git_text(root, ["rev-parse", "HEAD"], cwd=root, timeout=6)
    main_head = out_main.strip() if c_main == 0 else "HEAD"
    c_mb, out_mb, _ = _git_text(root, ["merge-base", main_head, "HEAD"], cwd=wt_path, timeout=6)
    return out_mb.strip() if (c_mb == 0 and out_mb.strip()) else main_head


def _untracked_files(root: Path, wt_path: str | Path) -> list[str]:
    code, out, _ = _git_text(root, ["ls-files", "--others", "--exclude-standard"], cwd=wt_path, timeout=10)
    if code != 0:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def diff_worktree(repo_root: str | Path, worktree_path: str | Path, *, base_ref: str = "") -> dict[str, Any]:
    root = Path(repo_root).resolve()
    entry, kind = _find_registered(root, worktree_path)
    if kind == "missing" or not entry:
        return {"ok": False, "error": f"Worktree 未注册或不存在: {worktree_path}"}
    wt = Path(entry["path"])
    if not wt.is_dir():
        return {"ok": False, "error": f"Worktree 目录不存在: {wt}"}

    resolved_base = _resolve_base_ref(root, wt, base_ref)
    _, out_stat, _ = _git_text(root, ["diff", "--stat", resolved_base], cwd=wt, timeout=12)
    _, out_num, _ = _git_text(root, ["diff", "--numstat", resolved_base], cwd=wt, timeout=12)
    _, out_patch, _ = _git_text(root, ["diff", resolved_base], cwd=wt, timeout=15)
    _, out_log, _ = _git_text(root, ["log", "--oneline", f"{resolved_base}..HEAD"], cwd=wt, timeout=10)
    untracked = _untracked_files(root, wt)

    files: list[dict[str, Any]] = []
    for ln in out_num.splitlines():
        parts = ln.split("\t", 2)
        if len(parts) == 3:
            add_s, del_s, fname = parts
            files.append({
                "path": fname,
                "added": int(add_s) if add_s.isdigit() else 0,
                "deleted": int(del_s) if del_s.isdigit() else 0,
                "status": "modified",
            })
    for u in untracked:
        files.append({"path": u, "added": 0, "deleted": 0, "status": "untracked"})

    commits = [ln.strip() for ln in out_log.splitlines() if ln.strip()]
    redacted_patch = _redact_secrets(out_patch)
    from .pr_bridge import parse_unified_diff
    parsed_files = parse_unified_diff(redacted_patch)
    truncated = len(redacted_patch) > _MAX_PATCH_CHARS
    if truncated:
        redacted_patch = redacted_patch[:_MAX_PATCH_CHARS] + "\n... [diff truncated] ..."

    return {
        "ok": True,
        "path": str(wt),
        "branch": str(entry.get("branch") or ""),
        "baseRef": resolved_base,
        "isMain": kind == "main",
        "files": files,
        "parsedFiles": parsed_files,
        "fileCount": len(files),
        "untrackedCount": len(untracked),
        "commits": commits,
        "commitCount": len(commits),
        "statText": out_stat.strip(),
        "patchPreview": redacted_patch,
        "truncated": truncated,
    }


def integrate_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    mode: str = "auto",
    base_ref: str = "",
    cleanup: bool = False,
    dry_run: bool = False,
    verify: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    mode_norm = str(mode or "auto").strip().lower()
    from contextlib import nullcontext
    lock_ctx = nullcontext() if dry_run else integrate_repo_lock(root)
    with lock_ctx:
        try:
            wt_dir: Path | None = None
            resolved_base = ""
            all_changed: list[str] = []
            policy: dict[str, Any] = {}
            if mode_norm != "merge":
                entry, kind = _find_registered(root, worktree_path)
                if kind == "worktree" and entry and Path(entry["path"]).is_dir():
                    wt_dir = Path(entry["path"])
                    resolved_base = _resolve_base_ref(root, wt_dir, base_ref)
                    from . import worktree_lifecycle, worktree_policy
                    policy = worktree_policy.load_worktree_policy(root)
                    c_ch, out_ch, _ = _git_text(root, ["diff", "--name-only", resolved_base], cwd=wt_dir, timeout=10)
                    changed_files = [ln.strip().replace("\\", "/") for ln in out_ch.splitlines() if ln.strip()] if c_ch == 0 else []
                    untracked_wt = [u.replace("\\", "/") for u in _untracked_files(root, wt_dir)]
                    all_changed = list(dict.fromkeys(changed_files + untracked_wt))
                    if verify and policy.get("integrateVerify") and all_changed:
                        v_res = worktree_lifecycle.speculative_verify(root, wt_dir, resolved_base, policy, all_changed)
                        if not v_res.get("ok"):
                            return {
                                "ok": False,
                                "stage": "verify",
                                "conflict": False,
                                "verifyLog": v_res.get("log", ""),
                                "error": "合入前隔离预检未通过，主工作区未修改",
                            }

            res = _integrate_worktree_inner(
                root, worktree_path, mode=mode, base_ref=base_ref, cleanup=cleanup, dry_run=dry_run
            )
            if res.get("ok") or not res.get("conflict") or mode_norm == "merge" or wt_dir is None:
                return res

            from . import worktree_lifecycle
            plan = worktree_lifecycle.deterministic_plan(root, wt_dir, resolved_base, policy, all_changed)
            union_files = list(plan.get("union") or ())
            regen_entries = list(plan.get("regen") or ())
            regen_files = list(dict.fromkeys(f for _, hits in regen_entries for f in hits))
            excl = list(dict.fromkeys(union_files + regen_files))
            if not excl:
                return res
            if union_files and worktree_lifecycle.apply_union(root, wt_dir, resolved_base, union_files, dry_run=True) is None:
                return res

            # 确定性文件剥离后再试合；若 cleanup=True，须等 apply_union 读完 wt 后再清理
            res2 = _integrate_worktree_inner(
                root, worktree_path, mode=mode, base_ref=base_ref, cleanup=False, dry_run=dry_run, exclude_paths=excl
            )
            if not res2.get("ok"):
                return res

            if not dry_run:
                if union_files:
                    u_applied = worktree_lifecycle.apply_union(root, wt_dir, resolved_base, union_files, dry_run=False)
                    if u_applied is None:
                        return {
                            "ok": False,
                            "conflict": True,
                            "error": "unionFiles 落盘合并失败，已保留 Worktree",
                        }
                if regen_entries:
                    rg_res = worktree_lifecycle.run_regenerate(root, regen_entries)
                    if not rg_res.get("ok"):
                        res2["regenerateWarning"] = rg_res.get("log", "")
                if cleanup:
                    rm_res = remove_worktree(root, wt_dir, force=True, delete_branch=True, snapshot=False)
                    res2["cleanedUp"] = bool(rm_res and rm_res.get("ok"))

            res2["deterministic"] = {"union": union_files, "regenerated": regen_files}
            strat = str(res2.get("strategy") or res2.get("mode") or "auto")
            res2["strategy"] = f"{strat}+deterministic"
            return res2
        finally:
            if not dry_run:
                invalidate_list_cache(root)


def _integrate_worktree_inner(
    root: Path,
    worktree_path: str | Path,
    *,
    mode: str = "auto",
    base_ref: str = "",
    cleanup: bool = False,
    dry_run: bool = False,
    exclude_paths: list[str] | None = None,
) -> dict[str, Any]:
    with git_repo_lock(root):
        entry, kind = _find_registered(root, worktree_path)
        if kind == "missing" or not entry:
            return {"ok": False, "error": f"Worktree 未注册或不存在: {worktree_path}"}
        if kind == "main":
            return {"ok": False, "error": "不能将主工作区集成到自身"}
        wt = Path(entry["path"])
        if not wt.is_dir():
            return {"ok": False, "error": f"Worktree 目录不存在: {wt}"}

        mode_norm = str(mode or "auto").strip().lower()
        if mode_norm not in ("auto", "patch", "merge"):
            return {"ok": False, "error": f"不支持的集成模式: {mode}"}

        resolved_base = _resolve_base_ref(root, wt, base_ref)

        if mode_norm == "merge":
            c_dirty, out_dirty, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=wt, timeout=8)
            if c_dirty == 0 and out_dirty.strip():
                return {"ok": False, "error": "merge 模式要求 Worktree 内没有未提交改动；请先提交或使用 auto/patch 模式"}
            branch = str(entry.get("branch") or "")
            if not branch:
                return {"ok": False, "error": "Worktree 处于 detached HEAD，无法 merge，请使用 auto/patch 模式"}
            if dry_run:
                c_m, out_m, err_m = _git_text(root, ["merge-tree", "--write-tree", "--messages", "HEAD", branch], cwd=root, timeout=20)
                if c_m != 0:
                    return {"ok": False, "conflict": c_m == 1, "error": "合并预检未通过，主工作区未修改", "conflictDetails": (err_m or out_m)[:1500]}
                return {"ok": True, "dryRun": True, "conflict": False, "mode": "merge", "branch": branch}
            c_root, root_dirty, _ = _git_text(root, ["status", "--porcelain=v1"], timeout=8)
            c_merge, _, _ = _git_text(root, ["rev-parse", "--verify", "MERGE_HEAD"], timeout=8)
            if c_root != 0 or root_dirty.strip() or c_merge == 0:
                return {"ok": False, "error": "主工作区必须干净且没有进行中的合并，拒绝覆盖用户改动"}
            c_m, out_m, err_m = _git_text(root, ["merge", "--no-ff", branch], cwd=root, timeout=20, read_only=False)
            if c_m != 0:
                _git_text(root, ["merge", "--abort"], cwd=root, timeout=10, read_only=False)
                return {"ok": False, "conflict": True, "error": "存在合并冲突，已自动回滚", "conflictDetails": (err_m or out_m)[:1500]}
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
            return {"ok": True, "mode": "merge", "branch": branch, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        excl = [p.replace("\\", "/").strip("/") for p in (exclude_paths or ()) if str(p).strip()]
        excl_args = ["--", ".", *(f":(exclude){p}" for p in excl)] if excl else []
        c_p, patch_bytes, err_p = _git(root, ["diff", "--binary", "--full-index", resolved_base, *excl_args], cwd=wt, timeout=20)
        if c_p != 0:
            return {"ok": False, "error": err_p.decode("utf-8", errors="replace")[:400]}
        untracked = _untracked_files(root, wt)
        if excl:
            excl_set = set(excl)
            untracked = [u for u in untracked if u.replace("\\", "/").strip("/") not in excl_set]
        if not patch_bytes and not untracked:
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if (cleanup and not dry_run) else None
            return {"ok": True, "noop": True, "mode": mode_norm, "message": "Worktree 无待集成改动", "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        collisions: list[str] = []
        for rel in untracked:
            src = _safe_rel(wt, rel)
            dst = _safe_rel(root, rel)
            if not src or not dst or (wt / rel).is_symlink():
                collisions.append(rel)
                continue
            if dst.exists():
                try:
                    if dst.is_dir() or src.read_bytes() != dst.read_bytes():
                        collisions.append(rel)
                except OSError:
                    collisions.append(rel)
        if collisions:
            return {
                "ok": False,
                "conflict": True,
                "mode": mode_norm,
                "error": f"主工作区已存在同名新文件: {', '.join(collisions[:5])}",
                "conflictFiles": collisions,
            }

        def _copy_untracked() -> list[str]:
            copied_list: list[str] = []
            created_dsts: list[Path] = []
            try:
                for rel in untracked:
                    src = wt / rel
                    dst = root / rel
                    if src.is_file():
                        existed = dst.exists()
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)
                        if not existed:
                            created_dsts.append(dst)
                        copied_list.append(rel)
            except OSError:
                for cdst in created_dsts:
                    try:
                        cdst.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            return copied_list

        # Tier 1: Exact binary patch
        chk_err_bytes = b""
        if patch_bytes:
            c_chk, _, chk_err_bytes = _git(
                root, ["apply", "--check"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False,
            )
        else:
            c_chk = 0

        if c_chk == 0:
            if dry_run:
                return {
                    "ok": True, "dryRun": True, "conflict": False, "mode": mode_norm, "strategy": "patch",
                    "patchBytes": len(patch_bytes), "untrackedCount": len(untracked),
                }
            if patch_bytes:
                c_app, _, err_app = _git(
                    root, ["apply"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False,
                )
                if c_app != 0:
                    return {"ok": False, "conflict": True, "mode": mode_norm, "error": err_app.decode("utf-8", errors="replace")[:1500]}
            copied = _copy_untracked()
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
            return {
                "ok": True, "mode": mode_norm, "strategy": "patch",
                "patchBytes": len(patch_bytes), "copiedUntracked": copied,
                "cleanedUp": bool(cleanup_res and cleanup_res.get("ok")),
            }

        if mode_norm == "patch":
            return {
                "ok": False, "conflict": True, "mode": "patch",
                "error": "存在补丁冲突，未修改主工作区",
                "conflictDetails": chk_err_bytes.decode("utf-8", errors="replace")[:1500],
            }

        # Tier 2 (mode == "auto"): In-memory 3-way merge & git apply --3way non-overlapping hunk resolution
        branch = str(entry.get("branch") or "")
        c_wt_dirty, out_wt_dirty, _ = _git_text(root, ["status", "--porcelain=v1", "--untracked-files=no"], cwd=wt, timeout=8)
        c_rd, out_rd, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=root, timeout=8)
        dirty_paths = {ln[3:].strip().split(" -> ")[-1].replace("\\", "/") for ln in out_rd.splitlines() if len(ln) > 3} if c_rd == 0 else set()
        c_mh, _, _ = _git_text(root, ["rev-parse", "--verify", "MERGE_HEAD"], cwd=root, timeout=8)
        if branch and not excl and c_wt_dirty == 0 and not out_wt_dirty.strip():
            c_mt, out_mt, _err_mt = _git_text(root, ["merge-tree", "--write-tree", "--messages", "HEAD", branch], cwd=root, timeout=20)
            if c_mt == 0 and out_mt.strip():
                merged_tree_oid = out_mt.splitlines()[0].strip()
                c_ch, out_ch, _ = _git_text(root, ["diff", "--name-only", resolved_base, branch], cwd=root, timeout=10)
                changed_files = [ln.strip() for ln in out_ch.splitlines() if ln.strip()] if c_ch == 0 else []
                if c_rd == 0 and not out_rd.strip() and c_mh != 0:
                    if dry_run:
                        return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "3way-merge", "branch": branch}
                    c_m, out_m, err_m = _git_text(root, ["merge", "--no-ff", "-m", f"merge: integrate {branch}", branch], cwd=root, timeout=20, read_only=False)
                    if c_m == 0:
                        copied = _copy_untracked()
                        cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
                        return {"ok": True, "mode": "auto", "strategy": "3way-merge", "branch": branch, "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}
                    _git_text(root, ["merge", "--abort"], cwd=root, timeout=10, read_only=False)
                elif changed_files and not (dirty_paths & set(changed_files)):
                    c_3p, threeway_patch, _ = _git(root, ["diff", "--binary", "--full-index", "HEAD", merged_tree_oid, "--", *changed_files], cwd=root, timeout=20)
                    if c_3p == 0 and threeway_patch:
                        c_3chk, _, _ = _git(root, ["apply", "--check"], cwd=root, timeout=20, input_bytes=threeway_patch, read_only=False)
                        if c_3chk == 0:
                            if dry_run:
                                return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "3way-patch", "branch": branch, "patchBytes": len(threeway_patch)}
                            c_3app, _, _ = _git(root, ["apply"], cwd=root, timeout=20, input_bytes=threeway_patch, read_only=False)
                            if c_3app == 0:
                                copied = _copy_untracked()
                                cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
                                return {"ok": True, "mode": "auto", "strategy": "3way-patch", "branch": branch, "patchBytes": len(threeway_patch), "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        if patch_bytes:
            c_wch, out_wch, _ = _git_text(root, ["diff", "--name-only", resolved_base, *excl_args], cwd=wt, timeout=10)
            wt_changed = [ln.strip().replace("\\", "/") for ln in out_wch.splitlines() if ln.strip()] if c_wch == 0 else []
            if _try_apply_3way_patch(root, patch_bytes, wt_changed, dirty_paths, dry_run=dry_run):
                if dry_run:
                    return {
                        "ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "3way-patch",
                        "branch": branch, "patchBytes": len(patch_bytes), "untrackedCount": len(untracked),
                    }
                copied = _copy_untracked()
                cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
                return {
                    "ok": True, "mode": "auto", "strategy": "3way-patch", "branch": branch,
                    "patchBytes": len(patch_bytes), "copiedUntracked": copied,
                    "cleanedUp": bool(cleanup_res and cleanup_res.get("ok")),
                }

        # Tier 3: Whitespace/recount tolerant patch fallback
        c_rec, _, _ = _git(root, ["apply", "--recount", "--ignore-whitespace", "--check"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False)
        if c_rec == 0:
            if dry_run:
                return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "patch-recount", "patchBytes": len(patch_bytes), "untrackedCount": len(untracked)}
            c_rapp, _, _ = _git(root, ["apply", "--recount", "--ignore-whitespace"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False)
            if c_rapp == 0:
                copied = _copy_untracked()
                cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True, snapshot=False) if cleanup else None
                return {"ok": True, "mode": "auto", "strategy": "patch-recount", "patchBytes": len(patch_bytes), "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        c_files, out_files, _ = _git_text(root, ["diff", "--name-only", resolved_base, *excl_args], cwd=wt, timeout=10)
        touched = [ln.strip() for ln in out_files.splitlines() if ln.strip()] if c_files == 0 else []
        return {
            "ok": False,
            "conflict": True,
            "mode": "auto",
            "conflictFiles": touched[:20],
            "conflictDetails": chk_err_bytes.decode("utf-8", errors="replace")[:1500],
            "error": "存在无法自动消解的合并冲突，主工作区未被修改；请重新读取主仓最新内容后再修改",
        }


def _force_rmtree(target: Path) -> bool:
    """Windows-safe rmtree clearing read-only attributes without following junctions/symlinks."""
    if not target.exists():
        is_lnk, is_rep = _is_reparse_or_symlink(target)
        if not is_lnk:
            return True
    else:
        is_lnk, is_rep = _is_reparse_or_symlink(target)
    if is_lnk:
        try:
            if is_rep:
                try:
                    os.rmdir(target)
                except OSError:
                    target.unlink()
            else:
                target.unlink()
            return not target.exists()
        except OSError:
            return False
    unlink_shared_caches(target)

    def _clear_ro_and_retry(func, path, _exc_info):
        try:
            if os.path.islink(path):
                return
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(path)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_clear_ro_and_retry)
        else:
            shutil.rmtree(target, onerror=_clear_ro_and_retry)
    except OSError:
        return not target.exists()
    return not target.exists()


def _unlock_worktree_if_needed(root: Path, wt: Path, entry: dict[str, Any] | None) -> bool:
    if not entry or not entry.get("locked"):
        return False
    code, _, _ = _git_text(root, ["worktree", "unlock", str(wt)], timeout=8, read_only=False)
    unlocked = (code == 0)
    admin_dir_s = str(entry.get("adminDir") or "").strip()
    if admin_dir_s:
        admin_dir = Path(admin_dir_s)
        locked_file = admin_dir / "locked"
        if locked_file.is_file():
            gitdir_file = admin_dir / "gitdir"
            try:
                raw_gd = gitdir_file.read_text(encoding="utf-8", errors="replace").strip() if gitdir_file.is_file() else ""
                gd_path = Path(raw_gd) if raw_gd else None
                if gd_path and not gd_path.is_absolute():
                    gd_path = (admin_dir / gd_path).resolve()
                wt_match = gd_path.parent if (gd_path and gd_path.name == ".git") else gd_path
                if wt_match and _norm_path(wt_match) == _norm_path(wt):
                    locked_file.unlink(missing_ok=True)
                    unlocked = True
            except OSError:
                pass
    return unlocked


def _cleanup_admin_dir(root: Path, wt: Path, entry: dict[str, Any] | None) -> bool:
    _git_text(root, ["worktree", "prune", "--expire", "now"], timeout=10, read_only=False)
    admin_dir_s = str((entry or {}).get("adminDir") or "").strip()
    if not admin_dir_s or wt.exists():
        return False
    admin_dir = Path(admin_dir_s)
    if not admin_dir.is_dir():
        return False
    gitdir_file = admin_dir / "gitdir"
    try:
        raw_gd = gitdir_file.read_text(encoding="utf-8", errors="replace").strip() if gitdir_file.is_file() else ""
        gd_path = Path(raw_gd) if raw_gd else None
        if gd_path and not gd_path.is_absolute():
            gd_path = (admin_dir / gd_path).resolve()
        wt_match = gd_path.parent if (gd_path and gd_path.name == ".git") else gd_path
        if wt_match and _norm_path(wt_match) == _norm_path(wt):
            return _force_rmtree(admin_dir)
    except OSError:
        return False
    return False


def _delete_managed_branch_with_archive(root: Path, branch: str) -> bool:
    from . import worktree_policy
    prefixes = tuple(worktree_policy.load_worktree_policy(root).get("managedBranchPrefixes") or ("board/", "mas/", "mcp/", "collab/"))
    if not branch or not any(branch.startswith(p) for p in prefixes if p):
        return False
    c_sha, out_sha, _ = _git_text(root, ["rev-parse", f"refs/heads/{branch}"], timeout=8)
    arch_ok = True
    if c_sha == 0 and out_sha.strip():
        arch_ref = f"refs/allharness/archive/{branch}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        c_arch, _, _ = _git_text(root, ["update-ref", arch_ref, out_sha.strip()], timeout=8, read_only=False)
        arch_ok = (c_arch == 0)
    if arch_ok:
        c_b, _, _ = _git_text(root, ["branch", "-D", branch], timeout=10, read_only=False)
        return c_b == 0
    return False


def remove_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    force: bool = False,
    delete_branch: bool = False,
    snapshot: bool = True,
    unlock: bool = True,
    force_unlock: bool = False,
    allow_snapshot_fallback: bool = False,
    cleanup_unregistered: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    entry, kind = _find_registered(root, worktree_path)
    if kind == "main":
        return {"ok": False, "error": "禁止删除主工作区"}
    if kind == "missing" or not entry:
        wt_cand = Path(worktree_path)
        if not wt_cand.is_absolute():
            wt_cand = root / wt_cand
        try:
            wt_cand = wt_cand.resolve()
        except OSError:
            pass
        wt_norm = _norm_path(wt_cand)
        managed_root = _norm_path(root / ".agents" / "worktrees")
        if cleanup_unregistered and wt_norm.startswith(managed_root + "/") and wt_cand.is_dir():
            unlink_shared_caches(wt_cand)
            if _force_rmtree(wt_cand):
                _git_text(root, ["worktree", "prune", "--expire", "now"], timeout=10, read_only=False)
                invalidate_list_cache(root)
                return {
                    "ok": True,
                    "removed": str(wt_cand),
                    "unregistered": True,
                    "branch": "",
                    "branchDeleted": False,
                    "snapshotRef": "",
                }
            return {"ok": False, "error": f"未注册僵尸目录删除失败（可能被进程占用）: {wt_cand}"}
        admin_meta = _admin_worktree_map(root).get(wt_norm)
        if admin_meta and not wt_cand.exists():
            was_unlocked = _unlock_worktree_if_needed(root, wt_cand, admin_meta) if unlock else False
            _cleanup_admin_dir(root, wt_cand, admin_meta)
            invalidate_list_cache(root)
            return {
                "ok": True,
                "removed": str(wt_cand),
                "pruned": True,
                "unlocked": was_unlocked,
                "branch": "",
                "branchDeleted": False,
                "snapshotRef": "",
            }
        return {"ok": False, "error": f"Worktree 未注册: {worktree_path}"}
    wt = Path(entry["path"])
    branch = str(entry.get("branch") or "")
    was_locked = bool(entry.get("locked"))
    lock_reason = str(entry.get("lockReason") or "")

    if not wt.exists():
        was_unlocked = _unlock_worktree_if_needed(root, wt, entry) if (unlock and was_locked) else False
        _cleanup_admin_dir(root, wt, entry)
        branch_deleted = _delete_managed_branch_with_archive(root, branch) if delete_branch else False
        invalidate_list_cache(root)
        return {
            "ok": True,
            "removed": str(wt),
            "pruned": True,
            "unlocked": was_unlocked,
            "branch": branch,
            "branchDeleted": branch_deleted,
            "snapshotRef": "",
        }

    src_kind, _ = _classify_worktree(root, wt, False)
    if was_locked and lock_reason != "initializing" and not force_unlock:
        return {"ok": False, "error": f"Worktree 已被锁定（原因: {lock_reason or 'locked'}），禁止自动强制删除"}
    is_init_lock = bool(was_locked and lock_reason == "initializing")
    can_fallback = bool(allow_snapshot_fallback or is_init_lock or src_kind == "temp")

    snap_ref = ""
    snap_err = ""
    snap_skipped_reason = ""
    if snapshot and force and wt.is_dir():
        if not (wt / ".git").exists():
            snap_err = "missing_git_pointer"
        else:
            try:
                c_st, out_st, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=wt, timeout=8)
                c_mh, out_mh, _ = _git_text(root, ["rev-parse", "HEAD"], cwd=root, timeout=6)
                c_ah, out_ah, _ = (
                    _git_text(root, ["rev-list", "--count", f"{out_mh.strip()}..HEAD"], cwd=wt, timeout=6)
                    if (c_mh == 0 and out_mh.strip()) else (1, "", "")
                )
                has_dirty = (c_st == 0 and bool(out_st.strip()))
                has_ahead = (c_ah == 0 and out_ah.strip().isdigit() and int(out_ah.strip()) > 0)
                if has_dirty or has_ahead:
                    from . import worktree_lifecycle
                    s_res = worktree_lifecycle.snapshot_worktree(root, wt, label=wt.name)
                    if s_res.get("ok"):
                        snap_ref = str(s_res.get("ref") or "")
                    else:
                        snap_err = str(s_res.get("error") or "")
            except Exception as exc:
                snap_err = str(exc)
    if snapshot and force and snap_err:
        if can_fallback:
            snap_skipped_reason = f"fallback:{snap_err[:120]}"
        else:
            return {"ok": False, "error": f"快照失败，已中止删除: {snap_err[:300]}"}

    # Best-effort teardown/archive hooks before removing directory
    cfg_path = env_compat.resolve_workspace_config_file(root, "worktree-setup.json")
    if cfg_path.is_file() and wt.is_dir():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                raw_cmds = cfg.get("teardown") or cfg.get("archive") or ()
                if isinstance(raw_cmds, str):
                    raw_cmds = [raw_cmds]
                elif not isinstance(raw_cmds, (list, tuple)):
                    raw_cmds = ()
                for cmd_str in list(raw_cmds)[:3]:
                    if str(cmd_str).strip():
                        subprocess.run(
                            str(cmd_str).strip(), shell=True, cwd=str(wt),
                            capture_output=True, text=True, timeout=30,
                            stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
                        )
        except Exception:
            pass

    unlink_shared_caches(wt)

    was_unlocked = False
    can_unlock_here = bool(force and unlock and was_locked and (force_unlock or lock_reason == "initializing"))
    if can_unlock_here:
        was_unlocked = _unlock_worktree_if_needed(root, wt, entry)

    args = ["worktree", "remove"]
    if force:
        args.append("--force")
        if was_locked and (force_unlock or lock_reason == "initializing"):
            args.append("--force")
    args.append(str(wt))
    code, _, err = _git_text(root, args, timeout=20, read_only=False)
    if code != 0:
        fallback_ok = False
        if force and _norm_path(wt) != _norm_path(root):
            unlink_shared_caches(wt)
            if _force_rmtree(wt):
                _cleanup_admin_dir(root, wt, entry)
                fallback_ok = not wt.exists()
        if not fallback_ok:
            return {"ok": False, "error": (err or "git worktree remove 失败（目录可能被进程占用）").strip()[:400]}

    branch_deleted = _delete_managed_branch_with_archive(root, branch) if delete_branch else False
    _cleanup_admin_dir(root, wt, entry)
    invalidate_list_cache(root)

    res: dict[str, Any] = {
        "ok": True,
        "removed": str(wt),
        "branch": branch,
        "branchDeleted": branch_deleted,
        "snapshotRef": snap_ref,
        "unlocked": was_unlocked,
    }
    if snap_err and snap_skipped_reason:
        res["snapshotSkippedReason"] = snap_skipped_reason
    elif snap_err:
        res["snapshotError"] = snap_err
    return res


def _try_apply_3way_patch(
    root: Path,
    patch_bytes: bytes,
    changed_files: list[str],
    dirty_paths: set[str],
    *,
    dry_run: bool = False,
) -> bool:
    """Attempt conflict-free `git apply --3way` using a temporary index so real `.git/index` stays clean."""
    if not patch_bytes:
        return False
    c_ip, idx_out, _ = _git_text(root, ["rev-parse", "--git-path", "index"], cwd=root, timeout=6)
    real_idx = Path(idx_out.strip()) if (c_ip == 0 and idx_out.strip()) else (root / ".git" / "index")
    if not real_idx.is_absolute():
        real_idx = (root / real_idx).resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="ah-3way-") as tmp_dir:
            tmp_idx = Path(tmp_dir) / "index"
            if real_idx.is_file():
                shutil.copy2(real_idx, tmp_idx)
            idx_env = {"GIT_INDEX_FILE": str(tmp_idx)}
            overlap = [f for f in changed_files if f in dirty_paths and (root / f).exists()]
            if overlap:
                c_add, _, _ = _git(
                    root, ["add", "--", *overlap], cwd=root, timeout=15, read_only=False, extra_env=idx_env,
                )
                if c_add != 0:
                    return False
            probe_idx = Path(tmp_dir) / "probe.index"
            if tmp_idx.is_file():
                shutil.copy2(tmp_idx, probe_idx)
            c_cached, out_c, err_c = _git(
                root, ["apply", "--3way", "--cached"], cwd=root, timeout=20,
                input_bytes=patch_bytes, read_only=False, extra_env={"GIT_INDEX_FILE": str(probe_idx)},
            )
            if c_cached != 0 or b"with conflicts" in (out_c + err_c):
                return False
            c_chk, out_chk, err_chk = _git(
                root, ["apply", "--3way", "--check"], cwd=root, timeout=20,
                input_bytes=patch_bytes, read_only=False, extra_env=idx_env,
            )
            if c_chk != 0 or b"with conflicts" in (out_chk + err_chk):
                return False
            if dry_run:
                return True
            c_app, out_app, err_app = _git(
                root, ["apply", "--3way"], cwd=root, timeout=20,
                input_bytes=patch_bytes, read_only=False, extra_env=idx_env,
            )
            return c_app == 0 and b"with conflicts" not in (out_app + err_app)
    except OSError:
        return False


def gc_orphan_worktrees(
    repo_root: str | Path,
    state_dir: str | Path,
    *,
    tasks: list[dict[str, Any]] | None = None,
    max_idle_sec: float = 1800.0,
    dry_run: bool = False,
    keep_when: str = "any-local-files",
    stale_dirty_sec: float = 21600.0,
    closed_task_ids: set[int] | None = None,
    path_lock_fn: Any = None,
    is_active_path_fn: Any = None,
) -> dict[str, Any]:
    """Reclaim idle board-managed orphan worktrees after archiving secret-redacted dirty patches."""
    root = Path(repo_root).resolve()
    sdir = Path(state_dir).resolve()
    idle_limit = max(0.0, float(max_idle_sec))
    stale_dirty_lim = max(idle_limit, float(stale_dirty_sec))
    closed_ids = {int(x) for x in (closed_task_ids or ())}
    now = time.time()

    active_tasks = [
        t for t in (tasks or ())
        if isinstance(t, dict)
        and str(t.get("status") or "active").strip().lower() in ("active", "waiting", "queued", "running")
    ]
    invalidate_list_cache(root)
    rows = list_worktrees(root, tasks=active_tasks, include_stats=True)

    removed: list[str] = []
    archived_patches: list[str] = []
    skipped: list[dict[str, Any]] = []

    for row in rows:
        wt_path = Path(row["path"])
        wt_name = wt_path.name
        if row.get("isMain"):
            skipped.append({"path": str(wt_path), "name": wt_name, "reason": "main"})
            continue
        if row.get("clientHistory") or row.get("source") == "codex":
            skipped.append({"path": str(wt_path), "name": wt_name, "reason": "client_history"})
            continue
        prunable = bool(row.get("prunable")) or not wt_path.exists()
        if not row.get("managed"):
            if prunable:
                if not dry_run:
                    _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)
                    invalidate_list_cache(root)
                removed.append(str(wt_path))
                continue
            skipped.append({"path": str(wt_path), "name": wt_name, "reason": f"unmanaged:{row.get('source', 'external')}"})
            continue
        if wt_name.startswith((_POOL_WARM_PREFIX, "_verify-")) or row.get("pooled"):
            skipped.append({"path": str(wt_path), "name": wt_name, "reason": "warm_pool"})
            continue
        if not row.get("orphan"):
            skipped.append({"path": str(wt_path), "name": wt_name, "reason": "linked_task"})
            continue

        idle_sec = idle_limit
        if not prunable:
            try:
                idle_sec = max(0.0, now - wt_path.stat().st_mtime)
            except OSError:
                idle_sec = idle_limit
            if idle_sec < idle_limit:
                skipped.append({"path": str(wt_path), "name": wt_name, "reason": "recent", "idleSec": round(idle_sec, 1)})
                continue

        is_closed_task = False
        if closed_ids:
            m_tid = re.search(r"task-(\d+)", wt_name) or re.search(r"task-(\d+)", str(row.get("branch") or ""))
            if m_tid and int(m_tid.group(1)) in closed_ids:
                is_closed_task = True

        if str(keep_when or "any-local-files").strip().lower() == "any-local-files" and not prunable and wt_path.is_dir():
            c_ign, out_ign, _ = _git_text(root, ["status", "--porcelain"], cwd=wt_path, timeout=10)
            has_untracked = (c_ign == 0 and any(ln.startswith("??") for ln in out_ign.splitlines()))
            can_archive_reclaim = (idle_sec >= stale_dirty_lim) or is_closed_task
            if has_untracked and not can_archive_reclaim:
                skipped.append({"path": str(wt_path), "name": wt_name, "reason": "local_files_protected"})
                continue

        dirty_cnt = int(row.get("dirtyCount") or 0)
        ahead_cnt = int(row.get("aheadCount") or 0)
        if not prunable and wt_path.is_dir() and (dirty_cnt > 0 or ahead_cnt > 0):
            _, diff_head, _ = _git_text(root, ["diff", "HEAD"], cwd=wt_path, timeout=15)
            ahead_diff = ""
            if ahead_cnt > 0:
                base_sha = _resolve_base_ref(root, wt_path)
                _, ahead_diff, _ = _git_text(root, ["log", "--stat", "-p", f"{base_sha}..HEAD"], cwd=wt_path, timeout=15)
            untracked = _untracked_files(root, wt_path)
            sections = [
                f"# Orphan Worktree Patch Archive: {wt_name}",
                f"# Branch: {row.get('branch') or '(detached)'}  HEAD: {row.get('head') or ''}",
                f"# ArchivedAt: {int(now)}  DirtyCount: {dirty_cnt}  AheadCount: {ahead_cnt}",
            ]
            if untracked:
                sections.append("# Untracked files:")
                sections.extend(f"#   {u}" for u in untracked)
            if diff_head.strip():
                sections.append("\n# --- git diff HEAD ---\n" + diff_head)
            if ahead_diff.strip():
                sections.append("\n# --- ahead commits ---\n" + ahead_diff)
            redacted_archive = _redact_secrets("\n".join(sections) + "\n")
            patch_dir = sdir / "orphan-patches"
            patch_file = patch_dir / f"{wt_name}-{int(time.time())}.patch"
            if not dry_run:
                try:
                    patch_dir.mkdir(parents=True, exist_ok=True)
                    patch_file.write_text(redacted_archive, encoding="utf-8")
                    if untracked:
                        ut_dir = patch_dir / f"{wt_name}-{int(now)}-untracked"
                        ut_dir.mkdir(parents=True, exist_ok=True)
                        for rel_u in untracked[:200]:
                            src_u = _safe_rel(wt_path, rel_u)
                            dst_u = _safe_rel(ut_dir, rel_u)
                            if src_u and dst_u and src_u.is_file() and src_u.stat().st_size <= 1_048_576:
                                dst_u.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(src_u, dst_u)
                    archived_patches.append(str(patch_file))
                except OSError as exc:
                    skipped.append({"path": str(wt_path), "name": wt_name, "reason": "archive_failed", "error": str(exc)})
                    continue
            else:
                archived_patches.append(str(patch_file))

        if dry_run:
            removed.append(str(wt_path))
            continue

        def _do_remove():
            if callable(is_active_path_fn) and is_active_path_fn(str(wt_path)):
                skipped.append({"path": str(wt_path), "name": wt_name, "reason": "linked_task_race"})
                return
            rm_res = remove_worktree(root, wt_path, force=True, delete_branch=True)
            if rm_res.get("ok"):
                removed.append(str(wt_path))
            elif prunable:
                _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)
                invalidate_list_cache(root)
                removed.append(str(wt_path))
            else:
                skipped.append({"path": str(wt_path), "name": wt_name, "reason": "remove_failed", "error": rm_res.get("error", "")})

        if callable(path_lock_fn):
            with path_lock_fn(str(wt_path)):
                _do_remove()
        else:
            _do_remove()

    return {
        "ok": True,
        "dryRun": bool(dry_run),
        "removed": removed,
        "archivedPatches": archived_patches,
        "skipped": skipped,
    }
