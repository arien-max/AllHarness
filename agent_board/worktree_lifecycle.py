"""Worktree 生命周期引擎：快照/恢复、托管分支 GC、保留策略、冲突雷达与零 Token 确定性合并。"""
from __future__ import annotations

import difflib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

from . import worktree_mgr, worktree_policy

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_VERIFY_PREFIX = "_verify-"
_RADAR_LOCK = threading.Lock()
_RADAR_MEMO: dict[int, tuple[Any, ...]] = {}
_RADAR_LAST: dict[str, Any] = {"ts": 0.0, "items": [], "peerConflicts": []}
_RADAR_LAST_BY_REPO: dict[str, dict[str, Any]] = {}
_MAINT_LAST: dict[str, Any] = {"ts": 0.0}


def _sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(label or "").strip()).strip("-.")
    return cleaned[:48] or "wt"


def _snapshot_commit(root: Path, wt: Path, *, label: str = "") -> dict[str, Any]:
    """在临时 index 中把工作区当前状态（含未跟踪文件）生成独立 commit，不改动真实 index。"""
    if not wt.is_dir():
        return {"ok": False, "error": f"Worktree 目录不存在: {wt}"}
    c_h, out_h, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=wt, timeout=8)
    head_sha = out_h.strip() if c_h == 0 else ""
    if not head_sha:
        return {"ok": False, "error": "无法解析 Worktree HEAD"}

    c_ip, idx_out, _ = worktree_mgr._git_text(root, ["rev-parse", "--git-path", "index"], cwd=wt, timeout=6)
    real_idx = Path(idx_out.strip()) if (c_ip == 0 and idx_out.strip()) else (wt / ".git" / "index")
    if not real_idx.is_absolute():
        real_idx = (wt / real_idx).resolve()

    c_ut, out_ut, _ = worktree_mgr._git_text(root, ["ls-files", "--others", "--exclude-standard"], cwd=wt, timeout=10)
    untracked_cnt = len([ln for ln in out_ut.splitlines() if ln.strip()]) if c_ut == 0 else 0

    try:
        with tempfile.TemporaryDirectory(prefix="ah-snap-") as tmp_dir:
            tmp_idx = Path(tmp_dir) / "index"
            if real_idx.is_file():
                shutil.copy2(real_idx, tmp_idx)
            idx_env = {"GIT_INDEX_FILE": str(tmp_idx)}
            add_flag = "-u" if untracked_cnt > 1000 else "-A"
            add_timeout = min(45, 20 + (untracked_cnt // 250) * 5)
            c_add, _, err_add_b = worktree_mgr._git(
                root, ["add", add_flag], cwd=wt, timeout=add_timeout, read_only=False, extra_env=idx_env,
            )
            if c_add != 0:
                err_add = err_add_b.decode("utf-8", errors="replace")
                return {"ok": False, "error": (err_add or "git add 失败")[:300]}
            c_wt, tree_out_b, err_wt_b = worktree_mgr._git(
                root, ["write-tree"], cwd=wt, timeout=15, read_only=False, extra_env=idx_env,
            )
            tree_out = tree_out_b.decode("utf-8", errors="replace").strip()
            if c_wt != 0 or not tree_out:
                err_wt = err_wt_b.decode("utf-8", errors="replace")
                return {"ok": False, "error": (err_wt or "git write-tree 失败")[:300]}
            tree_sha = tree_out
            c_ht, head_tree_out, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD^{tree}"], cwd=wt, timeout=8)
            if c_ht == 0 and tree_sha == head_tree_out.strip():
                return {"ok": True, "empty": True, "sha": head_sha}
            msg = f"allharness snapshot {label}".strip()
            c_cm, cm_out, err_cm = worktree_mgr._git_text(
                root, ["commit-tree", tree_sha, "-p", head_sha, "-m", msg],
                cwd=wt, timeout=15, read_only=False,
            )
            if c_cm != 0 or not cm_out.strip():
                return {"ok": False, "error": (err_cm or "git commit-tree 失败")[:300]}
            return {"ok": True, "empty": False, "sha": cm_out.strip(), "headSha": head_sha}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def snapshot_worktree(repo_root: str | Path, worktree_path: str | Path, *, label: str = "") -> dict[str, Any]:
    """为工作区创建不可变 Git 快照引用（refs/allharness/snapshots/...），清理前零丢失兜底。"""
    root = Path(repo_root).resolve()
    wt = Path(worktree_path)
    if not wt.is_absolute():
        wt = (root / wt).resolve()
    res = _snapshot_commit(root, wt, label=label or wt.name)
    if not res.get("ok"):
        return res
    sha = str(res.get("sha") or "")
    if res.get("empty"):
        c_mh, out_mh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=root, timeout=6)
        main_sha = out_mh.strip() if c_mh == 0 else ""
        if not sha or sha == main_sha:
            return {"ok": True, "empty": True, "sha": sha, "ref": ""}
    tag = _sanitize_label(label or wt.name)
    ref = f"refs/allharness/snapshots/{tag}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    c_up, _, err_up = worktree_mgr._git_text(
        root, ["update-ref", ref, sha], cwd=root, timeout=10, read_only=False,
    )
    if c_up != 0:
        return {"ok": False, "error": (err_up or "update-ref 失败")[:300]}
    return {"ok": True, "empty": False, "ref": ref, "sha": sha}


