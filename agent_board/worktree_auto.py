"""Multi-Agent Automatic Worktree Control Plane (AllHarness Commercial Engine).

Provides unified multi-project repo-root resolution, cross-engine active worktree
protection (Board tasks, Agent Mesh, Autonomy DAGs, Collaboration lanes, pending ops),
atomic server-side auto-isolation during claim, task-close worktree lifecycle
automation, and takeover worktree validation.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
from typing import Any

from . import mcp_fs, worktree_lifecycle, worktree_mgr, worktree_policy, worktree_ports
from .store_helpers import norm_project, scoped_paths

_CLAIM_LOCKS_GUARD = threading.Lock()
_CLAIM_DECISION_LOCKS: dict[str, threading.RLock] = {}
_COLLAB_LANES_GUARD = threading.RLock()
_FALLBACK_COLLAB_LANES: set[str] = set()


def _claim_decision_lock(repo_root: str | Path) -> threading.RLock:
    """Per-repo lock serializing auto-worktree claim decisions (never blocks integrate/gc)."""
    key = worktree_mgr._norm_path(repo_root)
    with _CLAIM_LOCKS_GUARD:
        lk = _CLAIM_DECISION_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _CLAIM_DECISION_LOCKS[key] = lk
        return lk


def _collab_lane_set(board: Any) -> set[str]:
    if board is None:
        return _FALLBACK_COLLAB_LANES
    with _COLLAB_LANES_GUARD:
        s = getattr(board, "_collab_lane_worktrees", None)
        if not isinstance(s, set):
            s = set()
            board._collab_lane_worktrees = s
        return s


def register_collab_lane_worktree(board: Any, worktree_path: str | Path) -> None:
    norm = worktree_mgr._norm_path(worktree_path)
    if not norm:
        return
    with _COLLAB_LANES_GUARD:
        _collab_lane_set(board).add(norm)


def unregister_collab_lane_worktree(board: Any, worktree_path: str | Path) -> None:
    norm = worktree_mgr._norm_path(worktree_path)
    if not norm:
        return
    with _COLLAB_LANES_GUARD:
        _collab_lane_set(board).discard(norm)


def all_project_roots(board: Any) -> dict[str, Path]:
    """Return normalized `{project_key: resolved_repo_root}` across board, storage, and hub."""
    out: dict[str, Path] = {}
    if board is None:
        return out
    default_proj = norm_project(getattr(board, "default_project", "default") or "default") or "default"

    storage = getattr(board, "storage", None)
    if storage is not None and hasattr(storage, "list_projects"):
        try:
            for row in storage.list_projects() or ():
                key = norm_project(row.get("key") or "")
                raw_rp = str(row.get("rootPath") or row.get("root_path") or "").strip()
                if not key or not raw_rp:
                    continue
                p = Path(raw_rp).expanduser()
                if p.is_dir():
                    out[key] = p.resolve()
        except Exception:
            pass

    hub = getattr(board, "hub", None)
    if hub is not None and hasattr(hub, "list_projects"):
        try:
            for item in (hub.list_projects().get("items") or ()):
                key = norm_project(item.get("key") or "")
                raw_rp = str(item.get("rootPath") or "").strip()
                if not key or not raw_rp:
                    continue
                p = Path(raw_rp).expanduser()
                if p.is_dir():
                    out[key] = p.resolve()
        except Exception:
            pass

    # board.repo_root is always authoritative for default_proj (even if mutated after Board.__init__)
    repo_root = getattr(board, "repo_root", None)
    if repo_root:
        try:
            rp = Path(repo_root).expanduser().resolve()
            if rp.is_dir():
                out[default_proj] = rp
        except OSError:
            pass
    return out


def _lookup_task(board: Any, task_id: int) -> dict[str, Any] | None:
    if board is None or int(task_id or 0) <= 0:
        return None
    tid = int(task_id)
    try:
        with board.lock:
            t = board._find(tid)
            if t:
                return dict(t)
    except Exception:
        pass
    storage = getattr(board, "storage", None)
    if storage is not None and hasattr(storage, "get_task_full"):
        try:
            row, _, _ = storage.get_task_full(tid)
            if row:
                return dict(row)
        except Exception:
            pass
    return None


def resolve_repo_root(
    board: Any,
    *,
    project: str = "",
    task_id: int = 0,
    task: dict[str, Any] | None = None,
    worktree_path: str | Path = "",
) -> Path:
    """Resolve the authoritative Git repository root for a project, task, or worktree."""
    roots = all_project_roots(board)
    fallback = Path(getattr(board, "repo_root", ".")).expanduser().resolve()

    t_obj = task
    if t_obj is None and int(task_id or 0) > 0:
        t_obj = _lookup_task(board, int(task_id))

    proj_key = norm_project(project or (t_obj or {}).get("project") or "")
    if proj_key and proj_key in roots:
        return roots[proj_key]

    wt_raw = str(worktree_path or "").strip()
    if wt_raw:
        wt_norm = worktree_mgr._norm_path(wt_raw)
        # Match longest registered project root prefix first
        for _, rp in sorted(roots.items(), key=lambda kv: len(str(kv[1])), reverse=True):
            rp_norm = worktree_mgr._norm_path(rp)
            if wt_norm == rp_norm or wt_norm.startswith(rp_norm + "/"):
                return rp
        wt_p = Path(wt_raw)
        if wt_p.is_dir():
            c_gd, out_gd, _ = worktree_mgr._git_text(wt_p, ["rev-parse", "--git-common-dir"], cwd=wt_p, timeout=5)
            if c_gd == 0 and out_gd.strip():
                gd = Path(out_gd.strip())
                if not gd.is_absolute():
                    gd = (wt_p / gd).resolve()
                cand_root = gd.parent if gd.name == ".git" else gd
                if cand_root.is_dir():
                    return cand_root.resolve()

    if t_obj and not wt_raw and str(t_obj.get("worktree") or "").strip():
        return resolve_repo_root(board, project=proj_key, worktree_path=str(t_obj["worktree"]))

    return fallback


def validate_worktree_for_project(board: Any, wt_path: str | Path, *, project: str = "") -> tuple[bool, str]:
    """Ensure `wt_path` is a valid non-main worktree belonging to `project`'s repository."""
    raw = str(wt_path or "").strip()
    if not raw:
        return True, ""
    proj_root = resolve_repo_root(board, project=project)
    wt_p = Path(raw) if Path(raw).is_absolute() else (proj_root / raw)
    entry, kind = worktree_mgr._find_registered(proj_root, wt_p)
    if kind != "worktree" or not entry:
        return False, f"Worktree 不属于项目 {project or 'default'} 或未在 Git 仓库中注册"
    return True, str(entry["path"])


