"""Worktree-aware conflict detection, cluster aggregation, and directory concurrency metrics.

Aligns multi-agent concurrency governance with Clash (predictive conflict radar),
Worktrunk / Codex App (worktree isolation), and GitHub Merge Queue (hotspot serialization).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .store_helpers import (
    _dir_of,
    _lock_overlap,
    _overlap,
    display_path,
    is_dir_scope,
)

_LEVEL_ORDER = {"none": 0, "info": 1, "warn": 2, "block": 3}
_KIND_ORDER = {"dir": 1, "file": 2, "lock": 3}


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def norm_worktree_key(worktree: Any, repo_root: str | Path | None = None) -> str:
    """Normalize a task's worktree path; empty or equal to repo_root maps to '' (main repo)."""
    raw = str(worktree or "").strip()
    if not raw:
        return ""
    try:
        wt_norm = os.path.normcase(os.path.realpath(raw)).replace("\\", "/").rstrip("/")
    except OSError:
        wt_norm = os.path.normcase(raw).replace("\\", "/").rstrip("/")
    if repo_root:
        try:
            root_norm = os.path.normcase(os.path.realpath(str(repo_root))).replace("\\", "/").rstrip("/")
        except OSError:
            root_norm = os.path.normcase(str(repo_root)).replace("\\", "/").rstrip("/")
        if wt_norm == root_norm:
            return ""
    return wt_norm


def tasks_physically_isolated(wt_a: Any, wt_b: Any, repo_root: str | Path | None = None) -> bool:
    """Return True when two tasks operate in distinct physical working directories."""
    return norm_worktree_key(wt_a, repo_root) != norm_worktree_key(wt_b, repo_root)


def worktree_label(worktree: Any, repo_root: str | Path | None = None) -> str:
    """Short human-readable worktree label ('main' or 'wt:<dir>')."""
    key = norm_worktree_key(worktree, repo_root)
    if not key:
        return "main"
    base = key.rsplit("/", 1)[-1] or "worktree"
    return f"wt:{base}"


def _matches_hotspot(path: str, hotspots: tuple[str, ...] | list[str]) -> bool:
    if not path or not hotspots:
        return False
    try:
        from .worktree_policy import glob_match, norm_scope_entry
    except Exception as exc:
        import logging
        logging.warning("conflict_engine._matches_hotspot import failed: %s", exc)
        return False
    norm = norm_scope_entry(path)
    if not norm:
        return False
    return any(glob_match(norm, g) for g in hotspots if g)


def compute_pairwise_conflicts(
    tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    repo_root: str | Path | None = None,
    dir_threshold: int = 3,
) -> list[dict[str, Any]]:
    """Compute worktree-aware pairwise conflicts for board/cockpit consumption."""
    out: list[dict[str, Any]] = []
    task_list = list(tasks or ())
    for i, a in enumerate(task_list):
        aid = _safe_int(a.get("id"))
        if aid <= 0:
            continue
        agent_a = str(a.get("agent") or "").strip()
        for b in task_list[i + 1:]:
            bid = _safe_int(b.get("id"))
            if bid <= 0:
                continue
            agent_b = str(b.get("agent") or "").strip()
            if agent_a and agent_a == agent_b:
                continue
            locked = a.get("mode") == "exclusive" or b.get("mode") == "exclusive"
            a_scope = a.get("scope") or []
            b_scope = b.get("scope") or []
            hits = (
                _lock_overlap(a_scope, b_scope)
                if locked
                else _overlap(a_scope, b_scope, repo_root=repo_root)
            )
            if not hits:
                continue
            kind = "file" if any(k == "file" for _p, k in hits) else "dir"
            isolated = (not locked) and tasks_physically_isolated(
                a.get("worktree"), b.get("worktree"), repo_root=repo_root
            )
            relation = "exclusive_lock" if locked else ("merge_watch" if isolated else "live_collision")
            if locked:
                level = "block"
            elif isolated:
                level = "info"
            elif kind == "file":
                level = "block"
            else:
                level = "warn"
            out.append({
                "a": aid,
                "b": bid,
                "agents": [a.get("agent"), b.get("agent")],
                "titles": [a.get("title"), b.get("title")],
                "kind": "lock" if locked else kind,
                "level": level,
                "isolated": isolated,
                "relation": relation,
                "worktrees": [
                    worktree_label(a.get("worktree"), repo_root),
                    worktree_label(b.get("worktree"), repo_root),
                ],
                "threshold": int(dir_threshold),
                "paths": [p for p, _k in hits][:4],
            })
    return out