def list_snapshots(repo_root: str | Path) -> list[dict[str, Any]]:
    root = Path(repo_root).resolve()
    from . import gateway_turbo
    return gateway_turbo.GLOBAL_CACHE.get_or_compute(
        "worktrees",
        ("snapshots", str(root)),
        lambda: _list_snapshots_uncached(root),
        ttl=8.0,
        swr=20.0,
    )


def _list_snapshots_uncached(root: Path) -> list[dict[str, Any]]:
    code, out, _ = worktree_mgr._git_text(
        root,
        [
            "for-each-ref",
            "--sort=-committerdate",
            "--format=%(refname)|%(objectname:short)|%(committerdate:unix)|%(subject)",
            "refs/allharness/snapshots",
        ],
        timeout=10,
    )
    if code != 0 or not out.strip():
        return []
    items: list[dict[str, Any]] = []
    for ln in out.splitlines():
        parts = ln.split("|", 3)
        if len(parts) < 4:
            continue
        items.append({
            "ref": parts[0],
            "sha": parts[1],
            "ts": int(parts[2]) if parts[2].isdigit() else 0,
            "subject": parts[3],
        })
    return items


def prune_snapshots(repo_root: str | Path, keep: int) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    keep_n = max(0, int(keep))
    snaps = list_snapshots(root)
    removed: list[str] = []
    for item in snaps[keep_n:]:
        ref = str(item.get("ref") or "")
        if not ref.startswith("refs/allharness/snapshots/"):
            continue
        c_del, _, _ = worktree_mgr._git_text(root, ["update-ref", "-d", ref], timeout=8, read_only=False)
        if c_del == 0:
            removed.append(ref)
    if removed:
        from . import gateway_turbo
        gateway_turbo.GLOBAL_CACHE.invalidate_namespace("worktrees")
    return {"ok": True, "removed": removed, "kept": min(len(snaps), keep_n)}


def prune_archives(repo_root: str | Path, keep: int = 60) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    keep_n = max(0, int(keep))
    code, out, _ = worktree_mgr._git_text(
        root,
        ["for-each-ref", "--sort=-committerdate", "--format=%(refname)", "refs/allharness/archive"],
        timeout=10,
    )
    if code != 0 or not out.strip():
        return {"ok": True, "removed": [], "kept": 0}
    refs = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("refs/allharness/archive/")]
    removed: list[str] = []
    for ref in refs[keep_n:]:
        c_del, _, _ = worktree_mgr._git_text(root, ["update-ref", "-d", ref], timeout=8, read_only=False)
        if c_del == 0:
            removed.append(ref)
    return {"ok": True, "removed": removed, "kept": min(len(refs), keep_n)}


def restore_snapshot(
    repo_root: str | Path,
    ref: str,
    task_id: int | str,
    *,
    name: str | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    ref_s = str(ref or "").strip()
    if not ref_s.startswith("refs/allharness/") or ref_s.startswith("-"):
        return {"ok": False, "error": "非法快照引用（仅允许 refs/allharness/*）"}
    c_rev, out_rev, err_rev = worktree_mgr._git_text(root, ["rev-parse", "--verify", f"{ref_s}^{{commit}}"], timeout=8)
    if c_rev != 0 or not out_rev.strip():
        return {"ok": False, "error": (err_rev or f"快照引用不存在: {ref_s}")[:300]}
    sha = out_rev.strip()
    ts = int(time.time())
    uniq = uuid.uuid4().hex[:6]
    wt_name = str(name or f"restore-{task_id}-{ts}-{uniq}")
    wt_branch = str(branch or f"board/restore-{task_id}-{ts}-{uniq}")
    wt_res = worktree_mgr.ensure_worktree(
        root,
        task_id,
        name=wt_name,
        branch=wt_branch,
        base_ref=sha,
        run_setup=False,
    )
    return {**wt_res, "restoredFrom": ref_s, "sha": sha}


def gc_managed_branches(
    repo_root: str | Path,
    *,
    prefixes: list[str] | tuple[str, ...] = ("board/", "mcp/", "mas/"),
    min_age_sec: float = 3600.0,
    active_tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    dry_run: bool = False,
) -> dict[str, Any]:
    """清理已合并入主干的受管旧分支（先打 archive ref 兜底），绝不触碰未合并与外部工具分支。"""
    root = Path(repo_root).resolve()
    now = time.time()
    min_age = max(0.0, float(min_age_sec))
    active_ids = {
        str(t.get("id"))
        for t in (active_tasks or ())
        if isinstance(t, dict) and t.get("id") is not None
        and str(t.get("status") or "active").strip().lower() in ("active", "waiting", "queued", "running")
    }

    deleted: list[str] = []
    archived: list[str] = []
    kept_unmerged: list[str] = []
    external: list[str] = []

    with worktree_mgr.git_repo_lock(root):
        c_mh, out_mh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], timeout=8)
        if c_mh != 0 or not out_mh.strip():
            return {"ok": False, "deleted": [], "archived": [], "keptUnmerged": [], "external": []}
        main_sha = out_mh.strip()

        checked_out = {
            str(entry.get("branch") or "")
            for entry in worktree_mgr._parse_porcelain(root)
            if entry.get("branch")
        }

        for ext_prefix in ("refs/heads/codex/", "refs/heads/claude/"):
            c_e, out_e, _ = worktree_mgr._git_text(root, ["for-each-ref", "--format=%(refname:short)", ext_prefix], timeout=8)
            if c_e == 0:
                external.extend([ln.strip() for ln in out_e.splitlines() if ln.strip()])

        seen_branches: set[str] = set()
        for raw_prefix in prefixes:
            pfx = str(raw_prefix or "").strip().lstrip("/")
            if not pfx:
                continue
            ref_glob = f"refs/heads/{pfx}*" if not pfx.endswith("*") else f"refs/heads/{pfx}"
            c_r, out_r, _ = worktree_mgr._git_text(
                root,
                ["for-each-ref", "--format=%(refname:short)|%(committerdate:unix)|%(objectname)", ref_glob],
                timeout=10,
            )
            if c_r != 0 or not out_r.strip():
                continue
            for ln in out_r.splitlines():
                parts = ln.split("|", 2)
                if len(parts) != 3:
                    continue
                br, ts_s, sha = parts[0].strip(), parts[1].strip(), parts[2].strip()
                if not br or br in seen_branches:
                    continue
                seen_branches.add(br)
                if br in checked_out:
                    continue
                comm_ts = float(ts_s) if ts_s.isdigit() else now
                if (now - comm_ts) < min_age:
                    continue
                if any(re.search(rf"(?:^|[-/])task-{re.escape(tid)}(?:$|[-/])", br) for tid in active_ids):
                    continue
                c_anc, _, _ = worktree_mgr._git_text(
                    root, ["merge-base", "--is-ancestor", sha, main_sha], timeout=8,
                )
                if c_anc == 0:
                    arch_ref = f"refs/allharness/archive/{br}"
                    if not dry_run:
                        worktree_mgr._git_text(root, ["update-ref", arch_ref, sha], timeout=8, read_only=False)
                        c_del, _, _ = worktree_mgr._git_text(root, ["branch", "-D", br], timeout=8, read_only=False)
                        if c_del == 0:
                            deleted.append(br)
                            archived.append(arch_ref)
                    else:
                        deleted.append(br)
                        archived.append(arch_ref)
                else:
                    kept_unmerged.append(br)

    return {
        "ok": True,
        "dryRun": bool(dry_run),
        "deleted": deleted,
        "archived": archived,
        "keptUnmerged": kept_unmerged,
        "external": external,
    }


