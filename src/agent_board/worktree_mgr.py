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
import tempfile
from typing import Any

from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SAFE_WT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_PATCH_CHARS = 24_000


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
    try:
        proc = subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode, proc.stdout or b"", proc.stderr or b""
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, b"", str(exc).encode("utf-8", errors="replace")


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


def ensure_worktree(
    repo_root: str | Path,
    task_id: int | str,
    *,
    name: str = "",
    branch: str = "",
    base_ref: str = "HEAD",
    setup_hook: str = "",
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    raw_name = str(name or f"task-{task_id}").strip()
    if not _SAFE_WT_NAME.fullmatch(raw_name):
        return {"ok": False, "error": f"非法 worktree 名称: {raw_name}"}
    target = (root / ".agents" / "worktrees" / raw_name).resolve()
    target_branch = str(branch or f"board/{raw_name}").strip()
    base = str(base_ref or "HEAD").strip()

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

    target.parent.mkdir(parents=True, exist_ok=True)
    code, _, err = _git_text(
        root, ["worktree", "add", "-b", target_branch, str(target), base], timeout=30, read_only=False,
    )
    if code != 0:
        # Branch may already exist from a prior run; attach directly if possible.
        code2, _, err2 = _git_text(
            root, ["worktree", "add", str(target), target_branch], timeout=30, read_only=False,
        )
        if code2 != 0:
            return {"ok": False, "error": (err2 or err or "git worktree add 失败").strip()[:400]}

    setup_log = _run_setup_hook(root, target, setup_hook=setup_hook)
    return {
        "ok": True,
        "reused": False,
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


def _main_repo_in_progress_git_op(root: Path) -> str:
    """Return active Git operation name if main repo is mid-merge/rebase/cherry-pick."""
    code, out, _ = _git_text(root, ["rev-parse", "--git-dir"], cwd=root, timeout=5)
    if code != 0 or not out.strip():
        return ""
    git_dir = Path(out.strip())
    if not git_dir.is_absolute():
        git_dir = (root / git_dir).resolve()
    for marker, label in (
        ("MERGE_HEAD", "merge"),
        ("REBASE_HEAD", "rebase"),
        ("rebase-merge", "rebase"),
        ("rebase-apply", "rebase"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
    ):
        if (git_dir / marker).exists():
            return label
    return ""


def integrate_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    mode: str = "patch",
    base_ref: str = "",
    cleanup: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    entry, kind = _find_registered(root, worktree_path)
    if kind == "missing" or not entry:
        return {"ok": False, "error": f"Worktree 未注册或不存在: {worktree_path}"}
    if kind == "main":
        return {"ok": False, "error": "不能将主工作区集成到自身"}
    wt = Path(entry["path"])
    if not wt.is_dir():
        return {"ok": False, "error": f"Worktree 目录不存在: {wt}"}

    mode_norm = str(mode or "patch").strip().lower()
    if mode_norm not in ("patch", "merge"):
        return {"ok": False, "error": f"不支持的集成模式: {mode}"}

    resolved_base = _resolve_base_ref(root, wt, base_ref)

    if mode_norm == "merge":
        c_dirty, out_dirty, _ = _git_text(root, ["status", "--porcelain=v1"], cwd=wt, timeout=8)
        if c_dirty == 0 and out_dirty.strip():
            return {"ok": False, "error": "merge 模式要求 Worktree 内没有未提交改动；请先提交或使用 patch 模式"}
        branch = str(entry.get("branch") or "")
        if not branch:
            return {"ok": False, "error": "Worktree 处于 detached HEAD，无法 merge，请使用 patch 模式"}
        if dry_run:
            # Prefer Git 2.38+ `merge-tree --write-tree` (zero working-tree mutation).
            c_mt, out_mt, err_mt = _git_text(root, ["merge-tree", "--write-tree", "HEAD", branch], cwd=root, timeout=20)
            if c_mt == 0:
                return {"ok": True, "dryRun": True, "conflict": False, "mode": "merge", "branch": branch}
            combined_mt = (err_mt or out_mt or "").lower()
            if "unknown" not in combined_mt and "usage:" not in combined_mt and c_mt == 1:
                return {"ok": False, "conflict": True, "error": "存在合并冲突，未修改主工作区", "conflictDetails": (err_mt or out_mt)[:1500]}
            # Fallback for Git < 2.38: isolated temporary detached worktree (never touch main workspace).
            with tempfile.TemporaryDirectory(prefix="meshbaton-merge-check-") as tmp_dir:
                tmp_wt = Path(tmp_dir) / "wt"
                c_add, _, err_add = _git_text(root, ["worktree", "add", "--detach", str(tmp_wt), "HEAD"], cwd=root, timeout=15, read_only=False)
                if c_add != 0:
                    return {"ok": False, "error": f"创建隔离预检工作区失败: {err_add[:400]}"}
                try:
                    c_m, out_m, err_m = _git_text(root, ["merge", "--no-commit", "--no-ff", branch], cwd=tmp_wt, timeout=20, read_only=False)
                    if c_m != 0:
                        return {"ok": False, "conflict": True, "error": "存在合并冲突，未修改主工作区", "conflictDetails": (err_m or out_m)[:1500]}
                    return {"ok": True, "dryRun": True, "conflict": False, "mode": "merge", "branch": branch}
                finally:
                    _git_text(root, ["worktree", "remove", "--force", str(tmp_wt)], cwd=root, timeout=10, read_only=False)
        in_prog = _main_repo_in_progress_git_op(root)
        if in_prog:
            return {"ok": False, "error": f"主工作区当前处于 {in_prog} 进行中，请先完成或中止后再集成"}
        c_m, out_m, err_m = _git_text(root, ["merge", "--no-ff", branch], cwd=root, timeout=20, read_only=False)
        if c_m != 0:
            _git_text(root, ["merge", "--abort"], cwd=root, timeout=10, read_only=False)
            return {"ok": False, "conflict": True, "error": "存在合并冲突，已自动回滚", "conflictDetails": (err_m or out_m)[:1500]}
        cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
        return {"ok": True, "mode": "merge", "branch": branch, "cleanedUp": bool(cleanup_res and cleanup_res.get("ok"))}

    # Default lightweight "patch" mode: applies tracked diff + untracked files without requiring commits
    c_p, patch_bytes, err_p = _git(root, ["diff", "--binary", resolved_base], cwd=wt, timeout=20)
    if c_p != 0:
        return {"ok": False, "error": err_p.decode("utf-8", errors="replace")[:400]}
    untracked = _untracked_files(root, wt)
    if not patch_bytes and not untracked:
        return {"ok": True, "noop": True, "message": "Worktree 无待集成改动"}

    collisions: list[str] = []
    for rel in untracked:
        src = wt / rel
        dst = root / rel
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
            "error": f"主工作区已存在同名新文件: {', '.join(collisions[:5])}",
            "conflictFiles": collisions,
        }

    if patch_bytes:
        c_chk, _, err_chk = _git(
            root, ["apply", "--check", "--3way"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False,
        )
        if c_chk != 0:
            return {
                "ok": False,
                "conflict": True,
                "error": "存在补丁冲突，未修改主工作区",
                "conflictDetails": err_chk.decode("utf-8", errors="replace")[:1500],
            }

    if dry_run:
        return {
            "ok": True,
            "dryRun": True,
            "conflict": False,
            "mode": "patch",
            "patchBytes": len(patch_bytes),
            "untrackedCount": len(untracked),
        }

    if patch_bytes:
        c_app, _, err_app = _git(
            root, ["apply", "--3way"], cwd=root, timeout=20, input_bytes=patch_bytes, read_only=False,
        )
        if c_app != 0:
            return {"ok": False, "conflict": True, "error": err_app.decode("utf-8", errors="replace")[:1500]}

    copied: list[str] = []
    for rel in untracked:
        src = wt / rel
        dst = root / rel
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied.append(rel)

    cleanup_res = remove_worktree(root, wt, force=True, delete_branch=True) if cleanup else None
    return {
        "ok": True,
        "mode": "patch",
        "patchBytes": len(patch_bytes),
        "copiedUntracked": copied,
        "cleanedUp": bool(cleanup_res and cleanup_res.get("ok")),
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
    if delete_branch and branch and (branch.startswith("board/") or branch.startswith("mas/")):
        c_b, _, _ = _git_text(root, ["branch", "-D", branch], timeout=10, read_only=False)
        branch_deleted = c_b == 0

    return {"ok": True, "removed": str(wt), "branch": branch, "branchDeleted": branch_deleted}
