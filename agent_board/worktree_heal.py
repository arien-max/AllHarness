"""Worktree 统一诊断、自愈与智能清理引擎（AllHarness Single Source of Truth）。

收敛 UI 展示、/worktrees/health 诊断、/worktrees/gc 智能清理、以及 auto_heal 后台自愈为同一引擎，
消除缓存冻结、locked initializing 死锁、未注册僵尸目录与前后端口径不一致问题。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable

from . import worktree_lifecycle, worktree_mgr, worktree_policy, worktree_ports
from .session_discovery import _redact_secrets

CLOSED_TASK_STATUSES = frozenset({"done", "closed", "expired", "cancelled", "abandoned", "failed"})
ACTIVE_TASK_STATUSES = frozenset({"active", "waiting", "queued", "running"})
DEFAULT_LOCK_INIT_STALE_SEC = 600.0
DEFAULT_MANAGED_CLEAN_GRACE_SEC = 300.0
_PRUNE_STATS_LOCK = threading.Lock()
_PORT_CONF_TRUSTED = frozenset({"cwd", "command", "high", "exact", "medium"})


def _norm(p: str | Path) -> str:
    return worktree_mgr._norm_path(p)


def _extract_task_id(row: dict[str, Any]) -> int | None:
    for text in (str(row.get("name") or ""), str(row.get("branch") or ""), Path(str(row.get("path") or "")).name):
        m = re.search(r"task-(\d+)", text)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


def _active_port_path_set(
    rows: list[dict[str, Any]] | None = None,
    active_ports: list[dict[str, Any]] | None = None,
) -> set[str] | None:
    ports = active_ports
    if ports is None:
        try:
            ports = worktree_ports.attribute_ports_to_worktrees(rows or (), strict=True)
        except Exception as exc:
            logging.warning("worktree_ports.attribute_ports_to_worktrees failed (fail-safe port guard): %s", exc)
            return None
    out: set[str] = set()
    for pt in ports or ():
        conf = str(pt.get("confidence") or "").lower()
        wp = str(pt.get("worktreePath") or "").strip()
        if wp and conf in _PORT_CONF_TRUSTED:
            out.add(_norm(wp))
    return out


def heal_stale_locked_ghosts(
    repo_root: str | Path,
    *,
    dry_run: bool = False,
    pending_paths: set[str] | None = None,
) -> dict[str, Any]:
    """解锁并清理磁盘目录已不存在但带 locked 标记的幽灵 worktree 元数据。"""
    root = Path(repo_root).resolve()
    pend_norms = {_norm(p) for p in (pending_paths or ()) if p}
    unlocked: list[str] = []
    pruned: list[str] = []
    with worktree_mgr.git_repo_lock(root):
        admin_map = worktree_mgr._admin_worktree_map(root)
        for _norm_wt, meta in admin_map.items():
            admin_dir = Path(meta["adminDir"])
            gitdir_file = admin_dir / "gitdir"
            try:
                raw_gd = gitdir_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            gd_path = Path(raw_gd)
            if not gd_path.is_absolute():
                gd_path = (admin_dir / gd_path).resolve()
            wt_dir = gd_path.parent if gd_path.name == ".git" else gd_path
            if wt_dir.exists() or _norm(wt_dir) in pend_norms:
                continue
            if meta.get("locked"):
                unlocked.append(str(wt_dir))
                if not dry_run:
                    worktree_mgr._unlock_worktree_if_needed(root, wt_dir, meta)
            pruned.append(str(wt_dir))
            if not dry_run:
                worktree_mgr._cleanup_admin_dir(root, wt_dir, meta)
        if not dry_run and (unlocked or pruned):
            worktree_mgr._git_text(root, ["worktree", "prune", "--expire", "now"], timeout=10, read_only=False)
            worktree_mgr.invalidate_list_cache(root)
    return {"ok": True, "unlocked": unlocked, "pruned": pruned, "count": len(pruned)}


def classify_row(
    row: dict[str, Any],
    *,
    active_port_paths: set[str] | None = None,
    pending_norms: set[str] | None = None,
    closed_ids: set[int] | None = None,
    policy: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """为单条 worktree 记录生成统一的分类、风险、自动策略与中英文原因。"""
    now_ts = time.time() if now is None else float(now)
    pol = policy or {}
    stale_dirty_sec = float(pol.get("staleDirtyGcSec") or 21600.0)
    clean_grace_sec = float(pol.get("cleanOrphanGraceSec") or DEFAULT_MANAGED_CLEAN_GRACE_SEC)
    p_norm = _norm(row.get("path") or "")
    wt_name = Path(str(row.get("path") or "")).name
    port_set = active_port_paths
    pend_set = pending_norms or set()
    c_ids = closed_ids or set()

    if row.get("isMain"):
        return {
            "category": "main",
            "autoAction": "main",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": "主工作区（受保护）",
            "healReasonEn": "Main repository workspace (protected)",
        }

    is_pool = bool(row.get("pooled")) or wt_name.startswith((worktree_mgr._POOL_WARM_PREFIX, "_verify-"))
    if is_pool:
        return {
            "category": "warm_pool",
            "autoAction": "warm_pool",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": "预热池/验证沙箱目录",
            "healReasonEn": "Warm pool or verification scratch worktree",
        }

    if p_norm in pend_set:
        return {
            "category": "active_linked",
            "autoAction": "active_linked",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": "正在创建或恢复中（并发保护）",
            "healReasonEn": "Creation or restoration in progress",
        }

    linked_ids = [int(x) for x in (row.get("linkedTaskIds") or ()) if x is not None]
    if linked_ids:
        return {
            "category": "active_linked",
            "autoAction": "active_linked",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": f"活跃任务 #{', #'.join(str(x) for x in linked_ids[:3])} 绑定中",
            "healReasonEn": f"Bound to active task(s) #{', #'.join(str(x) for x in linked_ids[:3])}",
        }

    if port_set is None and not row.get("isMain"):
        exists_chk = bool(row.get("exists", True))
        if exists_chk and not row.get("prunable") and not row.get("unregistered") and row.get("source") != "temp":
            return {
                "category": "port_probe_unknown",
                "autoAction": "manual_review",
                "healableInSafe": False,
                "healableInDeep": False,
                "risk": "protected",
                "closedTask": False,
                "healReason": "监听端口探测异常，按 fail-safe 保护暂不自动清理",
                "healReasonEn": "Port probe failed; protected fail-safe",
            }
    if port_set is not None and p_norm in port_set:
        return {
            "category": "active_port_busy",
            "autoAction": "active_port_busy",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": "检测到活跃监听端口，禁止自动清理",
            "healReasonEn": "Active listening port detected; protected",
        }

    exists = bool(row.get("exists", True))
    prunable = bool(row.get("prunable"))
    is_locked = bool(row.get("locked"))
    lock_reason = str(row.get("lockReason") or "")
    lock_mtime = float(row.get("lockMtime") or 0.0)
    idle_sec = float(row.get("idleSec") or 0.0)
    lock_age = (now_ts - lock_mtime) if lock_mtime > 0 else idle_sec
    dirty_cnt = int(row.get("dirtyCount") or 0)
    ahead_cnt = int(row.get("aheadCount") or 0)
    is_client_hist = bool(row.get("clientHistory") or row.get("source") == "codex")
    is_managed = bool(row.get("managed"))
    is_unregistered = bool(row.get("unregistered"))
    is_temp = bool(row.get("ephemeral") or row.get("source") == "temp")

    tid = _extract_task_id(row)
    is_closed_task = bool(tid is not None and tid in c_ids)

    if is_client_hist:
        if not exists or prunable:
            return {
                "category": "codex_ghost",
                "autoAction": "auto_prune_missing",
                "healableInSafe": True,
                "healableInDeep": True,
                "risk": "low",
                "closedTask": is_closed_task,
                "healReason": "Codex 历史目录已消失，仅清理失联 Git 元数据",
                "healReasonEn": "Codex directory missing; safe to prune stale Git metadata",
            }
        return {
            "category": "client_history",
            "autoAction": "ignore_client_history",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": False,
            "healReason": "Codex 客户端历史工作区（默认保留，不自动删目录）",
            "healReasonEn": "Codex client history worktree (preserved)",
        }

    if not exists:
        if is_locked:
            return {
                "category": "stale_locked_ghost",
                "autoAction": "auto_unlock_prune",
                "healableInSafe": True,
                "healableInDeep": True,
                "risk": "low",
                "closedTask": is_closed_task,
                "healReason": f"目录已丢失但被 locked({lock_reason or 'locked'}) 阻塞 prune，可自动解锁修剪",
                "healReasonEn": "Missing directory blocked by lock; safe to unlock & prune",
            }
        return {
            "category": "ghost_prunable",
            "autoAction": "auto_prune_missing",
            "healableInSafe": True,
            "healableInDeep": True,
            "risk": "low",
            "closedTask": is_closed_task,
            "healReason": "目录已丢失的幽灵注册记录，可安全修剪",
            "healReasonEn": "Missing directory ghost record; safe to prune",
        }

    if is_locked and lock_reason != "initializing":
        return {
            "category": "locked_protected",
            "autoAction": "manual_review",
            "healableInSafe": False,
            "healableInDeep": False,
            "risk": "protected",
            "closedTask": is_closed_task,
            "healReason": f"已被外部锁定（原因: {lock_reason or 'locked'}），受保护不自动删除",
            "healReasonEn": f"Locked with reason '{lock_reason or 'locked'}'; protected",
        }

    if prunable and exists:
        return {
            "category": "corrupt_worktree",
            "autoAction": "archive_and_reclaim",
            "healableInSafe": bool(is_managed or is_temp),
            "healableInDeep": True,
            "risk": "medium",
            "closedTask": is_closed_task,
            "healReason": "Git 指针损坏或缺失但目录仍存在，归档全量文件后可安全回收",
            "healReasonEn": "Corrupt/missing .git pointer with existing dir; archive & reclaim",
        }

    if is_unregistered and is_managed:
        return {
            "category": "zombie_dir",
            "autoAction": "auto_reclaim_zombie",
            "healableInSafe": True,
            "healableInDeep": True,
            "risk": "low",
            "closedTask": is_closed_task,
            "healReason": "未注册到 Git 的残留受管目录，归档后可安全清理",
            "healReasonEn": "Unregistered managed directory; archive & reclaim",
        }

    if is_locked and lock_reason == "initializing" and lock_age >= DEFAULT_LOCK_INIT_STALE_SEC and (is_managed or is_temp):
        return {
            "category": "stale_locked_init",
            "autoAction": "auto_unlock_reclaim",
            "healableInSafe": True,
            "healableInDeep": True,
            "risk": "medium" if dirty_cnt > 0 else "low",
            "closedTask": is_closed_task,
            "healReason": f"初始化锁超时残留（locked initializing {int(lock_age // 60)}m），可自动解锁清理",
            "healReasonEn": "Stale initializing lock; safe to unlock and reclaim",
        }

    if is_temp:
        if dirty_cnt == 0 and ahead_cnt == 0:
            return {
                "category": "ephemeral_temp_orphan",
                "autoAction": "auto_reclaim_temp",
                "healableInSafe": True,
                "healableInDeep": True,
                "risk": "low",
                "closedTask": is_closed_task,
                "healReason": "OS 临时目录干净游离 Worktree，可安全回收",
                "healReasonEn": "Clean ephemeral temp worktree; safe to reclaim",
            }
        return {
            "category": "ephemeral_temp_orphan",
            "autoAction": "manual_review",
            "healableInSafe": False,
            "healableInDeep": True,
            "risk": "medium",
            "closedTask": is_closed_task,
            "healReason": f"OS 临时目录游离 Worktree（含 {dirty_cnt} 项未提交改动，深度清理可回收）",
            "healReasonEn": f"Dirty ephemeral temp worktree ({dirty_cnt} changes; deep cleanable)",
        }

    if is_managed:
        if dirty_cnt == 0 and ahead_cnt == 0:
            if is_closed_task or idle_sec >= clean_grace_sec:
                return {
                    "category": "managed_orphan_clean",
                    "autoAction": "auto_reclaim_clean",
                    "healableInSafe": True,
                    "healableInDeep": True,
                    "risk": "low",
                    "closedTask": is_closed_task,
                    "healReason": "受管干净孤儿 Worktree（无未提交改动），可安全回收",
                    "healReasonEn": "Clean managed orphan worktree; safe to reclaim",
                }
            wait_min = max(1, int((clean_grace_sec - idle_sec + 59) // 60))
            return {
                "category": "managed_orphan_clean",
                "autoAction": "wait_grace",
                "healableInSafe": False,
                "healableInDeep": True,
                "risk": "low",
                "closedTask": False,
                "healReason": f"受管干净孤儿处于观察期（约 {wait_min}m 后自动回收，深度模式可立即清理）",
                "healReasonEn": f"In grace period ({wait_min}m left; deep cleanable)",
            }

        if is_closed_task or idle_sec >= stale_dirty_sec:
            why = f"关联任务 #{tid} 已结束" if is_closed_task else f"空闲超 {int(idle_sec // 3600)}h"
            return {
                "category": "managed_orphan_dirty",
                "autoAction": "archive_and_reclaim",
                "healableInSafe": True,
                "healableInDeep": True,
                "risk": "medium",
                "closedTask": is_closed_task,
                "healReason": f"受管脏孤儿（{why}），清理前自动生成 Git 快照与脱敏补丁",
                "healReasonEn": "Dirty managed orphan; snapshot & archive before reclaim",
            }
        return {
            "category": "managed_orphan_dirty",
            "autoAction": "wait_grace",
            "healableInSafe": False,
            "healableInDeep": True,
            "risk": "medium",
            "closedTask": False,
            "healReason": f"受管孤儿含未提交改动且在观察期内（深度清理可先快照后回收）",
            "healReasonEn": "Dirty managed orphan in grace period (snapshot + deep cleanable)",
        }

    return {
        "category": "external_active",
        "autoAction": "manual_review",
        "healableInSafe": False,
        "healableInDeep": False,
        "risk": "manual",
        "closedTask": is_closed_task,
        "healReason": "外部手动 Worktree，需人工审阅或手动删除",
        "healReasonEn": "External worktree; manual review required",
    }


def enrich_worktree_rows(
    repo_root: str | Path,
    rows: list[dict[str, Any]],
    *,
    tasks: list[dict[str, Any]] | None = None,
    closed_task_ids: set[int] | None = None,
    policy: dict[str, Any] | None = None,
    active_ports: list[dict[str, Any]] | None = None,
    pending_paths: set[str] | None = None,
) -> list[dict[str, Any]]:
    del tasks
    root = Path(repo_root).resolve()
    pol = policy or worktree_policy.load_worktree_policy(root)
    port_set = _active_port_path_set(rows, active_ports)
    pend_set = {_norm(p) for p in (pending_paths or ())}
    c_ids = {int(x) for x in (closed_task_ids or ())}
    now_ts = time.time()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        diag = classify_row(
            item,
            active_port_paths=port_set,
            pending_norms=pend_set,
            closed_ids=c_ids,
            policy=pol,
            now=now_ts,
        )
        item.update(diag)
        out.append(item)
    return out


def diagnose_worktrees(
    repo_root: str | Path,
    *,
    tasks: list[dict[str, Any]] | None = None,
    closed_task_ids: set[int] | None = None,
    policy: dict[str, Any] | None = None,
    active_ports: list[dict[str, Any]] | None = None,
    pending_paths: set[str] | None = None,
    include_stats: bool = True,
    fresh: bool = False,
) -> dict[str, Any]:
    """对仓库 Worktree 做全量健康诊断，输出健康度评分、可安全自愈/深度清理计划与跳过原因。"""
    root = Path(repo_root).resolve()
    pol = policy or worktree_policy.load_worktree_policy(root)
    active_tasks = [
        t for t in (tasks or ())
        if isinstance(t, dict) and str(t.get("status") or "active").strip().lower() in ACTIVE_TASK_STATUSES
    ]
    c_ids = {int(x) for x in (closed_task_ids or ())}
    if fresh:
        worktree_mgr.invalidate_list_cache(root)
    raw_rows = worktree_mgr.list_worktrees(root, tasks=active_tasks, include_stats=include_stats)
    rows = enrich_worktree_rows(
        root,
        raw_rows,
        tasks=active_tasks,
        closed_task_ids=c_ids,
        policy=pol,
        active_ports=active_ports,
        pending_paths=pending_paths,
    )

    counts: dict[str, int] = {
        "total": 0,
        "active": 0,
        "ghosts": 0,
        "lockedGhosts": 0,
        "corrupt": 0,
        "staleLockedInit": 0,
        "zombies": 0,
        "tempOrphans": 0,
        "managedOrphans": 0,
        "clientHistory": 0,
        "external": 0,
        "safeHealable": 0,
        "deepHealable": 0,
    }
    safe_plan: list[dict[str, Any]] = []
    deep_plan: list[dict[str, Any]] = []
    protected: list[dict[str, Any]] = []

    for r in rows:
        if r.get("isMain"):
            continue
        counts["total"] += 1
        cat = str(r.get("category") or "")
        if cat in ("active_linked", "active_port_busy", "warm_pool"):
            counts["active"] += 1
        elif cat == "stale_locked_ghost":
            counts["ghosts"] += 1
            counts["lockedGhosts"] += 1
        elif cat in ("ghost_prunable", "codex_ghost"):
            counts["ghosts"] += 1
        elif cat == "corrupt_worktree":
            counts["corrupt"] += 1
        elif cat == "stale_locked_init":
            counts["staleLockedInit"] += 1
        elif cat == "zombie_dir":
            counts["zombies"] += 1
        elif cat == "ephemeral_temp_orphan":
            counts["tempOrphans"] += 1
        elif cat in ("managed_orphan_clean", "managed_orphan_dirty"):
            counts["managedOrphans"] += 1
        elif cat == "client_history":
            counts["clientHistory"] += 1
        elif cat == "external_active":
            counts["external"] += 1

        plan_entry = {
            "path": r["path"],
            "name": r["name"],
            "branch": r.get("branch") or "",
            "source": r.get("source") or "",
            "category": cat,
            "autoAction": r.get("autoAction") or "",
            "risk": r.get("risk") or "low",
            "dirtyCount": int(r.get("dirtyCount") or 0),
            "aheadCount": int(r.get("aheadCount") or 0),
            "idleSec": float(r.get("idleSec") or 0.0),
            "locked": bool(r.get("locked")),
            "lockReason": str(r.get("lockReason") or ""),
            "exists": bool(r.get("exists", True)),
            "unregistered": bool(r.get("unregistered")),
            "willSnapshot": bool(r.get("exists", True) and (int(r.get("dirtyCount") or 0) > 0 or int(r.get("aheadCount") or 0) > 0) and not r.get("unregistered") and not r.get("prunable")),
            "willArchive": bool(r.get("exists", True) and (int(r.get("dirtyCount") or 0) > 0 or int(r.get("aheadCount") or 0) > 0 or r.get("unregistered") or r.get("prunable"))),
            "reason": r.get("healReason") or "",
            "reasonEn": r.get("healReasonEn") or "",
            "tier": "safe" if r.get("healableInSafe") else ("deep" if r.get("healableInDeep") else "protected"),
        }
        if r.get("healableInSafe"):
            counts["safeHealable"] += 1
            safe_plan.append(plan_entry)
            deep_plan.append(plan_entry)
        elif r.get("healableInDeep"):
            counts["deepHealable"] += 1
            deep_plan.append(plan_entry)
        else:
            protected.append(plan_entry)

    # Active tasks pointing to missing directories (scoped to this repo root)
    known_existing = {_norm(r["path"]) for r in rows if r.get("exists", True)}
    root_norm_prefix = _norm(root) + "/"
    stale_task_links: list[dict[str, Any]] = []
    for t in active_tasks:
        wt_val = str(t.get("worktree") or "").strip()
        if not wt_val:
            continue
        wt_p = Path(wt_val)
        if not wt_p.is_absolute():
            wt_p = root / wt_p
        wt_norm = _norm(wt_p)
        if not wt_norm.startswith(root_norm_prefix) and not wt_norm.startswith(_norm(root / ".agents") + "/"):
            continue
        if wt_norm not in known_existing and not wt_p.is_dir():
            stale_task_links.append({
                "taskId": t.get("id"),
                "agent": str(t.get("agent") or ""),
                "worktree": str(wt_p),
            })

    penalty = (
        counts["lockedGhosts"] * 12
        + max(0, counts["ghosts"] - counts["lockedGhosts"]) * 8
        + counts["corrupt"] * 10
        + counts["staleLockedInit"] * 10
        + counts["zombies"] * 8
        + counts["tempOrphans"] * 5
        + counts["managedOrphans"] * 4
        + len(stale_task_links) * 10
    )
    health_score = max(0, min(100, 100 - penalty))

    return {
        "ok": True,
        "repoRoot": str(root),
        "healthScore": health_score,
        "counts": counts,
        "safePlan": safe_plan,
        "deepPlan": deep_plan,
        "protected": protected,
        "staleTaskLinks": stale_task_links,
        "worktrees": rows,
        "snapshotsCount": len(worktree_lifecycle.list_snapshots(root)),
    }


def _copy_redacted_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    raw = src.read_bytes()
    if b"\x00" in raw[:4096]:
        dst.write_bytes(raw)
        return
    try:
        text = raw.decode("utf-8")
        dst.write_text(_redact_secrets(text), encoding="utf-8")
    except UnicodeDecodeError:
        dst.write_bytes(raw)


def _archive_orphan_payload(
    root: Path,
    sdir: Path,
    row: dict[str, Any],
    *,
    dry_run: bool,
) -> tuple[str | None, str | None]:
    """在删除前把未提交改动、领先提交与未跟踪文件脱敏归档到 orphan-patches。"""
    wt_path = Path(row["path"])
    wt_name = wt_path.name
    if not wt_path.is_dir():
        return None, None
    dirty_cnt = int(row.get("dirtyCount") or 0)
    ahead_cnt = int(row.get("aheadCount") or 0)
    is_unreg = bool(row.get("unregistered"))
    is_corrupt = bool(row.get("prunable")) or not (wt_path / ".git").exists()
    if dirty_cnt <= 0 and ahead_cnt <= 0 and not is_unreg and not is_corrupt:
        return None, None

    ts_now = int(time.time())
    patch_dir = sdir / "orphan-patches"
    patch_file = patch_dir / f"{wt_name}-{ts_now}.patch"
    if dry_run:
        return str(patch_file), None

    try:
        patch_dir.mkdir(parents=True, exist_ok=True)
        if is_unreg or is_corrupt:
            copied = 0
            ut_dir = patch_dir / f"{wt_name}-{ts_now}-untracked"
            files_list: list[str] = []
            skipped_oversize: list[str] = []
            for dp, _dn, fns in os.walk(wt_path, followlinks=False):
                dp_p = Path(dp)
                if ".git" in dp_p.parts or worktree_mgr._is_reparse_or_symlink(dp_p)[0]:
                    continue
                for fn in fns:
                    fp = dp_p / fn
                    if fp.is_symlink() or worktree_mgr._is_reparse_or_symlink(fp)[0]:
                        continue
                    try:
                        rel = fp.relative_to(wt_path).as_posix()
                    except ValueError:
                        continue
                    files_list.append(rel)
                    if copied < 200 and fp.is_file() and fp.stat().st_size <= 1_048_576:
                        _copy_redacted_file(fp, ut_dir / rel)
                        copied += 1
                    elif fp.is_file():
                        skipped_oversize.append(rel)
            if not files_list:
                return None, None
            summary = "\n".join([
                f"# {'Corrupt' if is_corrupt else 'Unregistered'} Worktree Archive: {wt_name}",
                f"# ArchivedAt: {ts_now}  Files: {len(files_list)}  Copied: {copied}",
                *(f"#   {f}" for f in files_list[:500]),
                *(f"#   [NOT ARCHIVED - size/limit] {f}" for f in skipped_oversize[:200]),
            ]) + "\n"
            patch_file.write_text(_redact_secrets(summary), encoding="utf-8")
            return str(patch_file), None

        _, diff_head, _ = worktree_mgr._git_text(root, ["diff", "HEAD"], cwd=wt_path, timeout=15)
        ahead_diff = ""
        if ahead_cnt > 0:
            base_sha = worktree_mgr._resolve_base_ref(root, wt_path)
            _, ahead_diff, _ = worktree_mgr._git_text(root, ["log", "--stat", "-p", f"{base_sha}..HEAD"], cwd=wt_path, timeout=15)
        untracked = worktree_mgr._untracked_files(root, wt_path)
        skipped_ut: list[str] = []
        ut_dir = patch_dir / f"{wt_name}-{ts_now}-untracked"
        copied_ut = 0
        if untracked:
            ut_dir.mkdir(parents=True, exist_ok=True)
            for rel_u in untracked:
                src_u = worktree_mgr._safe_rel(wt_path, rel_u)
                dst_u = worktree_mgr._safe_rel(ut_dir, rel_u)
                if not src_u or not dst_u or src_u.is_symlink() or worktree_mgr._is_reparse_or_symlink(src_u)[0]:
                    continue
                if copied_ut < 200 and src_u.is_file() and src_u.stat().st_size <= 1_048_576:
                    _copy_redacted_file(src_u, dst_u)
                    copied_ut += 1
                elif src_u.is_file():
                    skipped_ut.append(rel_u)
        sections = [
            f"# Orphan Worktree Patch Archive: {wt_name}",
            f"# Branch: {row.get('branch') or '(detached)'}  HEAD: {row.get('head') or ''}",
            f"# ArchivedAt: {ts_now}  DirtyCount: {dirty_cnt}  AheadCount: {ahead_cnt}",
        ]
        if untracked:
            sections.append("# Untracked files:")
            sections.extend(f"#   {u}" for u in untracked[:500])
        if skipped_ut:
            sections.extend(f"#   [NOT ARCHIVED - size/limit] {u}" for u in skipped_ut[:200])
        if diff_head.strip():
            sections.append("\n# --- git diff HEAD ---\n" + diff_head)
        if ahead_diff.strip():
            sections.append("\n# --- ahead commits ---\n" + ahead_diff)
        patch_file.write_text(_redact_secrets("\n".join(sections) + "\n"), encoding="utf-8")
        return str(patch_file), None
    except Exception as exc:
        return None, str(exc)


def execute_smart_heal(
    repo_root: str | Path,
    state_dir: str | Path,
    *,
    tasks: list[dict[str, Any]] | None = None,
    closed_task_ids: set[int] | None = None,
    mode: str = "safe",
    selected_paths: list[str] | set[str] | None = None,
    dry_run: bool = False,
    pending_paths: set[str] | None = None,
    include_maintenance: bool | None = None,
    path_lock_fn: Callable[[str], Any] | None = None,
    is_active_path_fn: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """执行统一 Worktree 自愈与智能清理（支持 safe/deep、dryRun 预检与精确路径勾选）。"""
    root = Path(repo_root).resolve()
    sdir = Path(state_dir).resolve()
    heal_mode = "deep" if str(mode or "safe").strip().lower() == "deep" else "safe"
    pol = worktree_policy.load_worktree_policy(root)
    sel_norms = {_norm(p) for p in (selected_paths or ())} if selected_paths is not None else None
    run_maint = (sel_norms is None) if include_maintenance is None else bool(include_maintenance)

    diag = diagnose_worktrees(
        root,
        tasks=tasks,
        closed_task_ids=closed_task_ids,
        policy=pol,
        pending_paths=pending_paths,
        include_stats=True,
        fresh=True,
    )
    before_counts = dict(diag["counts"])
    candidates = diag["deepPlan"] if heal_mode == "deep" else diag["safePlan"]

    planned: list[dict[str, Any]] = []
    removed: list[str] = []
    unlocked: list[str] = []
    pruned_ghosts: list[str] = []
    removed_zombies: list[str] = []
    archived_patches: list[str] = []
    snapshots: list[str] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    row_by_norm = {_norm(r["path"]): r for r in diag["worktrees"] if not r.get("isMain")}

    for item in candidates:
        p = str(item["path"])
        p_norm = _norm(p)
        if sel_norms is not None and p_norm not in sel_norms:
            continue
        planned.append(item)
        row = row_by_norm.get(p_norm) or {}
        cat = str(item.get("category") or "")

        if dry_run:
            removed.append(p)
            if item.get("willArchive"):
                arch_p, _ = _archive_orphan_payload(root, sdir, row, dry_run=True)
                if arch_p:
                    archived_patches.append(arch_p)
            continue

        def _run_one() -> None:
            try:
                if callable(is_active_path_fn) and is_active_path_fn(p):
                    skipped.append({"path": p, "name": item["name"], "reason": "linked_task_race", "reasonLabel": "并发绑定活跃任务"})
                    return
                arch_p, arch_err = _archive_orphan_payload(root, sdir, row, dry_run=False)
                if arch_err:
                    skipped.append({"path": p, "name": item["name"], "reason": "archive_failed", "reasonLabel": f"归档失败: {arch_err}"})
                    return
                if arch_p:
                    archived_patches.append(arch_p)

                allow_fallback = cat in ("stale_locked_init", "ephemeral_temp_orphan", "zombie_dir", "stale_locked_ghost", "ghost_prunable", "codex_ghost", "corrupt_worktree")
                rm_res = worktree_mgr.remove_worktree(
                    root,
                    p,
                    force=True,
                    delete_branch=(cat not in ("codex_ghost", "client_history")),
                    snapshot=True,
                    unlock=True,
                    force_unlock=False,
                    allow_snapshot_fallback=allow_fallback,
                    cleanup_unregistered=True,
                )
                if rm_res.get("ok"):
                    removed.append(p)
                    if rm_res.get("unlocked"):
                        unlocked.append(p)
                    if rm_res.get("pruned"):
                        pruned_ghosts.append(p)
                    if rm_res.get("unregistered"):
                        removed_zombies.append(p)
                    if rm_res.get("snapshotRef"):
                        snapshots.append(str(rm_res["snapshotRef"]))
                else:
                    err_msg = str(rm_res.get("error") or "remove_failed")
                    skipped.append({"path": p, "name": item["name"], "reason": "remove_failed", "reasonLabel": err_msg, "error": err_msg})
                    errors.append({"path": p, "name": item["name"], "error": err_msg})
            except Exception as exc:
                err_msg = str(exc)
                skipped.append({"path": p, "name": item["name"], "reason": "heal_exception", "reasonLabel": err_msg, "error": err_msg})
                errors.append({"path": p, "name": item["name"], "error": err_msg})

        if callable(path_lock_fn):
            with path_lock_fn(p):
                _run_one()
        else:
            _run_one()

    for prot in diag["protected"]:
        skipped.append({
            "path": prot["path"],
            "name": prot["name"],
            "reason": prot["category"],
            "reasonLabel": prot["reason"],
        })
    if heal_mode == "safe":
        for d_item in diag["deepPlan"]:
            if d_item["tier"] == "deep":
                skipped.append({
                    "path": d_item["path"],
                    "name": d_item["name"],
                    "reason": "deep_only",
                    "reasonLabel": d_item["reason"],
                })

    # Deduplicated retention + branch GC + snapshot prune (skipped when user selected explicit paths)
    planned_norms = {_norm(x["path"]) for x in planned} | {_norm(p) for p in (pending_paths or ())}
    if run_maint:
        ret_res = worktree_lifecycle.enforce_retention(
            root,
            sdir,
            tasks,
            int(pol["maxKeep"]),
            dry_run=dry_run,
            path_lock_fn=path_lock_fn,
            is_active_path_fn=is_active_path_fn,
            exclude_paths=planned_norms,
        )
        br_res = worktree_lifecycle.gc_managed_branches(
            root,
            prefixes=list(pol["managedBranchPrefixes"]),
            min_age_sec=float(pol["branchGcMinAgeSec"]),
            active_tasks=list(tasks or ()),
            dry_run=dry_run,
        )
        snaps_res = (
            {"ok": True, "removed": [], "kept": diag["snapshotsCount"]}
            if dry_run
            else worktree_lifecycle.prune_snapshots(root, int(pol["snapshotKeep"]))
        )
        arch_res = (
            {"ok": True, "removed": [], "kept": 0}
            if dry_run
            else worktree_lifecycle.prune_archives(root, int(pol.get("archiveKeep") or 60))
        )
    else:
        ret_res = {"ok": True, "removed": [], "kept": 0, "skippedBySelection": True}
        br_res = {"ok": True, "deleted": [], "archived": [], "keptUnmerged": [], "external": [], "skippedBySelection": True}
        snaps_res = {"ok": True, "removed": [], "kept": diag["snapshotsCount"], "skippedBySelection": True}
        arch_res = {"ok": True, "removed": [], "kept": 0, "skippedBySelection": True}

    if not dry_run:
        worktree_mgr.invalidate_list_cache(root)
        after_diag = diagnose_worktrees(
            root, tasks=tasks, closed_task_ids=closed_task_ids, policy=pol, pending_paths=pending_paths, include_stats=False,
        )
        after_counts = after_diag["counts"]
        after_score = after_diag["healthScore"]
    else:
        after_counts = before_counts
        after_score = diag["healthScore"]

    return {
        "ok": True,
        "dryRun": bool(dry_run),
        "mode": heal_mode,
        "healthScore": after_score,
        "beforeCounts": before_counts,
        "afterCounts": after_counts,
        "planned": planned,
        "safePlanCount": len(diag["safePlan"]),
        "deepPlanCount": len(diag["deepPlan"]),
        "deepCandidates": [x for x in diag["deepPlan"] if x["tier"] == "deep"],
        "removed": removed,
        "unlocked": unlocked,
        "prunedGhosts": pruned_ghosts,
        "removedZombies": removed_zombies,
        "archivedPatches": archived_patches,
        "snapshots": snapshots,
        "branchesDeleted": list(br_res.get("deleted") or ()),
        "skipped": skipped,
        "errors": errors,
        # Backward-compatible payloads for existing callers/UI
        "orphanGc": {
            "ok": True,
            "dryRun": bool(dry_run),
            "removed": removed,
            "archivedPatches": archived_patches,
            "skipped": skipped,
        },
        "maintenance": {
            "ts": time.time(),
            "dryRun": bool(dry_run),
            "retention": ret_res,
            "branches": br_res,
            "snapshots": snaps_res,
            "archives": arch_res,
        },
    }


def _collect_board_tasks_and_roots(board) -> tuple[list[dict[str, Any]], set[int], list[Path]]:
    with board.lock:
        all_tasks = list(board.state.get("tasks", ()))
    active_tasks = [
        {
            "id": t.get("id"),
            "title": t.get("title"),
            "status": t.get("status"),
            "agent": t.get("agent"),
            "project": t.get("project"),
            "worktree": t.get("worktree"),
            "scope": t.get("fullScope") or t.get("scope"),
        }
        for t in all_tasks
        if str(t.get("status") or "").strip().lower() in ACTIVE_TASK_STATUSES
    ]
    closed_ids = {
        int(t["id"])
        for t in all_tasks
        if t.get("id") is not None and str(t.get("status") or "").strip().lower() in CLOSED_TASK_STATUSES
    }
    roots: list[Path] = []
    seen: set[str] = set()

    def _add_root(cand: Any) -> None:
        if not cand:
            return
        try:
            rp = Path(cand).resolve()
        except OSError:
            return
        if not rp.is_dir():
            return
        k = _norm(rp)
        if k not in seen:
            seen.add(k)
            roots.append(rp)

    _add_root(getattr(board, "repo_root", None))
    hub = getattr(board, "hub", None)
    if hub is not None and hasattr(hub, "list_projects"):
        try:
            for item in (hub.list_projects().get("items") or ()):
                _add_root(item.get("rootPath"))
        except Exception:
            pass
    return active_tasks, closed_ids, roots


def auto_heal_board_worktrees(
    board,
    *,
    dry_run: bool = False,
    mode: str = "safe",
    pending_paths: set[str] | None = None,
    path_lock_fn: Callable[[str], Any] | None = None,
    is_active_path_fn: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """跨所有已接入项目执行统一 Worktree 自愈，并刷新 board._worktree_heal_summary（节流由上层 auto_heal 控制）。"""
    active_tasks, closed_ids, roots = _collect_board_tasks_and_roots(board)
    sdir = Path(getattr(board, "dir", None) or (Path(getattr(board, "repo_root", ".")) / ".agents")).resolve()
    from . import worktree_auto
    pend_set = set(pending_paths or ()) | set(worktree_auto.collect_active_worktree_paths(board).keys())

    total_removed: list[str] = []
    total_unlocked: list[str] = []
    total_pruned: list[str] = []
    total_zombies: list[str] = []
    total_archived: list[str] = []
    per_root: list[dict[str, Any]] = []
    orphan_items: list[dict[str, Any]] = []
    total_orphans = 0
    managed_orphans = 0
    external_orphans = 0

    for root in roots:
        if not (root / ".git").exists():
            continue
        res = execute_smart_heal(
            root,
            sdir,
            tasks=active_tasks,
            closed_task_ids=closed_ids,
            mode=mode,
            dry_run=dry_run,
            pending_paths=pend_set,
            path_lock_fn=path_lock_fn,
            is_active_path_fn=is_active_path_fn,
        )
        per_root.append({"repoRoot": str(root), "healthScore": res["healthScore"], "removed": len(res["removed"])})
        total_removed.extend(res["removed"])
        total_unlocked.extend(res["unlocked"])
        total_pruned.extend(res["prunedGhosts"])
        total_zombies.extend(res["removedZombies"])
        total_archived.extend(res["archivedPatches"])
        if not dry_run:
            try:
                from . import mcp_fs
                mcp_fs.invalidate_worktree_cache(root)
            except Exception:
                pass
        rows = worktree_mgr.list_worktrees(root, tasks=active_tasks, include_stats=False)
        for row in rows:
            if row.get("isMain") or not row.get("orphan"):
                continue
            total_orphans += 1
            if row.get("managed"):
                managed_orphans += 1
            else:
                external_orphans += 1
            if len(orphan_items) < 12:
                orphan_items.append({
                    "name": row.get("name") or "",
                    "path": row.get("path") or "",
                    "branch": row.get("branch") or "",
                    "source": row.get("source") or "",
                    "managed": bool(row.get("managed")),
                    "exists": bool(row.get("exists", True)),
                })

    with _PRUNE_STATS_LOCK:
        prev_summary = getattr(board, "_worktree_heal_summary", None) or {}
        prev_orphans = int(prev_summary.get("orphanCount", 0) or 0)
        pruned_total = int(getattr(board, "_wt_pruned_total", 0) or 0) + len(total_pruned)
        board._wt_pruned_total = pruned_total
        summary = {
            "ok": True,
            "throttled": False,
            "checkedAt": round(time.time(), 3),
            "prunedCount": len(total_pruned),
            "unlockedCount": len(total_unlocked),
            "zombiesCleaned": len(total_zombies),
            "removedCount": len(total_removed),
            "prunedTotal": pruned_total,
            "orphanCount": total_orphans,
            "managedOrphanCount": managed_orphans,
            "externalOrphanCount": external_orphans,
            "orphanWorktrees": orphan_items,
            "projects": per_root,
        }
        board._worktree_heal_summary = summary

    if total_removed or total_pruned or (total_orphans > 0 and total_orphans != prev_orphans):
        try:
            board.log(
                f"worktree-auto-heal removed={len(total_removed)} pruned={len(total_pruned)} "
                f"unlocked={len(total_unlocked)} zombies={len(total_zombies)} orphans={total_orphans}"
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
                    payload={
                        "removedCount": len(total_removed),
                        "prunedCount": len(total_pruned),
                        "unlockedCount": len(total_unlocked),
                        "orphanCount": total_orphans,
                    },
                )
            except Exception:
                pass

    return {
        **summary,
        "removed": total_removed,
        "unlocked": total_unlocked,
        "prunedGhosts": total_pruned,
        "removedZombies": total_zombies,
        "archivedPatches": total_archived,
    }