def enforce_retention(
    repo_root: str | Path,
    state_dir: str | Path | None,
    tasks: list[dict[str, Any]] | None,
    max_keep: int,
    *,
    dry_run: bool = False,
    path_lock_fn: Any = None,
    is_active_path_fn: Any = None,
    exclude_paths: set[str] | None = None,
) -> dict[str, Any]:
    """受管非预热 worktree 超过上限时，按最久未改动顺序淘汰孤儿工作区（先快照后删）。"""
    del state_dir
    root = Path(repo_root).resolve()
    cap = max(1, int(max_keep))
    excl = {worktree_mgr._norm_path(p) for p in (exclude_paths or ())}
    worktree_mgr.invalidate_list_cache(root)
    rows = worktree_mgr.list_worktrees(root, tasks=tasks, include_stats=False)
    managed_rows = [
        r for r in rows
        if r.get("managed")
        and not r.get("pooled")
        and worktree_mgr._norm_path(r["path"]) not in excl
        and not Path(r["path"]).name.startswith((worktree_mgr._POOL_WARM_PREFIX, _VERIFY_PREFIX))
    ]
    if len(managed_rows) <= cap:
        return {"ok": True, "removed": [], "kept": len(managed_rows)}

    orphans = [r for r in managed_rows if r.get("orphan") and not r.get("clientHistory")]

    def _mtime(row: dict[str, Any]) -> float:
        try:
            return Path(row["path"]).stat().st_mtime
        except OSError:
            return 0.0

    orphans.sort(key=_mtime)
    excess = len(managed_rows) - cap
    removed: list[str] = []
    for row in orphans[:excess]:
        p = str(row["path"])
        if dry_run:
            if callable(is_active_path_fn) and is_active_path_fn(p):
                continue
            removed.append(p)
            continue
        if callable(path_lock_fn):
            with path_lock_fn(p):
                if callable(is_active_path_fn) and is_active_path_fn(p):
                    continue
                rm = worktree_mgr.remove_worktree(root, p, force=True, delete_branch=True, snapshot=True)
        else:
            if callable(is_active_path_fn) and is_active_path_fn(p):
                continue
            rm = worktree_mgr.remove_worktree(root, p, force=True, delete_branch=True, snapshot=True)
        if rm.get("ok"):
            removed.append(p)
    return {"ok": True, "removed": removed, "kept": len(managed_rows) - len(removed)}


def _parse_dirty_paths(status_out: str) -> list[str]:
    paths: list[str] = []
    for ln in (status_out or "").splitlines():
        if len(ln) <= 3:
            continue
        p = ln[3:].strip().split(" -> ")[-1].replace("\\", "/").strip("/")
        if p:
            paths.append(p)
    return paths