def filter_tasks_for_project(
    tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    project: str = "",
    default_project: str = "default",
    *,
    roots_map: dict[str, Path] | None = None,
) -> list[dict[str, Any]]:
    """Filter task rows to the target project/repository namespace."""
    def_proj = norm_project(default_project or "default") or "default"
    raw_target = norm_project(project or def_proj) or def_proj
    if roots_map:
        def_root = roots_map.get(def_proj)
        target_root = roots_map.get(raw_target, def_root)
        out_r: list[dict[str, Any]] = []
        for row in tasks or ():
            if not isinstance(row, dict):
                continue
            rp_key = norm_project(row.get("project") or def_proj) or def_proj
            row_root = roots_map.get(rp_key, def_root)
            if target_root is not None and row_root is not None:
                if worktree_mgr._norm_path(row_root) == worktree_mgr._norm_path(target_root):
                    out_r.append(row)
            elif rp_key == raw_target:
                out_r.append(row)
        return out_r

    out: list[dict[str, Any]] = []
    for row in tasks or ():
        if not isinstance(row, dict):
            continue
        row_proj = norm_project(row.get("project") or def_proj) or def_proj
        if row_proj == raw_target:
            out.append(row)
    return out


def collect_active_worktree_paths(board: Any, *, exclude_task_id: int = 0) -> dict[str, str]:
    """Collect normalized active worktree paths across Board, Mesh, Autonomy, Collab, and pending ops."""
    active: dict[str, str] = {}
    if board is None:
        return active

    try:
        from . import worktree_api
        for p in worktree_api.pending_worktree_paths():
            if p:
                active.setdefault(p, "pending_operation")
    except Exception:
        pass

    with _COLLAB_LANES_GUARD:
        for p in _collab_lane_set(board):
            if p:
                active.setdefault(p, "collab_lane")

    excl_tid = int(exclude_task_id or 0)
    task_snaps: list[tuple[int, str, str]] = []
    try:
        with board.lock:
            for t in board.state.get("tasks", ()):
                if str(t.get("status") or "").strip().lower() not in ("active", "waiting", "queued", "running"):
                    continue
                tid = int(t.get("id") or 0)
                if excl_tid > 0 and tid == excl_tid:
                    continue
                wt = str(t.get("worktree") or "").strip()
                if wt:
                    task_snaps.append((tid, str(t.get("project") or ""), wt))
    except Exception:
        pass
    if task_snaps:
        roots = all_project_roots(board)
        fallback_root = Path(getattr(board, "repo_root", ".")).expanduser().resolve()
        def_proj = norm_project(getattr(board, "default_project", "default") or "default") or "default"
        for tid, proj, wt in task_snaps:
            rp = roots.get(norm_project(proj or def_proj) or def_proj) or fallback_root
            wt_p = Path(wt) if Path(wt).is_absolute() else (rp / wt)
            active.setdefault(worktree_mgr._norm_path(wt_p), f"active_task:#{tid}")

    storage = getattr(board, "storage", None)
    conn = getattr(storage, "conn", None) if storage is not None else None
    db_lock = getattr(storage, "_db_lock", None) if storage is not None else None
    if conn is not None and db_lock is not None:
        try:
            with db_lock:
                for sql, kind in (
                    (
                        "SELECT id, task_id, worktree_path FROM mesh_dispatches "
                        "WHERE status IN ('queued','running') AND worktree_path != ''",
                        "mesh_dispatch",
                    ),
                    (
                        "SELECT id, node_key, worktree_path FROM autonomy_nodes "
                        "WHERE status IN ('running','reviewing','waiting_gate') AND worktree_path != ''",
                        "autonomy_node",
                    ),
                ):
                    try:
                        rows = conn.execute(sql).fetchall()
                    except Exception:
                        continue
                    for r in rows:
                        wp = str(r["worktree_path"] or "").strip()
                        if not wp:
                            continue
                        if kind == "mesh_dispatch" and excl_tid > 0 and int(r["task_id"] or 0) == excl_tid:
                            continue
                        ident = r["id"] if kind == "mesh_dispatch" else (r["node_key"] or r["id"])
                        active.setdefault(worktree_mgr._norm_path(wp), f"{kind}:{ident}")
        except Exception:
            pass

    return active


