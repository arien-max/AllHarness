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
import subprocess
import threading
import time
from typing import Any

from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SAFE_WT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_PATCH_CHARS = 24_000
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[str, threading.RLock] = {}


def git_repo_lock(repo_root: str | Path) -> threading.RLock:
    """Per-repository reentrant lock to serialize Git index/worktree mutations."""
    key = _norm_path(repo_root)
    with _REPO_LOCKS_GUARD:
        lk = _REPO_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _REPO_LOCKS[key] = lk
        return lk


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
) -> tuple[int, bytes, bytes]:
    env = os.environ.copy()
    if read_only:
        env["GIT_OPTIONAL_LOCKS"] = "0"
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
    managed_root = _norm_path(repo_root / ".agents" / "worktrees")
    if norm.startswith(managed_root + "/"):
        return "board", True
    if "/.claude/worktrees/" in norm or norm.endswith("/.claude/worktrees"):
        return "claude", False
    if "/.codex/worktrees/" in norm or norm.endswith("/.codex/worktrees"):
        return "codex", False
    return "external", False


def _parse_porcelain(repo_root: Path) -> list[dict[str, Any]]:
    code, out, _ = _git_text(repo_root, ["worktree", "list", "--porcelain"], timeout=10)
    if code != 0 or not out.strip():
        return []
    items: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    for line in out.splitlines():
        if not line.strip():
            if cur.get("path"):
                items.append(cur)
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
        elif line.startswith("prunable"):
            cur["prunable"] = True
    if cur.get("path"):
        items.append(cur)
    return items


def list_worktrees(
    repo_root: str | Path,
    *,
    tasks: list[dict[str, Any]] | None = None,
    include_stats: bool = True,
) -> list[dict[str, Any]]:
    root = Path(repo_root).resolve()
    raw_items = _parse_porcelain(root)
    if not raw_items:
        return [{"name": "repo-root", "path": str(root), "branch": "", "source": "main", "managed": False, "isMain": True, "orphan": False, "linkedTaskIds": [], "linkedTasks": []}]

    root_norm = _norm_path(root)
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

    main_branch = ""
    for idx, entry in enumerate(raw_items):
        p_norm = _norm_path(entry["path"])
        if idx == 0 or p_norm == root_norm:
            main_branch = str(entry.get("branch") or "")
            break

    enriched: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_items):
        wt_path = Path(entry["path"])
        p_norm = _norm_path(wt_path)
        is_main = idx == 0 or p_norm == root_norm
        source, managed = _classify_worktree(root, wt_path, is_main)
        linked = task_map.get(p_norm, [])
        linked_ids = [int(t["id"]) for t in linked if t.get("id") is not None]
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
            "prunable": bool(entry.get("prunable")),
            "exists": wt_path.is_dir(),
            "isMain": is_main,
            "source": source,
            "managed": managed,
            "linkedTaskIds": linked_ids,
            "linkedTasks": linked,
            "orphan": (not is_main) and len(linked_ids) == 0,
            "dirtyCount": 0,
            "aheadCount": 0,
        })

    if include_stats:
        def _probe_stats(row: dict[str, Any]) -> None:
            if not row["exists"]:
                return
            c_st, out_st, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=row["path"], timeout=6)
            if c_st == 0:
                row["dirtyCount"] = len([ln for ln in out_st.splitlines() if ln.strip()])
            if not row["isMain"] and main_branch and row["branch"] and row["branch"] != main_branch:
                c_ah, out_ah, _ = _git_text(
                    root, ["rev-list", "--count", f"{main_branch}..HEAD"], cwd=row["path"], timeout=6,
                )
                if c_ah == 0 and out_ah.strip().isdigit():
                    row["aheadCount"] = int(out_ah.strip())

        if len(enriched) <= 1:
            for row in enriched:
                _probe_stats(row)
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(enriched))) as pool:
                list(pool.map(_probe_stats, enriched))
    return enriched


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