def sync_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    strategy: str = "rebase",
    dry_run: bool = False,
    snapshot: bool = True,
) -> dict[str, Any]:
    """Safely synchronize a clean worktree with main HEAD (`rebase` / `ff-only` / `merge`)."""
    root = Path(repo_root).resolve()
    strat = str(strategy or "rebase").strip().lower()
    if strat not in ("rebase", "ff-only", "merge"):
        return {"ok": False, "error": f"不支持的同步策略: {strategy}"}

    entry, kind = worktree_mgr._find_registered(root, worktree_path)
    if kind == "main":
        return {"ok": False, "error": "主工作区无需同步到自身"}
    if kind == "missing" or not entry:
        return {"ok": False, "error": f"Worktree 未注册或不存在: {worktree_path}"}
    wt = Path(entry["path"])
    if not wt.is_dir():
        return {"ok": False, "error": f"Worktree 目录不存在: {wt}"}

    c_st, out_st, _ = worktree_mgr._git_text(root, ["status", "--porcelain=v1"], cwd=wt, timeout=8)
    if c_st != 0:
        return {"ok": False, "error": "无法读取 Worktree 状态"}
    dirty_lines = [ln for ln in out_st.splitlines() if ln.strip()]
    if dirty_lines:
        return {
            "ok": False,
            "dirty": True,
            "dirtyCount": len(dirty_lines),
            "error": "Worktree 存在未提交改动，拒绝自动同步以免覆盖工作；请先提交或暂存",
        }

    c_mh, out_mh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=root, timeout=8)
    c_wh, out_wh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=wt, timeout=8)
    main_sha = out_mh.strip() if c_mh == 0 else ""
    wt_head = out_wh.strip() if c_wh == 0 else ""
    if not main_sha or not wt_head:
        return {"ok": False, "error": "无法解析主仓或 Worktree HEAD"}

    c_bh, out_bh, _ = worktree_mgr._git_text(root, ["rev-list", "--count", f"HEAD..{main_sha}"], cwd=wt, timeout=8)
    behind = int(out_bh.strip()) if (c_bh == 0 and out_bh.strip().isdigit()) else 0
    c_ah, out_ah, _ = worktree_mgr._git_text(root, ["rev-list", "--count", f"{main_sha}..HEAD"], cwd=wt, timeout=8)
    ahead = int(out_ah.strip()) if (c_ah == 0 and out_ah.strip().isdigit()) else 0

    if behind == 0:
        return {"ok": True, "noop": True, "behind": 0, "ahead": ahead, "head": wt_head, "message": "已与主干同步"}

    c_mt, out_mt, _ = worktree_mgr._git_text(
        root, ["merge-tree", "--write-tree", "--name-only", "--no-messages", main_sha, wt_head],
        cwd=root, timeout=20,
    )
    if c_mt == 1:
        c_files: list[str] = []
        seen_c: set[str] = set()
        for ln in out_mt.splitlines()[1:]:
            f = ln.strip().replace("\\", "/")
            if not f:
                break
            if f not in seen_c:
                seen_c.add(f)
                c_files.append(f)
        return {
            "ok": False,
            "conflict": True,
            "behind": behind,
            "ahead": ahead,
            "conflictFiles": c_files,
            "error": "与主干存在预测合并冲突，已中止同步（Worktree 未修改）",
        }

    eff_strat = "ff-only" if ahead == 0 else strat
    if dry_run:
        return {
            "ok": True,
            "dryRun": True,
            "conflict": False,
            "behind": behind,
            "ahead": ahead,
            "strategy": eff_strat,
        }

    snap_ref = ""
    with worktree_mgr.git_repo_lock(root):
        c_st2, out_st2, _ = worktree_mgr._git_text(root, ["status", "--porcelain=v1"], cwd=wt, timeout=8)
        dirty2 = [ln for ln in out_st2.splitlines() if ln.strip()] if c_st2 == 0 else []
        if dirty2:
            return {
                "ok": False,
                "dirty": True,
                "dirtyCount": len(dirty2),
                "error": "Worktree 存在未提交改动，拒绝自动同步",
            }
        if ahead > 0 and snapshot:
            s_res = snapshot_worktree(root, wt, label=f"pre-sync-{wt.name}")
            if not s_res.get("ok"):
                return {"ok": False, "error": f"同步前快照失败，已中止: {s_res.get('error') or 'snapshot failed'}"}
            snap_ref = str(s_res.get("ref") or "")

        if eff_strat == "ff-only":
            c_op, _, err_op = worktree_mgr._git_text(root, ["merge", "--ff-only", main_sha], cwd=wt, timeout=20, read_only=False)
            if c_op != 0:
                return {"ok": False, "conflict": True, "snapshotRef": snap_ref, "error": (err_op or "fast-forward 同步失败").strip()[:400]}
        elif eff_strat == "rebase":
            c_op, out_op, err_op = worktree_mgr._git_text(root, ["rebase", main_sha], cwd=wt, timeout=30, read_only=False)
            if c_op != 0:
                worktree_mgr._git_text(root, ["rebase", "--abort"], cwd=wt, timeout=10, read_only=False)
                return {
                    "ok": False,
                    "conflict": True,
                    "aborted": True,
                    "snapshotRef": snap_ref,
                    "error": ((err_op or out_op) or "rebase 冲突，已自动回滚").strip()[:400],
                }
        else:
            c_op, out_op, err_op = worktree_mgr._git_text(root, ["merge", "--no-edit", main_sha], cwd=wt, timeout=30, read_only=False)
            if c_op != 0:
                worktree_mgr._git_text(root, ["merge", "--abort"], cwd=wt, timeout=10, read_only=False)
                return {
                    "ok": False,
                    "conflict": True,
                    "aborted": True,
                    "snapshotRef": snap_ref,
                    "error": ((err_op or out_op) or "merge 冲突，已自动回滚").strip()[:400],
                }

    worktree_mgr.invalidate_list_cache(root)
    _, out_nh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=wt, timeout=8)
    return {
        "ok": True,
        "synced": True,
        "strategy": eff_strat,
        "prevHead": wt_head,
        "newHead": out_nh.strip() or main_sha,
        "behindBefore": behind,
        "ahead": ahead,
        "snapshotRef": snap_ref,
    }