def is_worktree_in_use(board: Any, cand_path: str | Path, *, exclude_task_id: int = 0) -> tuple[bool, str]:
    """Return `(True, owner_reason)` if `cand_path` is actively bound by any engine."""
    key = worktree_mgr._norm_path(cand_path)
    if not key:
        return False, ""
    active = collect_active_worktree_paths(board, exclude_task_id=exclude_task_id)
    reason = active.get(key, "")
    return bool(reason), reason


def _attach_kb_pack(board: Any, result: dict[str, Any], project: str, title: str, scope: list[str]) -> None:
    if not result.get("ok"):
        return
    try:
        from . import extensions
        if extensions.is_enabled("kb"):
            from . import kb_curator
            result["kb"] = kb_curator.build_task_kb_pack(board, project, title=title, scope=scope)
    except Exception:
        pass


def claim_with_auto_worktree(
    board: Any,
    payload: dict[str, Any],
    *,
    actor: str = "operator",
    is_local: bool = True,
    auth: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Atomically evaluate isolation policy and claim/fork into an isolated worktree if needed."""
    from . import worktree_api

    agent = str(payload.get("agent") or actor or "").strip()
    title = str(payload.get("title") or "").strip()
    raw_scope = payload.get("scope") or []
    scope = [str(s).strip() for s in raw_scope.split(",") if str(s).strip()] if isinstance(raw_scope, str) else [
        str(s).strip() for s in raw_scope if str(s).strip()
    ]
    intent = str(payload.get("intent") or "edit").strip().lower() or "edit"
    kind = str(payload.get("kind") or "dev").strip() or "dev"
    lane = str(payload.get("lane") or "").strip()
    explicit_wt = str(payload.get("worktree") or "").strip()
    project = str(payload.get("project") or "").strip()
    cwd = str(payload.get("cwd") or "").strip()
    wait = bool(payload.get("wait"))
    force = bool(payload.get("force"))
    auto_mode = payload.get("autoWorktree")
    auto_force = str(auto_mode).strip().lower() == "force"
    client = payload.get("client") if isinstance(payload.get("client"), dict) else {}

    repo_root = resolve_repo_root(board, project=project)

    # Auto-bind if agent is already operating inside an isolated worktree (prevent nested worktrees)
    if cwd and not explicit_wt:
        iso_kind, iso_wt_root = worktree_policy.detect_self_isolated_worktree(repo_root, cwd)
        if iso_kind and iso_wt_root:
            explicit_wt = iso_wt_root
            payload = {**payload, "worktree": explicit_wt}

    role = str((auth or {}).get("role") or "")
    can_auto = (
        bool(auto_mode)
        and str(auto_mode).strip().lower() not in ("0", "false", "off", "no")
        and intent == "edit"
        and not wait
        and not lane
        and not explicit_wt
        and bool(scope)
        and is_local
        and role in ("operator", "project")
    )

    if not can_auto:
        result = board.claim(
            agent=agent,
            title=title,
            scope=scope,
            intent=intent,
            kind=kind,
            ttl_min=payload.get("ttlMin"),
            lane=lane,
            worktree=explicit_wt,
            note=str(payload.get("note") or ""),
            acceptance=payload.get("acceptance") or [],
            parent=payload.get("parent"),
            force=force,
            client=client,
            priority=payload.get("priority"),
            pid=payload.get("pid"),
            host=str(payload.get("host") or ""),
            wait=wait,
            project=project,
        )
        _attach_kb_pack(board, result, project, title, scope)
        st = 200 if result.get("ok") else (409 if result.get("decision") in ("blocked", "locked") else 400)
        return st, result

    policy = worktree_policy.load_worktree_policy(repo_root)
    scoped = scoped_paths(
        scope,
        project,
        repo_root=repo_root,
        default_project=getattr(board, "default_project", "default"),
    )

    with _claim_decision_lock(repo_root):
        if scoped:
            with board.lock:
                holders = board._exclusive_holders_locked(scoped)
            if holders:
                who = "、".join(f"#{h['id']} {h.get('agent')}" for h in holders[:3])
                return 409, {
                    "ok": False,
                    "decision": "locked",
                    "agent": agent,
                    "level": "block",
                    "message": f"{who} 持有独占锁，不能通过自动 Worktree 绕过，请排队或协商",
                    "blockers": [{"id": h["id"], "agent": h.get("agent"), "title": h.get("title")} for h in holders[:5]],
                }

        with board.lock:
            active_rows = [dict(t) for t in board.state.get("tasks", []) if t.get("status") in ("active", "waiting")]
        proj_active = filter_tasks_for_project(
            active_rows,
            project,
            getattr(board, "default_project", "default"),
            roots_map=all_project_roots(board),
        )
        dec = worktree_policy.decide_isolation(
            repo_root=repo_root,
            task={"id": 0, "agent": agent, "scope": scope},
            active_tasks=proj_active,
            rel_path=(scope[0] if len(scope) == 1 else ""),
            purpose="claim",
            cwd=cwd,
            state_dir=getattr(board, "dir", None),
        )

        if dec["mode"] == "worktree" and (auto_force or policy.get("autoIsolateOnClaim", True)):
            reasons_str = ", ".join(dec.get("reasons") or [])
            fork_payload = {
                **payload,
                "agent": agent,
                "title": title,
                "scope": scope,
                "project": project,
                "autoIsolated": True,
                "reason": reasons_str,
                "isolationAdvice": dec,
            }
            fork_res = worktree_api.fork_on_conflict(board, fork_payload, actor=agent or "operator", repo_root=repo_root)
            if fork_res.get("ok"):
                return 200, fork_res
            if fork_res.get("decision") == "locked":
                return 409, fork_res
            if auto_force:
                return 400, fork_res
            fallback_err = str(fork_res.get("error") or "fork_failed")
        else:
            fallback_err = ""

        result = board.claim(
            agent=agent,
            title=title,
            scope=scope,
            intent=intent,
            kind=kind,
            ttl_min=payload.get("ttlMin"),
            lane=lane,
            worktree=explicit_wt,
            note=str(payload.get("note") or ""),
            acceptance=payload.get("acceptance") or [],
            parent=payload.get("parent"),
            force=force,
            client=client,
            priority=payload.get("priority"),
            pid=payload.get("pid"),
            host=str(payload.get("host") or ""),
            wait=wait,
            project=project,
        )
        result["isolationAdvice"] = dec
        if dec["mode"] == "serialize":
            result["serializeRecommended"] = True
        if fallback_err and not result.get("autoIsolated"):
            result["autoWorktreeFallback"] = fallback_err
        _attach_kb_pack(board, result, project, title, scope)
        st = 200 if result.get("ok") else (409 if result.get("decision") in ("blocked", "locked") else 400)
        return st, result


def _probe_wt_changes(repo_root: Path, wt_path: Path) -> tuple[int, int]:
    dirty = 0
    ahead = 0
    c_st, out_st, _ = worktree_mgr._git_text(repo_root, ["status", "--porcelain=v1"], cwd=wt_path, timeout=8)
    if c_st == 0:
        dirty = len([ln for ln in out_st.splitlines() if ln.strip()])
    c_mh, out_mh, _ = worktree_mgr._git_text(repo_root, ["rev-parse", "HEAD"], cwd=repo_root, timeout=6)
    if c_mh == 0 and out_mh.strip():
        c_ah, out_ah, _ = worktree_mgr._git_text(
            repo_root, ["rev-list", "--count", f"{out_mh.strip()}..HEAD"], cwd=wt_path, timeout=6,
        )
        if c_ah == 0 and out_ah.strip().isdigit():
            ahead = int(out_ah.strip())
    return dirty, ahead


def _has_active_port(repo_root: Path, wt_path: Path) -> bool:
    try:
        ports = worktree_ports.attribute_ports_to_worktrees([{"path": str(wt_path), "name": wt_path.name}], strict=False)
        wt_norm = worktree_mgr._norm_path(wt_path)
        return any(
            worktree_mgr._norm_path(p.get("worktreePath") or "") == wt_norm
            and str(p.get("confidence") or "").lower() in ("cwd", "command", "high", "exact", "medium")
            for p in ports
        )
    except Exception:
        return False


def handle_task_close_worktree(
    board: Any,
    task_id: Any,
    *,
    actor: str = "",
    result: str = "done",
    note: str = "",
    auto_integrate: bool = False,
    keep_worktree: bool = False,
    integrate_mode: str = "auto",
) -> tuple[int, dict[str, Any]]:
    """Manage bound worktree lifecycle on task close: auto-integrate, auto-clean, snapshot, or warn."""
    from . import worktree_api

    result_norm = result if result in ("done", "abandoned") else "done"
    try:
        tid = int(task_id)
    except (TypeError, ValueError):
        tid = 0

    t_row = _lookup_task(board, tid) if tid > 0 else None
    wt_raw = str((t_row or {}).get("worktree") or "").strip()
    if not wt_raw or tid <= 0:
        close_res = board.close(task_id, actor, result_norm, note)
        return (200 if close_res.get("ok") else 400), close_res

    repo_root = resolve_repo_root(board, task_id=tid, task=t_row, worktree_path=wt_raw)
    wt_path = Path(wt_raw) if Path(wt_raw).is_absolute() else (repo_root / wt_raw)
    try:
        wt_path = wt_path.resolve()
    except OSError:
        pass

    src_kind, is_managed = worktree_mgr._classify_worktree(repo_root, wt_path, worktree_mgr._norm_path(wt_path) == worktree_mgr._norm_path(repo_root))
    del src_kind
    wt_exists = wt_path.is_dir()
    in_use, use_reason = is_worktree_in_use(board, wt_path, exclude_task_id=tid)
    port_busy = wt_exists and _has_active_port(repo_root, wt_path)

    dirty = 0
    ahead = 0
    if wt_exists:
        dirty, ahead = _probe_wt_changes(repo_root, wt_path)

    # Branch A: Explicit auto-integrate before closing as done (verify ownership & guards FIRST)
    if result_norm == "done" and auto_integrate and wt_exists and (dirty > 0 or ahead > 0):
        t_status = str((t_row or {}).get("status") or "").strip().lower()
        t_owner = str((t_row or {}).get("agent") or "").strip()
        if t_status not in ("active", "waiting"):
            return 400, {"ok": False, "error": f"任务 #{tid} 状态为 {t_status or 'closed'}，无法关闭或自动集成"}
        if actor and t_owner and t_owner != actor:
            return 403, {"ok": False, "error": f"任务 {tid} 属于 {t_owner}，你关不了"}
        from . import agent_mesh
        if (guard := agent_mesh.check_close_guard(board.storage, tid)):
            return 409, guard
        with worktree_mgr.integrate_repo_lock(repo_root), worktree_api._path_lock(str(wt_path)):
            in_use_now, _ = is_worktree_in_use(board, wt_path, exclude_task_id=tid)
            port_busy_now = _has_active_port(repo_root, wt_path)
            int_res = worktree_mgr.integrate_worktree(
                repo_root,
                wt_path,
                mode=integrate_mode or "auto",
                cleanup=(is_managed and not keep_worktree and not in_use_now and not port_busy_now),
                dry_run=False,
                verify=True,
            )
        if not int_res.get("ok"):
            st = 409 if int_res.get("conflict") else 400
            return st, {
                "ok": False,
                "blockedByWorktree": True,
                "conflict": bool(int_res.get("conflict")),
                "conflictFiles": int_res.get("conflictFiles") or [],
                "integration": int_res,
                "error": int_res.get("error") or "自动集成 Worktree 失败，任务保持开启以防改动丢失",
            }
        mcp_fs.invalidate_worktree_cache(repo_root)
        if int_res.get("cleanedUp"):
            board.set_task_worktree(tid, "", actor=actor or "board", note=f"关闭任务前已自动集成并清理 Worktree ({int_res.get('strategy') or 'auto'})")
        close_res = board.close(tid, actor, result_norm, note)
        if close_res.get("ok"):
            close_res["worktreeLifecycle"] = {
                "action": "auto_integrated",
                "path": str(wt_path),
                "strategy": int_res.get("strategy") or int_res.get("mode") or "auto",
                "cleanedUp": bool(int_res.get("cleanedUp")),
            }
        return (200 if close_res.get("ok") else 400), close_res

    # Branch B: Close task first, then clean/snapshot/warn
    close_res = board.close(tid, actor, result_norm, note)
    if not close_res.get("ok"):
        return 400, close_res

    if not wt_exists or not is_managed or in_use or port_busy:
        if in_use or port_busy:
            close_res["worktreeLifecycle"] = {
                "action": "kept_in_use",
                "path": str(wt_path),
                "reason": use_reason or "active_port",
            }
        return 200, close_res

    policy = worktree_policy.load_worktree_policy(repo_root)
    if dirty == 0 and ahead == 0:
        if not keep_worktree and policy.get("autoCleanOnClose", True):
            with worktree_api._path_lock(str(wt_path)):
                in_use_now, use_reason_now = is_worktree_in_use(board, wt_path, exclude_task_id=tid)
                dirty_now, ahead_now = _probe_wt_changes(repo_root, wt_path) if wt_path.is_dir() else (0, 0)
                if in_use_now or dirty_now > 0 or ahead_now > 0:
                    close_res["worktreeLifecycle"] = {
                        "action": "kept_in_use" if in_use_now else "pending_changes_warning",
                        "path": str(wt_path),
                        "reason": use_reason_now or "concurrent_changes",
                    }
                    return 200, close_res
                rm_res = worktree_mgr.remove_worktree(
                    repo_root, wt_path, force=False, delete_branch=True, snapshot=False,
                )
            if rm_res.get("ok"):
                mcp_fs.invalidate_worktree_cache(repo_root)
                board.set_task_worktree(tid, "", actor=actor or "board")
                close_res["worktreeLifecycle"] = {
                    "action": "auto_cleaned_clean",
                    "path": str(wt_path),
                    "cleanedUp": True,
                }
        return 200, close_res

    if result_norm == "abandoned":
        snap_res = worktree_lifecycle.snapshot_worktree(repo_root, wt_path, label=f"abandoned-t{tid}")
        close_res["worktreeLifecycle"] = {
            "action": "snapshotted_abandoned",
            "path": str(wt_path),
            "dirtyCount": dirty,
            "aheadCount": ahead,
            "snapshotRef": str(snap_res.get("ref") or "") if snap_res.get("ok") else "",
        }
        return 200, close_res

    # Done without autoIntegrate and still has unmerged changes
    hint = f"allharness worktree integrate {tid} --cleanup"
    try:
        board.say(tid, "board", f"提示：关联 Worktree 尚有 {dirty} 项未提交改动、{ahead} 个未合入提交，已保留目录；合入请运行 `{hint}`")
    except Exception:
        pass
    close_res["worktreeLifecycle"] = {
        "action": "pending_changes_warning",
        "hasPendingChanges": True,
        "path": str(wt_path),
        "dirtyCount": dirty,
        "aheadCount": ahead,
        "hint": hint,
    }
    return 200, close_res


def sanitize_takeover_worktree(board: Any, wt_path: str | Path | None, *, project: str = "") -> tuple[str, str]:
    """Validate inherited worktree on task takeover; clear stale/missing bindings safely."""
    raw = str(wt_path or "").strip()
    if not raw:
        return "", ""
    repo_root = resolve_repo_root(board, project=project, worktree_path=raw)
    wt_p = Path(raw) if Path(raw).is_absolute() else (repo_root / raw)
    if wt_p.is_dir():
        entry, kind = worktree_mgr._find_registered(repo_root, wt_p)
        if kind == "worktree" and entry:
            return str(entry["path"]), ""
    return "", "原任务绑定的 Worktree 目录已不存在或未注册，已自动解除失效绑定；如需找回旧改动请查看 worktree snapshots"