def build_conflict_clusters(
    tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    conflicts: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    repo_root: str | Path | None = None,
    dir_threshold: int = 3,
    hotspots: tuple[str, ...] | list[str] = (),
) -> list[dict[str, Any]]:
    """Aggregate pairwise conflicts into per-path clusters to eliminate O(n^2) UI spam."""
    task_map: dict[int, dict[str, Any]] = {}
    for t in tasks or ():
        tid = _safe_int(t.get("id"))
        if tid > 0:
            task_map[tid] = t

    buckets: dict[str, dict[str, Any]] = {}
    for c in conflicts or ():
        paths = [display_path(p) for p in (c.get("paths") or []) if p]
        if not paths:
            continue
        primary = paths[0]
        entry = buckets.setdefault(primary, {
            "path": primary,
            "kind": c.get("kind") or "dir",
            "level": c.get("level") or "info",
            "hasLive": False,
            "hasLock": False,
            "taskIds": set(),
            "pairs": 0,
        })
        entry["pairs"] += 1
        if _KIND_ORDER.get(str(c.get("kind") or "dir"), 0) > _KIND_ORDER.get(entry["kind"], 0):
            entry["kind"] = c.get("kind") or entry["kind"]
        if _LEVEL_ORDER.get(str(c.get("level") or "info"), 0) > _LEVEL_ORDER.get(entry["level"], 0):
            entry["level"] = c.get("level") or entry["level"]
        if c.get("kind") == "lock":
            entry["hasLock"] = True
        if not c.get("isolated"):
            entry["hasLive"] = True
        for tid_raw in (c.get("a"), c.get("b")):
            tid_val = _safe_int(tid_raw)
            if tid_val > 0:
                entry["taskIds"].add(tid_val)

    threshold = max(2, int(dir_threshold or 3))
    clusters: list[dict[str, Any]] = []
    for path, entry in buckets.items():
        task_views: list[dict[str, Any]] = []
        live_count = 0
        isolated_count = 0
        newest_main_advisory_id: int | None = None
        for tid in sorted(entry["taskIds"]):
            t = task_map.get(tid)
            if not t:
                continue
            iso = bool(norm_worktree_key(t.get("worktree"), repo_root))
            if iso:
                isolated_count += 1
            else:
                live_count += 1
                if t.get("mode") != "exclusive":
                    newest_main_advisory_id = tid if (newest_main_advisory_id is None or tid > newest_main_advisory_id) else newest_main_advisory_id
            task_views.append({
                "id": tid,
                "agent": t.get("agent") or "",
                "title": t.get("title") or "",
                "worktree": worktree_label(t.get("worktree"), repo_root),
                "isolated": iso,
                "mode": t.get("mode") or "advisory",
                "status": t.get("status") or "active",
            })

        if entry["hasLock"]:
            relation = "exclusive_lock"
        elif not entry["hasLive"]:
            relation = "merge_watch"
        else:
            relation = "live_collision"

        is_hotspot = _matches_hotspot(path, hotspots)
        kind = entry["kind"]
        if is_hotspot or kind == "lock":
            recommend = "serialize"
        elif relation == "merge_watch":
            recommend = "monitor"
        elif kind == "file" or live_count >= threshold:
            recommend = "worktree"
        else:
            recommend = "narrow_scope"

        clusters.append({
            "path": path,
            "kind": kind,
            "relation": relation,
            "level": entry["level"],
            "liveCount": live_count,
            "isolatedCount": isolated_count,
            "totalTasks": len(task_views),
            "pairCount": entry["pairs"],
            "threshold": threshold,
            "isHotspot": is_hotspot,
            "recommendAction": recommend,
            "suggestedForkTaskId": newest_main_advisory_id,
            "tasks": task_views,
        })

    clusters.sort(
        key=lambda cl: (
            0 if cl["relation"] != "merge_watch" else 1,
            -_LEVEL_ORDER.get(cl["level"], 0),
            -cl["liveCount"],
            -cl["totalTasks"],
            cl["path"],
        )
    )
    return clusters


def directory_concurrency_stats(
    scopes: list[str] | tuple[str, ...],
    active_tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    exclude_task_id: int = 0,
    exclude_agent: str = "",
    repo_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Compute per-directory concurrent edit counts across active tasks."""
    target_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for raw in scopes or ():
        s = display_path(str(raw or "")).replace("\\", "/").strip().strip("/")
        if not s or s in (".", "*"):
            continue
        d = s if is_dir_scope(s, repo_root) else _dir_of(s)
        if d and d not in seen_dirs:
            seen_dirs.add(d)
            target_dirs.append(d)

    if not target_dirs:
        return []

    stats: list[dict[str, Any]] = []
    for d in target_dirs:
        shared_ids: list[int] = []
        isolated_ids: list[int] = []
        for row in active_tasks or ():
            if str(row.get("status") or "active") not in ("active", "waiting"):
                continue
            if str(row.get("intent") or "edit") == "read":
                continue
            rid = _safe_int(row.get("id"))
            if exclude_task_id > 0 and rid == exclude_task_id:
                continue
            if exclude_agent and str(row.get("agent") or "") == exclude_agent:
                continue
            row_scopes = [
                display_path(str(x or "")).replace("\\", "/").strip().strip("/")
                for x in (row.get("fullScope") or row.get("scope") or ())
                if str(x or "").strip()
            ]
            hits = False
            for rs in row_scopes:
                if rs in (".", "*") or rs == d or rs.startswith(d + "/") or d.startswith(rs + "/"):
                    hits = True
                    break
            if not hits:
                continue
            if norm_worktree_key(row.get("worktree"), repo_root):
                isolated_ids.append(rid)
            else:
                shared_ids.append(rid)

        stats.append({
            "dir": d,
            "sharedPeers": len(shared_ids),
            "isolatedPeers": len(isolated_ids),
            "totalPeers": len(shared_ids) + len(isolated_ids),
            "sharedTaskIds": shared_ids,
            "isolatedTaskIds": isolated_ids,
        })

    stats.sort(key=lambda item: (-item["sharedPeers"], -item["totalPeers"], item["dir"]))
    return stats