def _scopes_overlap_for_radar(scopes_a: list[str], scopes_b: list[str], repo_root: Path) -> bool:
    if not scopes_a or not scopes_b:
        return True
    try:
        from .store_helpers import _overlap
        return bool(_overlap(scopes_a, scopes_b, repo_root=repo_root))
    except Exception:
        return True


def scan_radar(
    repo_root: str | Path,
    tasks: list[dict[str, Any]] | None,
    *,
    memory: worktree_policy.ConflictMemory | None = None,
    notify: Callable[[int, str], Any] | None = None,
    auto_sync: bool = False,
    active_port_paths: set[str] | None = None,
) -> list[dict[str, Any]]:
    """无侵入预测活跃 worktree 与主干/彼此间的未来冲突、落后提交数、越界写主仓及可选安全自动同步。"""
    root = Path(repo_root).resolve()
    repo_norm = worktree_mgr._norm_path(root)
    policy = worktree_policy.load_worktree_policy(root)
    auto_sync_mode = str(policy.get("autoSync") or "notify").strip().lower()
    port_set = {worktree_mgr._norm_path(p) for p in (active_port_paths or ())}

    c_mh, out_mh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], timeout=8)
    if c_mh != 0 or not out_mh.strip():
        return []
    main_sha = out_mh.strip()

    c_rd, out_rd, _ = worktree_mgr._git_text(root, ["status", "--porcelain=v1"], cwd=root, timeout=8)
    main_dirty = _parse_dirty_paths(out_rd) if c_rd == 0 else []
    registered = {worktree_mgr._norm_path(w["path"]): w for w in worktree_mgr._parse_porcelain(root)}

    results: list[dict[str, Any]] = []
    wt_entries: list[dict[str, Any]] = []
    for t in (tasks or ()):
        if not isinstance(t, dict):
            continue
        if str(t.get("status") or "active").strip().lower() not in ("active", "waiting"):
            continue
        wt_raw = str(t.get("worktree") or "").strip()
        if not wt_raw:
            continue
        tid = int(t.get("id") or 0)
        wt = Path(wt_raw)
        if not wt.is_absolute():
            wt = root / wt
        wt = wt.resolve()
        wt_norm = worktree_mgr._norm_path(wt)
        if wt_norm not in registered or not wt.is_dir():
            continue

        c_bh, out_bh, _ = worktree_mgr._git_text(root, ["rev-list", "--count", f"HEAD..{main_sha}"], cwd=wt, timeout=8)
        behind = int(out_bh.strip()) if (c_bh == 0 and out_bh.strip().isdigit()) else 0

        snap = _snapshot_commit(root, wt, label=f"radar-t{tid}")
        wt_commit = str(snap.get("sha") or "") if snap.get("ok") else ""
        if not wt_commit:
            c_wh, out_wh, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=wt, timeout=6)
            wt_commit = out_wh.strip() if c_wh == 0 else ""

        conflict = False
        conflict_files: list[str] = []
        if wt_commit:
            c_mt, out_mt, _ = worktree_mgr._git_text(
                root, ["merge-tree", "--write-tree", "--name-only", "--no-messages", main_sha, wt_commit],
                cwd=root, timeout=20,
            )
            if c_mt == 1:
                conflict = True
                seen: set[str] = set()
                for ln in out_mt.splitlines()[1:]:
                    f = ln.strip().replace("\\", "/")
                    if not f:
                        break
                    if f not in seen:
                        seen.add(f)
                        conflict_files.append(f)

        scopes = [worktree_policy.norm_scope_entry(s) for s in (t.get("fullScope") or t.get("scope") or ())]
        scopes = [s for s in scopes if s and s not in (".", "*")]
        escape_files = [
            dp for dp in main_dirty
            if any(dp == sc or dp.startswith(sc + "/") for sc in scopes)
        ]

        if memory is not None and conflict_files:
            memory.record(conflict_files, weight=0.5)

        auto_synced = False
        if auto_sync and auto_sync_mode == "rebase" and behind > 0 and not conflict and wt_norm not in port_set:
            sync_res = sync_worktree(root, wt, strategy="rebase", dry_run=False, snapshot=True)
            if sync_res.get("ok") and sync_res.get("synced"):
                auto_synced = True
                behind = 0
                c_wh2, out_wh2, _ = worktree_mgr._git_text(root, ["rev-parse", "HEAD"], cwd=wt, timeout=6)
                if c_wh2 == 0 and out_wh2.strip():
                    wt_commit = out_wh2.strip()

        item: dict[str, Any] = {
            "taskId": tid,
            "repoRoot": str(root),
            "path": str(wt),
            "behind": behind,
            "conflict": conflict,
            "files": conflict_files,
            "escape": escape_files,
            "peerConflicts": [],
            "autoSynced": auto_synced,
        }
        results.append(item)
        wt_entries.append({"item": item, "tid": tid, "wt": wt, "commit": wt_commit, "scopes": scopes})

    # Cross-worktree peer conflict prediction (bounded: <=12 worktrees, <=24 pairs)
    peer_conflicts: list[dict[str, Any]] = []
    pair_checks = 0
    capped = [e for e in wt_entries if e["commit"]][:12]
    for i, ea in enumerate(capped):
        for eb in capped[i + 1:]:
            if pair_checks >= 24:
                break
            if ea["tid"] == eb["tid"] or worktree_mgr._norm_path(ea["wt"]) == worktree_mgr._norm_path(eb["wt"]):
                continue
            if not _scopes_overlap_for_radar(ea["scopes"], eb["scopes"], root):
                continue
            pair_checks += 1
            c_pm, out_pm, _ = worktree_mgr._git_text(
                root, ["merge-tree", "--write-tree", "--name-only", "--no-messages", ea["commit"], eb["commit"]],
                cwd=root, timeout=15,
            )
            if c_pm == 1:
                p_files: list[str] = []
                seen_p: set[str] = set()
                for ln in out_pm.splitlines()[1:]:
                    f = ln.strip().replace("\\", "/")
                    if not f:
                        break
                    if f not in seen_p:
                        seen_p.add(f)
                        p_files.append(f)
                if p_files:
                    if memory is not None:
                        memory.record(p_files, weight=0.5)
                    peer_rec = {
                        "repoRoot": str(root),
                        "taskA": ea["tid"],
                        "taskB": eb["tid"],
                        "pathA": str(ea["wt"]),
                        "pathB": str(eb["wt"]),
                        "files": p_files[:10],
                    }
                    peer_conflicts.append(peer_rec)
                    ea["item"]["peerConflicts"].append({"peerTaskId": eb["tid"], "files": p_files[:5]})
                    eb["item"]["peerConflicts"].append({"peerTaskId": ea["tid"], "files": p_files[:5]})
        if pair_checks >= 24:
            break

    if notify is not None:
        for item in results:
            tid = int(item.get("taskId") or 0)
            if tid <= 0:
                continue
            c_files = list(item.get("files") or ())
            e_files = list(item.get("escape") or ())
            p_list = list(item.get("peerConflicts") or ())
            if not (c_files or e_files or p_list):
                if item.get("autoSynced"):
                    try:
                        notify(tid, "冲突雷达：已安全自动 rebase 同步至主干最新提交")
                    except Exception:
                        pass
                continue
            peer_fp = tuple((int(p["peerTaskId"]), tuple(sorted(p["files"]))) for p in p_list)
            fp = (repo_norm, tuple(sorted(c_files)), tuple(sorted(e_files)), peer_fp, 1 if item["behind"] > 0 else 0)
            with _RADAR_LOCK:
                prev_fp = _RADAR_MEMO.get(tid)
                changed = prev_fp != fp
                if changed:
                    _RADAR_MEMO[tid] = fp
            if changed:
                parts: list[str] = []
                if c_files:
                    parts.append(
                        f"冲突雷达：主干已前进 {item['behind']} 个提交，预测与 {', '.join(c_files[:5])} 冲突，建议尽早同步/合入"
                    )
                if p_list:
                    peers_str = "、".join(f"#{p['peerTaskId']}({', '.join(p['files'][:3])})" for p in p_list[:3])
                    parts.append(f"并行 Worktree 交叉冲突预警：{peers_str}")
                if e_files:
                    parts.append(f"疑似越界写主仓：{', '.join(e_files[:5])}")
                try:
                    notify(tid, "；".join(parts))
                except Exception:
                    pass

    now_ts = time.time()
    with _RADAR_LOCK:
        _RADAR_LAST_BY_REPO[repo_norm] = {
            "ts": now_ts,
            "repoRoot": str(root),
            "items": results,
            "peerConflicts": peer_conflicts,
        }
        agg_items: list[dict[str, Any]] = []
        agg_peers: list[dict[str, Any]] = []
        for entry_r in _RADAR_LAST_BY_REPO.values():
            agg_items.extend(entry_r.get("items") or ())
            agg_peers.extend(entry_r.get("peerConflicts") or ())
        _RADAR_LAST["ts"] = now_ts
        _RADAR_LAST["items"] = agg_items
        _RADAR_LAST["peerConflicts"] = agg_peers
    return results