def _run_setup_hook(repo_root: Path, wt_path: Path, setup_hook: str = "") -> list[dict[str, Any]]:
    log: list[dict[str, Any]] = []
    cfg_path = repo_root / ".flowops" / "worktree-setup.json"
    cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception as exc:
            log.append({"action": "config", "target": str(cfg_path), "ok": False, "detail": str(exc)})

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
                    capture_output=True, text=True, timeout=10, creationflags=_CREATE_NO_WINDOW,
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

    for rel in cfg.get("copies") or ():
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

    commands = [str(c).strip() for c in (cfg.get("commands") or ()) if str(c).strip()]
    if str(setup_hook or "").strip():
        commands.append(str(setup_hook).strip())
    for cmd_str in commands[:5]:
        try:
            res = subprocess.run(
                cmd_str, shell=True, cwd=str(wt_path), capture_output=True, text=True,
                timeout=60, creationflags=_CREATE_NO_WINDOW,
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

    with git_repo_lock(root):
        existing = { _norm_path(w["path"]): w for w in _parse_porcelain(root) }
        t_norm = _norm_path(target)
        if t_norm in existing and target.is_dir():
            return {
                "ok": True,
                "reused": True,
                "path": str(target),
                "branch": str(existing[t_norm].get("branch") or target_branch),
                "name": f"worktree:{raw_name}",
                "setupLog": [],
            }
        if target.exists() and t_norm not in existing:
            shutil.rmtree(target, ignore_errors=True)
            _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)

        target.parent.mkdir(parents=True, exist_ok=True)
        sparse_list = _normalize_sparse_paths(root, sparse_paths)
        if sparse_list:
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
                remove_worktree(root, target, force=True, delete_branch=False)
                return {"ok": False, "error": (err_sp or "git sparse-checkout 失败").strip()[:400]}
            c_co, _, err_co = _git_text(root, ["checkout"], cwd=target, timeout=30, read_only=False)
            if c_co != 0:
                remove_worktree(root, target, force=True, delete_branch=False)
                return {"ok": False, "error": (err_co or "git sparse checkout 失败").strip()[:400]}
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

    setup_log = _run_setup_hook(root, target, setup_hook=setup_hook) if run_setup else []
    return {
        "ok": True,
        "reused": False,
        "sparse": bool(sparse_list),
        "path": str(target),
        "branch": target_branch,
        "baseRef": base,
        "name": f"worktree:{raw_name}",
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
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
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
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
            return {"ok": True, "mode": "merge", "branch": branch, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        c_p, patch_bytes, err_p = _git(root, ["diff", "--binary", resolved_base], cwd=wt, timeout=20)
        if c_p != 0:
            return {"ok": False, "error": err_p.decode("utf-8", errors="replace")[:400]}
        untracked = _untracked_files(root, wt)
        if not patch_bytes and not untracked:
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if (cleanup and not dry_run) else None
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
            for rel in untracked:
                src = wt / rel
                dst = root / rel
                if src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    copied_list.append(rel)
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
            cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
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

        # Tier 2 (mode == "auto"): In-memory 3-way merge via git merge-tree --write-tree
        branch = str(entry.get("branch") or "")
        c_wt_dirty, out_wt_dirty, _ = _git_text(root, ["status", "--porcelain=v1", "--untracked-files=no"], cwd=wt, timeout=8)
        if branch and c_wt_dirty == 0 and not out_wt_dirty.strip():
            c_mt, out_mt, _err_mt = _git_text(root, ["merge-tree", "--write-tree", "--messages", "HEAD", branch], cwd=root, timeout=20)
            if c_mt == 0 and out_mt.strip():
                merged_tree_oid = out_mt.splitlines()[0].strip()
                c_ch, out_ch, _ = _git_text(root, ["diff", "--name-only", resolved_base, branch], cwd=root, timeout=10)
                changed_files = [ln.strip() for ln in out_ch.splitlines() if ln.strip()] if c_ch == 0 else []
                c_rd, out_rd, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=root, timeout=8)
                dirty_paths = {ln[3:].strip().split(" -> ")[-1].replace("\\", "/") for ln in out_rd.splitlines() if len(ln) > 3} if c_rd == 0 else set()
                c_mh, _, _ = _git_text(root, ["rev-parse", "--verify", "MERGE_HEAD"], cwd=root, timeout=8)
                if c_rd == 0 and not out_rd.strip() and c_mh != 0:
                    if dry_run:
                        return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "3way-merge", "branch": branch}
                    c_m, out_m, err_m = _git_text(root, ["merge", "--no-ff", "-m", f"merge: integrate {branch}", branch], cwd=root, timeout=20, read_only=False)
                    if c_m == 0:
                        copied = _copy_untracked()
                        cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
                        return {"ok": True, "mode": "auto", "strategy": "3way-merge", "branch": branch, "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}
                    _git_text(root, ["merge", "--abort"], cwd=root, timeout=10, read_only=False)
                elif changed_files and not (dirty_paths & set(changed_files)):
                    c_3p, threeway_patch, _ = _git(root, ["diff", "--binary", "HEAD", merged_tree_oid, "--", *changed_files], cwd=root, timeout=20)
                    if c_3p == 0 and threeway_patch:
                        c_3chk, _, _ = _git(root, ["apply", "--check"], cwd=root, timeout=20, input_bytes=threeway_patch, read_only=False)
                        if c_3chk == 0:
                            if dry_run:
                                return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "3way-patch", "branch": branch, "patchBytes": len(threeway_patch)}
                            c_3app, _, _ = _git(root, ["apply"], cwd=root, timeout=20, input_bytes=threeway_patch, read_only=False)
                            if c_3app == 0:
                                copied = _copy_untracked()
                                cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
                                return {"ok": True, "mode": "auto", "strategy": "3way-patch", "branch": branch, "patchBytes": len(threeway_patch), "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        # Tier 3: Whitespace/recount tolerant patch fallback
        c_rec, _, _ = _git(root, ["apply", "--recount", "--ignore-whitespace", "--check"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False)
        if c_rec == 0:
            if dry_run:
                return {"ok": True, "dryRun": True, "conflict": False, "mode": "auto", "strategy": "patch-recount", "patchBytes": len(patch_bytes), "untrackedCount": len(untracked)}
            c_rapp, _, _ = _git(root, ["apply", "--recount", "--ignore-whitespace"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False)
            if c_rapp == 0:
                copied = _copy_untracked()
                cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
                return {"ok": True, "mode": "auto", "strategy": "patch-recount", "patchBytes": len(patch_bytes), "copiedUntracked": copied, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

        c_files, out_files, _ = _git_text(root, ["diff", "--name-only", resolved_base], cwd=wt, timeout=10)
        touched = [ln.strip() for ln in out_files.splitlines() if ln.strip()] if c_files == 0 else []
        return {
            "ok": False,
            "conflict": True,
            "mode": "auto",
            "conflictFiles": touched[:20],
            "conflictDetails": chk_err_bytes.decode("utf-8", errors="replace")[:1500],
            "error": "存在无法自动消解的合并冲突，主工作区未被修改；请重新读取主仓最新内容后再修改",
        }


def remove_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    force: bool = False,
    delete_branch: bool = False,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    entry, kind = _find_registered(root, worktree_path)
    if kind == "main":
        return {"ok": False, "error": "禁止删除主工作区"}
    if kind == "missing" or not entry:
        return {"ok": False, "error": f"Worktree 未注册: {worktree_path}"}
    wt = Path(entry["path"])
    branch = str(entry.get("branch") or "")

    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt))
    code, _, err = _git_text(root, args, timeout=20, read_only=False)
    if code != 0:
        return {"ok": False, "error": (err or "git worktree remove 失败").strip()[:400]}

    branch_deleted = False
    if delete_branch and branch and (branch.startswith("board/") or branch.startswith("mas/") or branch.startswith("mcp/")):
        c_b, _, _ = _git_text(root, ["branch", "-D", branch], timeout=10, read_only=False)
        branch_deleted = c_b == 0
    _git_text(root, ["worktree", "prune"], timeout=10, read_only=False)

    return {"ok": True, "removed": str(wt), "branch": branch, "branchDeleted": branch_deleted}