def get_radar_snapshot(repo_root: str | Path | None = None) -> dict[str, Any]:
    with _RADAR_LOCK:
        if repo_root is not None:
            r_norm = worktree_mgr._norm_path(repo_root)
            rec = _RADAR_LAST_BY_REPO.get(r_norm)
            if rec is not None:
                return {
                    "ts": rec["ts"],
                    "repoRoot": rec["repoRoot"],
                    "items": list(rec["items"]),
                    "peerConflicts": list(rec["peerConflicts"]),
                    "maintenance": dict(_MAINT_LAST),
                }
        return {
            "ts": _RADAR_LAST["ts"],
            "items": list(_RADAR_LAST["items"]),
            "peerConflicts": list(_RADAR_LAST.get("peerConflicts") or ()),
            "maintenance": dict(_MAINT_LAST),
        }


def union_merge(base: str, ours: str, theirs: str) -> str | None:
    """纯追加式（append-only）零 Token 三方合并；若任一方有替换或删除则退回 None。"""
    base_l = base.splitlines(keepends=True)
    ours_l = ours.splitlines(keepends=True)
    theirs_l = theirs.splitlines(keepends=True)

    sm_o = difflib.SequenceMatcher(None, base_l, ours_l)
    sm_t = difflib.SequenceMatcher(None, base_l, theirs_l)

    ins_o: dict[int, list[str]] = {}
    for tag, i1, _i2, j1, j2 in sm_o.get_opcodes():
        if tag in ("replace", "delete"):
            return None
        if tag == "insert":
            ins_o.setdefault(i1, []).extend(ours_l[j1:j2])

    ins_t: dict[int, list[str]] = {}
    for tag, i1, _i2, j1, j2 in sm_t.get_opcodes():
        if tag in ("replace", "delete"):
            return None
        if tag == "insert":
            ins_t.setdefault(i1, []).extend(theirs_l[j1:j2])

    out: list[str] = []
    for i in range(len(base_l) + 1):
        o_blk = ins_o.get(i) or []
        t_blk = ins_t.get(i) or []
        if o_blk:
            out.extend(o_blk)
        if t_blk and t_blk != o_blk:
            out.extend(t_blk)
        if i < len(base_l):
            out.append(base_l[i])
    return "".join(out)


def deterministic_plan(
    repo_root: str | Path,
    wt_path: str | Path,
    base_ref: str,
    policy: dict[str, Any],
    changed_files: list[str],
) -> dict[str, Any]:
    del repo_root, wt_path, base_ref
    union_globs = list(policy.get("unionFiles") or ())
    regen_entries = list(policy.get("regenerate") or ())
    union_matched: list[str] = []
    regen_matched: list[tuple[dict[str, Any], list[str]]] = []

    for f in changed_files:
        if any(worktree_policy.glob_match(f, g) for g in union_globs):
            union_matched.append(f)

    for entry in regen_entries:
        g = str(entry.get("glob") or "")
        hits = [f for f in changed_files if worktree_policy.glob_match(f, g)]
        if hits:
            regen_matched.append((entry, hits))

    return {"union": union_matched, "regen": regen_matched}


def apply_union(
    repo_root: str | Path,
    wt_path: str | Path,
    base_ref: str,
    files: list[str],
    *,
    dry_run: bool = False,
) -> list[str] | None:
    """对匹配 unionFiles 的文件做零 Token 合并；全部通过才落盘。"""
    if not files:
        return []
    root = Path(repo_root).resolve()
    wt = Path(wt_path).resolve()
    merged_contents: dict[Path, str] = {}

    for rel in files:
        dst = worktree_mgr._safe_rel(root, rel)
        src = worktree_mgr._safe_rel(wt, rel)
        if not dst or not src or not src.is_file():
            return None
        c_b, base_txt, _ = worktree_mgr._git_text(root, ["show", f"{base_ref}:{rel}"], cwd=root, timeout=8)
        base_str = base_txt if c_b == 0 else ""
        try:
            ours_str = dst.read_text(encoding="utf-8") if dst.is_file() else ""
            theirs_str = src.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        merged = union_merge(base_str, ours_str, theirs_str)
        if merged is None:
            return None
        merged_contents[dst] = merged

    if not dry_run:
        for dst, content in merged_contents.items():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
    return list(files)


def run_regenerate(repo_root: str | Path, entries: list[tuple[dict[str, Any], list[str]]]) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    logs: list[str] = []
    ok_all = True
    for entry, hits in entries:
        raw_cmd = list(entry.get("cmd") or ())
        cmd: list[str] = []
        for tok in raw_cmd:
            if tok == "{files}":
                cmd.extend(hits)
            else:
                cmd.append(tok)
        try:
            proc = subprocess.run(
                cmd, cwd=str(root), capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=int(entry.get("timeoutSec") or 60),
                stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
            )
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-600:]
            logs.append(f"[rc={proc.returncode}] {' '.join(cmd[:4])}: {tail}")
            if proc.returncode != 0:
                ok_all = False
        except Exception as exc:
            ok_all = False
            logs.append(f"[err] {' '.join(cmd[:4])}: {exc}")
    return {"ok": ok_all, "log": "\n".join(logs)}


def speculative_verify(
    repo_root: str | Path,
    wt_path: str | Path,
    base_ref: str,
    policy: dict[str, Any],
    changed_files: list[str],
) -> dict[str, Any]:
    """在临时隔离验证 worktree 中先试合再跑策略校验，避免语义冲突污染主仓。"""
    root = Path(repo_root).resolve()
    wt = Path(wt_path).resolve()
    entries = list(policy.get("integrateVerify") or ())
    matched_entries: list[tuple[dict[str, Any], list[str]]] = []
    for entry in entries:
        g = str(entry.get("glob") or "")
        hits = [f for f in changed_files if worktree_policy.glob_match(f, g)]
        if hits:
            matched_entries.append((entry, hits))
    if not matched_entries:
        return {"ok": True, "log": "", "skipped": True}

    scratch = root / ".agents" / "worktrees" / f"{_VERIFY_PREFIX}{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    logs: list[str] = []
    try:
        c_add, _, err_add = worktree_mgr._git_text(
            root, ["worktree", "add", "--detach", "--no-checkout", str(scratch), "HEAD"],
            cwd=root, timeout=20, read_only=False,
        )
        if c_add != 0:
            return {"ok": False, "log": f"创建验证 worktree 失败: {(err_add or '').strip()[:300]}"}

        sparse_targets = sorted({f for _, hits in matched_entries for f in hits})
        c_sp, _, err_sp = worktree_mgr._git_text(
            root, ["sparse-checkout", "set", "--no-cone", *sparse_targets],
            cwd=scratch, timeout=15, read_only=False,
        )
        if c_sp != 0:
            return {"ok": False, "log": f"sparse-checkout 失败: {(err_sp or '').strip()[:300]}"}
        c_co, _, err_co = worktree_mgr._git_text(root, ["checkout"], cwd=scratch, timeout=20, read_only=False)
        if c_co != 0:
            return {"ok": False, "log": f"验证 worktree checkout 失败: {(err_co or '').strip()[:300]}"}

        c_p, patch_bytes, _ = worktree_mgr._git(
            root, ["diff", "--binary", "--full-index", base_ref, "--", *sparse_targets],
            cwd=wt, timeout=20,
        )
        if c_p == 0 and patch_bytes:
            c_app, out_app, err_app = worktree_mgr._git(
                root, ["apply", "--3way"], cwd=scratch, timeout=20,
                input_bytes=patch_bytes, read_only=False,
            )
            if c_app != 0 or b"with conflicts" in (out_app + err_app):
                return {"ok": False, "log": "speculative apply failed"}

        untracked_set = set(worktree_mgr._untracked_files(root, wt))
        for rel in sparse_targets:
            if rel in untracked_set:
                src = worktree_mgr._safe_rel(wt, rel)
                dst = worktree_mgr._safe_rel(scratch, rel)
                if src and dst and src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

        for entry, hits in matched_entries:
            cmd: list[str] = []
            had_files_tok = False
            expanded_files = 0
            for tok in entry["cmd"]:
                if tok == "{files}":
                    had_files_tok = True
                    existing_hits = [h for h in hits if (scratch / h).exists()]
                    expanded_files += len(existing_hits)
                    cmd.extend(existing_hits)
                else:
                    cmd.append(tok)
            if not cmd or (had_files_tok and expanded_files == 0):
                continue
            proc = subprocess.run(
                cmd, cwd=str(scratch), capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=int(entry.get("timeoutSec") or 60),
                stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
            )
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-800:]
            logs.append(f"[rc={proc.returncode}] {' '.join(cmd[:4])}\n{tail}".strip())
            if proc.returncode != 0:
                return {"ok": False, "log": "\n".join(logs)}
        return {"ok": True, "log": "\n".join(logs)}
    except Exception as exc:
        return {"ok": False, "log": f"验证执行异常: {exc}"}
    finally:
        worktree_mgr.remove_worktree(root, scratch, force=True, delete_branch=False, snapshot=False)


def maintenance_tick(
    repo_root: str | Path,
    state_dir: str | Path | None,
    tasks: list[dict[str, Any]] | None,
    *,
    board: Any = None,
    dry_run: bool = False,
    path_lock_fn: Any = None,
    is_active_path_fn: Any = None,
) -> dict[str, Any]:
    """统一执行保留上限裁剪、受管分支 GC、快照裁剪与预热池补货。"""
    del board
    root = Path(repo_root).resolve()
    policy = worktree_policy.load_worktree_policy(root)
    ret = enforce_retention(
        root, state_dir, tasks, int(policy["maxKeep"]),
        dry_run=dry_run, path_lock_fn=path_lock_fn, is_active_path_fn=is_active_path_fn,
    )
    br = gc_managed_branches(
        root,
        prefixes=list(policy["managedBranchPrefixes"]),
        min_age_sec=float(policy["branchGcMinAgeSec"]),
        active_tasks=list(tasks or ()),
        dry_run=dry_run,
    )
    snaps = (
        {"ok": True, "removed": [], "kept": len(list_snapshots(root))}
        if dry_run
        else prune_snapshots(root, int(policy["snapshotKeep"]))
    )
    archives = (
        {"ok": True, "removed": [], "kept": 0}
        if dry_run
        else prune_archives(root, int(policy.get("archiveKeep") or 60))
    )
    pool_size = int(policy["poolSize"])
    pool_res: dict[str, Any] = {"ok": True, "skipped": True}
    if pool_size > 0 and not dry_run:
        pool_res = worktree_mgr.warm_worktree_pool(root, pool_size=pool_size)
    summary = {
        "ts": time.time(),
        "dryRun": bool(dry_run),
        "retention": ret,
        "branches": br,
        "snapshots": snaps,
        "archives": archives,
        "pool": pool_res,
    }
    if not dry_run:
        _MAINT_LAST.clear()
        _MAINT_LAST.update(summary)
    return summary
