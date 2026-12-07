from __future__ import annotations

from contextlib import contextmanager
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import mcp_fs, mcp_settings, worktree_auto, worktree_heal, worktree_lifecycle, worktree_mgr, worktree_policy
from .api import _json
from .store_helpers import scoped_paths

_INTEGRATE_LOCK = threading.RLock()
_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCK_REFS: dict[str, int] = {}
_PENDING_WORKTREE_PATHS: set[str] = set()


def _norm_wt_lock_key(path_val: str) -> str:
    return os.path.normcase(os.path.realpath(str(path_val or ""))).replace("\\", "/").rstrip("/")


@contextmanager
def _path_lock(path_val: str):
    key = _norm_wt_lock_key(path_val)
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            if len(_PATH_LOCKS) > 512:
                for k in list(_PATH_LOCKS):
                    if _PATH_LOCK_REFS.get(k, 0) <= 0:
                        _PATH_LOCKS.pop(k, None)
                        _PATH_LOCK_REFS.pop(k, None)
                    if len(_PATH_LOCKS) <= 256:
                        break
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        _PATH_LOCK_REFS[key] = _PATH_LOCK_REFS.get(key, 0) + 1
    lk.acquire()
    try:
        yield lk
    finally:
        lk.release()
        with _PATH_LOCKS_GUARD:
            rem = _PATH_LOCK_REFS.get(key, 1) - 1
            if rem <= 0:
                _PATH_LOCK_REFS.pop(key, None)
            else:
                _PATH_LOCK_REFS[key] = rem


@contextmanager
def _pending_worktree(path_hint: str):
    key = _norm_wt_lock_key(path_hint)
    with _PATH_LOCKS_GUARD:
        _PENDING_WORKTREE_PATHS.add(key)
    try:
        yield key
    finally:
        with _PATH_LOCKS_GUARD:
            _PENDING_WORKTREE_PATHS.discard(key)


def pending_worktree_paths() -> set[str]:
    with _PATH_LOCKS_GUARD:
        return set(_PENDING_WORKTREE_PATHS)


def is_active_worktree_path(board, cand_path: str) -> bool:
    in_use, _ = worktree_auto.is_worktree_in_use(board, cand_path)
    return in_use


def _safe_rollback(board, wt_res: dict, wt_path: str, *, repo_root: Path | None = None) -> None:
    if wt_res.get("reused") is False and wt_path:
        rr = Path(repo_root).resolve() if repo_root else worktree_auto.resolve_repo_root(board, worktree_path=wt_path)
        try:
            with _path_lock(wt_path):
                worktree_mgr.remove_worktree(rr, wt_path, force=True, delete_branch=True, snapshot=False, force_unlock=True)
                mcp_fs.invalidate_worktree_cache(rr)
        except Exception as exc:
            logging.warning("worktree rollback failed (%s): %s", wt_path, exc)
GET_ROUTES = frozenset({
    "/_board/api/worktrees/advise",
    "/_board/api/worktrees/radar",
    "/_board/api/worktrees/snapshots",
    "/_board/api/worktrees/health",
})


def dispatch_get(route: str, query: dict, auth: dict, is_local: bool, board):
    allowed_roles = ("operator", "project") if route in (
        "/_board/api/worktrees/advise",
        "/_board/api/worktrees/radar",
        "/_board/api/worktrees/health",
    ) else ("operator",)
    if not is_local or auth.get("role") not in allowed_roles:
        return _json(403, {"ok": False, "error": "查看 Worktree 信息需要本机 operator 权限"})
    if route == "/_board/api/worktrees/advise":
        tid_raw = str(query.get("taskId", [""])[0] or "").strip()
        tid = int(tid_raw) if tid_raw.isdigit() else 0
        rel_path = str(query.get("path", [""])[0] or "").strip()
        raw_scope = str(query.get("scope", [""])[0] or "").strip()
        scope_list = [s.strip() for s in raw_scope.replace(";", ",").split(",") if s.strip()]
        agent = str(query.get("agent", [""])[0] or "").strip()
        tool = str(query.get("tool", [""])[0] or "").strip()
        purpose = str(query.get("purpose", ["write"])[0] or "write").strip()
        project = str(query.get("project", [""])[0] or "").strip()
        cwd = str(query.get("cwd", [""])[0] or "").strip()
        task = None
        if tid > 0:
            row, _, _ = board.storage.get_task_full(tid)
            task = row
            if not project and row:
                project = str(row.get("project") or "").strip()
        elif scope_list or agent:
            task = {"id": 0, "agent": agent, "scope": scope_list, "project": project}
        if not rel_path and len(scope_list) == 1:
            rel_path = scope_list[0]
        target_root = worktree_auto.resolve_repo_root(board, project=project, task_id=tid, task=task)
        with board.lock:
            active_tasks = [
                dict(t) for t in board.state.get("tasks", [])
                if t.get("status") in ("active", "waiting")
            ]
        proj_active = worktree_auto.filter_tasks_for_project(
            active_tasks, project, getattr(board, "default_project", "default"),
            roots_map=worktree_auto.all_project_roots(board),
        )
        gw_mode = str(mcp_settings.get_store(board).get().get("isolationMode") or "smart").strip().lower()
        policy = worktree_policy.load_worktree_policy(target_root)
        dec = worktree_policy.decide_isolation(
            repo_root=target_root,
            task=task,
            active_tasks=proj_active,
            rel_path=rel_path,
            tool=tool,
            purpose=purpose,
            gateway_mode=gw_mode,
            state_dir=getattr(board, "dir", None),
            cwd=cwd,
        )
        return _json(200, {
            "ok": True,
            **dec,
            "repoRoot": str(target_root),
            "autoIsolateOnClaim": bool(policy.get("autoIsolateOnClaim", True)),
            "dirConcurrencyThreshold": int(policy.get("dirConcurrencyThreshold") or 3),
        })
    if route == "/_board/api/worktrees/radar":
        project = str(query.get("project", [""])[0] or "").strip()
        target_root = worktree_auto.resolve_repo_root(board, project=project) if project else None
        snap = worktree_lifecycle.get_radar_snapshot(repo_root=target_root)
        top_mem = worktree_policy.ConflictMemory(getattr(board, "dir", None)).top(10)
        return _json(200, {"ok": True, **snap, "hotPaths": top_mem})
    if route == "/_board/api/worktrees/snapshots":
        project = str(query.get("project", [""])[0] or "").strip()
        target_root = worktree_auto.resolve_repo_root(board, project=project)
        return _json(200, {"ok": True, "repoRoot": str(target_root), "items": worktree_lifecycle.list_snapshots(target_root)})
    if route == "/_board/api/worktrees/health":
        active_tasks, closed_ids, roots = worktree_heal._collect_board_tasks_and_roots(board)
        pending_set = pending_worktree_paths()
        fresh = str(query.get("refresh", query.get("fresh", [""]))[0] or "").strip().lower() in ("1", "true", "yes")
        all_projects = str(query.get("allProjects", ["1"])[0] or "1").strip().lower() not in ("0", "false", "no")
        target_roots = roots if (all_projects and len(roots) > 1) else [Path(board.repo_root).resolve()]
        reports = [
            worktree_heal.diagnose_worktrees(
                r,
                tasks=active_tasks,
                closed_task_ids=closed_ids,
                pending_paths=pending_set,
                include_stats=True,
                fresh=fresh,
            )
            for r in target_roots
        ]
        primary = dict(reports[0])
        if len(reports) > 1:
            primary["projects"] = reports
        return _json(200, primary)
    return _json(404, {"ok": False, "error": f"未知 Worktree GET 路由: {route}"})


def fork_on_conflict(
    board,
    payload: dict,
    *,
    actor: str = "operator",
    reason: str = "",
    repo_root: Path | None = None,
) -> dict:
    """Create an isolated Git worktree and re-claim/activate a conflicting task into it."""
    tid_raw = payload.get("taskId") or payload.get("id")
    tid = int(tid_raw) if str(tid_raw or "").isdigit() else 0
    scope = payload.get("scope") or []
    if isinstance(scope, str):
        scope = [s.strip() for s in scope.split(",") if s.strip()]
    title = str(payload.get("title") or "").strip()
    agent = str(payload.get("agent") or actor or "operator").strip()
    project = str(payload.get("project") or "").strip()

    if tid > 0 and (not title or not scope):
        row, _, _ = board.storage.get_task_full(tid)
        if row:
            title = title or str(row.get("title") or f"Task #{tid}")
            scope = scope or list(row.get("scope") or [])
            agent = str(payload.get("agent") or row.get("agent") or agent)
            project = project or str(row.get("project") or "")

    target_root = Path(repo_root).resolve() if repo_root else worktree_auto.resolve_repo_root(board, project=project, task_id=tid)

    # 独占锁不可被 worktree 分叉绕过；仅对同一路径加分片 RLock + _PENDING_WORKTREE_PATHS 防 /gc 误删，不阻塞其它任务的并发隔离
    scoped = scoped_paths(scope, project, repo_root=target_root, default_project=getattr(board, "default_project", "")) if scope else []
    if scoped:
        with board.lock:
            holders = board._exclusive_holders_locked(scoped, exclude=(tid if tid > 0 else None))
        if holders:
            who = "、".join(f"#{h['id']} {h.get('agent')}" for h in holders[:3])
            return {
                "ok": False,
                "decision": "locked",
                "forked": False,
                "error": f"{who} 持有独占锁，不能通过自动 Worktree 绕过，请排队或协商",
                "blockers": [{"id": h["id"], "agent": h.get("agent"), "title": h.get("title")} for h in holders[:5]],
            }

    safe_agent = re.sub(r"[^A-Za-z0-9._-]+", "-", agent).strip("-.")[:24] or "agent"
    wt_key = tid if tid > 0 else f"auto-{safe_agent}-{uuid.uuid4().hex[:8]}"
    expected_wt = str((target_root / ".agents" / "worktrees" / (str(payload.get("name") or f"task-{wt_key}"))).resolve())
    actual_key: str | None = None
    with _path_lock(expected_wt), _pending_worktree(expected_wt):
        try:
            wt_res = worktree_mgr.ensure_worktree(
                target_root,
                wt_key,
                name=str(payload.get("name") or ""),
                branch=str(payload.get("branch") or ""),
                base_ref=str(payload.get("baseRef") or "HEAD"),
                setup_hook=str(payload.get("setupHook") or ""),
            )
            if not wt_res.get("ok"):
                return {"ok": False, "forked": False, "error": wt_res.get("error") or "Failed to create worktree", "worktree": wt_res}

            wt_path = str(wt_res["path"])
            actual_key = _norm_wt_lock_key(wt_path)
            with _PATH_LOCKS_GUARD:
                _PENDING_WORKTREE_PATHS.add(actual_key)
            mcp_fs.invalidate_worktree_cache(target_root)
            why = str(reason or payload.get("reason") or "").strip()

            if tid > 0:
                if scoped:
                    with board.lock:
                        holders2 = board._exclusive_holders_locked(scoped, exclude=tid)
                    if holders2:
                        _safe_rollback(board, wt_res, wt_path, repo_root=target_root)
                        who = "、".join(f"#{h['id']} {h.get('agent')}" for h in holders2[:3])
                        return {"ok": False, "decision": "locked", "forked": False, "error": f"{who} 持有独占锁"}
                claim_res = board.set_task_worktree(
                    tid,
                    wt_path,
                    actor=actor,
                    note=f"Conflict auto-forked to isolated worktree: {wt_res.get('name')} ({wt_res.get('branch')})" + (f" [{why}]" if why else ""),
                )
                if not claim_res.get("ok"):
                    _safe_rollback(board, wt_res, wt_path, repo_root=target_root)
                    return {"ok": False, "forked": False, "error": claim_res.get("error") or "Failed to bind worktree", "task": claim_res}
                if scope:
                    worktree_policy.ConflictMemory(getattr(board, "dir", None)).record(scope, weight=0.5)
                return {"ok": True, "forked": True, "worktree": wt_res, "taskId": tid, "task": claim_res}

            raw_note = str(payload.get("note") or "").strip()
            iso_note = f"智能隔离至独立 Worktree ({wt_res.get('branch')})" + (f": {why}" if why else "")
            full_note = f"{raw_note} | {iso_note}" if raw_note else iso_note
            client_obj = payload.get("client") if isinstance(payload.get("client"), dict) else {}
            claim_res = board.claim(
                agent=agent,
                title=title or "Isolated worktree task",
                scope=scope,
                intent=str(payload.get("intent") or "edit"),
                kind=str(payload.get("kind") or "dev"),
                ttl_min=payload.get("ttlMin"),
                lane=str(payload.get("lane") or ""),
                worktree=wt_path,
                note=full_note,
                acceptance=payload.get("acceptance") or [],
                parent=payload.get("parent"),
                force=True,
                client=client_obj,
                priority=payload.get("priority"),
                pid=payload.get("pid"),
                host=str(payload.get("host") or ""),
                project=project,
            )
            if not claim_res.get("ok"):
                _safe_rollback(board, wt_res, wt_path, repo_root=target_root)
                return {**claim_res, "ok": False, "forked": False}
            if scope:
                worktree_policy.ConflictMemory(getattr(board, "dir", None)).record(scope, weight=0.5)
            try:
                from . import extensions
                if extensions.is_enabled("kb"):
                    from . import kb_curator
                    claim_res["kb"] = kb_curator.build_task_kb_pack(board, project, title=title, scope=scope)
            except Exception:
                pass
            out = {**claim_res, "forked": True, "worktree": wt_res}
            if payload.get("autoIsolated"):
                out["autoIsolated"] = True
                out["decision"] = "isolated_worktree"
                if payload.get("isolationAdvice"):
                    out["isolationAdvice"] = payload.get("isolationAdvice")
            return out
        finally:
            if actual_key is not None:
                with _PATH_LOCKS_GUARD:
                    _PENDING_WORKTREE_PATHS.discard(actual_key)


def dispatch(method, route, payload, auth, is_local, board):
    allowed_roles = ("operator", "project") if route.endswith((
        "/fork-conflict", "/integrate", "/sync", "/radar/scan",
    )) else ("operator",)
    if method != "POST" or not is_local or auth.get("role") not in allowed_roles:
        return _json(403, {"ok": False, "error": "管理 Worktree 需要本机 operator 权限"})
    actor = str(payload.get("agent") or payload.get("actor") or "operator")
    tid_raw = payload.get("taskId") or payload.get("id")
    tid = int(tid_raw) if str(tid_raw or "").isdigit() else 0
    project_arg = str(payload.get("project") or "").strip()

    def resolve_path():
        value = str(payload.get("path") or payload.get("worktree") or "").strip()
        if not value and tid > 0:
            row, _, _ = board.storage.get_task_full(tid)
            value = str((row or {}).get("worktree") or "").strip()
        return value

    if route.endswith("/radar/scan"):
        active_tasks, _, roots = worktree_heal._collect_board_tasks_and_roots(board)
        mem = worktree_policy.ConflictMemory(getattr(board, "dir", None))
        def_proj = getattr(board, "default_project", "default")
        roots_map = worktree_auto.all_project_roots(board)
        proj_by_root = {worktree_mgr._norm_path(p): k for k, p in roots_map.items()}
        target_roots = (
            [worktree_auto.resolve_repo_root(board, project=project_arg)]
            if project_arg
            else [r for r in roots if (r / ".git").exists()]
        )
        for rr in target_roots:
            if not (rr / ".git").exists():
                continue
            p_key = proj_by_root.get(worktree_mgr._norm_path(rr), "")
            rr_tasks = worktree_auto.filter_tasks_for_project(active_tasks, p_key, def_proj) if p_key else active_tasks
            worktree_lifecycle.scan_radar(
                rr, rr_tasks, memory=mem,
                notify=lambda t_id, msg: board.say(t_id, "worktree-radar", msg),
            )
        snap = worktree_lifecycle.get_radar_snapshot(
            repo_root=(target_roots[0] if (project_arg and target_roots) else None),
        )
        return _json(200, {"ok": True, **snap, "hotPaths": mem.top(10)})

    if route.endswith("/fork-conflict"):
        res = fork_on_conflict(board, payload, actor=actor)
        st = 200 if res.get("ok") else (409 if res.get("decision") == "locked" else 400)
        return _json(st, res)

    if route.endswith("/create"):
        if tid <= 0 and not str(payload.get("name") or "").strip():
            return _json(400, {"ok": False, "error": "缺少 taskId 或 worktree name"})
        target_root = worktree_auto.resolve_repo_root(board, project=project_arg, task_id=tid)
        wt_key_c = tid or str(payload.get("name") or "custom")
        exp_c = str((target_root / ".agents" / "worktrees" / (str(payload.get("name") or f"task-{wt_key_c}"))).resolve())
        with _path_lock(exp_c), _pending_worktree(exp_c):
            res = worktree_mgr.ensure_worktree(
                target_root, wt_key_c,
                name=str(payload.get("name") or ""), branch=str(payload.get("branch") or ""),
                base_ref=str(payload.get("baseRef") or "HEAD"), setup_hook=str(payload.get("setupHook") or ""),
            )
            if res.get("ok") and tid > 0:
                with _pending_worktree(str(res["path"])):
                    bind = board.set_task_worktree(tid, str(res["path"]), actor=actor,
                                                   note=f"已分配独立 Worktree: {res.get('name')} ({res.get('branch')})")
                    if not bind.get("ok"):
                        _safe_rollback(board, res, str(res["path"]), repo_root=target_root)
                        return _json(400, {"ok": False, "error": bind.get("error") or "绑定任务失败", "task": bind})
            if res.get("ok"):
                mcp_fs.invalidate_worktree_cache(target_root)
        return _json(200 if res.get("ok") else 400, res)

    if route.endswith("/adopt"):
        path = str(payload.get("path") or "").strip()
        if tid <= 0 or not path:
            return _json(400, {"ok": False, "error": "adopt 需要 taskId 与 path"})
        target_root = worktree_auto.resolve_repo_root(board, project=project_arg, task_id=tid, worktree_path=path)
        with _path_lock(path), _pending_worktree(path):
            items = worktree_mgr.list_worktrees(target_root, include_stats=False)
            match = next((w for w in items if not w.get("isMain") and os.path.normcase(str(Path(w["path"]).resolve())) == os.path.normcase(str(Path(path).resolve()))), None)
            if not match:
                return _json(400, {"ok": False, "error": f"未找到已注册的 Worktree: {path}"})
            res = board.set_task_worktree(tid, match["path"], actor=actor, note=f"已收编外部 Worktree: {match['name']}")
            return _json(200 if res.get("ok") else 400, {**res, "worktreeItem": match})

    if route.endswith("/restore"):
        ref = str(payload.get("ref") or "").strip()
        if not ref or tid <= 0:
            return _json(400, {"ok": False, "error": "restore 需要 ref 与 taskId"})
        target_root = worktree_auto.resolve_repo_root(board, project=project_arg, task_id=tid)
        r_name = f"restore-{tid}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        exp_r = str((target_root / ".agents" / "worktrees" / r_name).resolve())
        with _path_lock(exp_r), _pending_worktree(exp_r):
            res = worktree_lifecycle.restore_snapshot(target_root, ref, tid, name=r_name, branch=f"board/{r_name}")
            if res.get("ok"):
                with _pending_worktree(str(res["path"])):
                    bind = board.set_task_worktree(tid, str(res["path"]), actor=actor, note=f"已从快照恢复 Worktree: {ref}")
                    if not bind.get("ok"):
                        _safe_rollback(board, res, str(res["path"]), repo_root=target_root)
                        return _json(400, {"ok": False, "error": bind.get("error") or "恢复后绑定任务失败", "task": bind})
                mcp_fs.invalidate_worktree_cache(target_root)
        return _json(200 if res.get("ok") else 400, res)

    if route.endswith("/gc"):
        dry = bool(payload.get("dryRun", False))
        mode = str(payload.get("mode") or "safe").strip().lower()
        raw_paths = payload.get("paths")
        selected_paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else None
        all_projects = bool(payload.get("allProjects", selected_paths is None))
        include_maint = bool(payload.get("includeMaintenance", selected_paths is None))
        try:
            with _INTEGRATE_LOCK:
                active_tasks, closed_task_ids, roots = worktree_heal._collect_board_tasks_and_roots(board)
                pending_set = pending_worktree_paths()
                pending_virtual = [{"id": 0, "status": "active", "worktree": p} for p in pending_set]
                gc_tasks = active_tasks + pending_virtual
                state_dir = getattr(board, "dir", None) or (Path(board.repo_root) / ".agents")
                target_roots = roots if (all_projects and len(roots) > 1) else [Path(board.repo_root).resolve()]

                def _is_active_path(cand_path: str) -> bool:
                    return is_active_worktree_path(board, cand_path)

                agg: dict | None = None
                for r in target_roots:
                    with worktree_mgr.integrate_repo_lock(r):
                        res_r = worktree_heal.execute_smart_heal(
                            r,
                            state_dir,
                            tasks=gc_tasks,
                            closed_task_ids=closed_task_ids,
                            mode=mode,
                            selected_paths=selected_paths,
                            dry_run=dry,
                            pending_paths=pending_set,
                            include_maintenance=include_maint,
                            path_lock_fn=_path_lock,
                            is_active_path_fn=_is_active_path,
                        )
                    if not dry:
                        mcp_fs.invalidate_worktree_cache(r)
                        worktree_mgr.invalidate_list_cache(r)
                    if agg is None:
                        agg = res_r
                    else:
                        for k in ("planned", "removed", "unlocked", "prunedGhosts", "removedZombies", "archivedPatches", "snapshots", "branchesDeleted", "skipped", "errors", "deepCandidates"):
                            agg[k].extend(res_r.get(k) or ())
                        for ck, cv in (res_r.get("beforeCounts") or {}).items():
                            agg["beforeCounts"][ck] = int(agg["beforeCounts"].get(ck, 0)) + int(cv or 0)
                        for ck, cv in (res_r.get("afterCounts") or {}).items():
                            agg["afterCounts"][ck] = int(agg["afterCounts"].get(ck, 0)) + int(cv or 0)
                        agg["healthScore"] = min(int(agg.get("healthScore", 100)), int(res_r.get("healthScore", 100)))
                        agg["orphanGc"]["removed"] = agg["removed"]
                        agg["orphanGc"]["archivedPatches"] = agg["archivedPatches"]
                        agg["orphanGc"]["skipped"] = agg["skipped"]
                heal_res = agg or {"ok": True, "dryRun": dry, "removed": []}
                try:
                    heal_res["worktrees"] = board.runner.discover_worktrees(force_refresh=not dry)
                except Exception:
                    pass
            return _json(200, heal_res)
        except Exception as exc:
            logging.exception("worktrees/gc failed")
            return _json(500, {"ok": False, "error": f"智能清理执行异常: {exc}"})

    path = resolve_path()
    if not path:
        return _json(400, {"ok": False, "error": "缺少 worktree path 或未绑定 worktree 的 taskId"})
    target_root = worktree_auto.resolve_repo_root(board, project=project_arg, task_id=tid, worktree_path=path)

    if route.endswith("/sync"):
        dry_run = bool(payload.get("dryRun"))
        strat = str(payload.get("strategy") or "rebase").strip().lower()
        with _path_lock(path):
            res = worktree_lifecycle.sync_worktree(
                target_root, path, strategy=strat, dry_run=dry_run, snapshot=bool(payload.get("snapshot", True)),
            )
            if res.get("ok") and res.get("synced") and not dry_run:
                mcp_fs.invalidate_worktree_cache(target_root)
                if tid > 0:
                    board.say(tid, actor, f"已将 Worktree 同步至主干最新提交 ({res.get('strategy')})")
            elif res.get("conflict"):
                worktree_policy.ConflictMemory(getattr(board, "dir", None)).record(res.get("conflictFiles") or [])
        return _json(200 if res.get("ok") else (409 if (res.get("conflict") or res.get("dirty")) else 400), res)

    if route.endswith("/integrate"):
        dry_run = bool(payload.get("dryRun"))
        from contextlib import nullcontext
        outer_lock = nullcontext() if dry_run else worktree_mgr.integrate_repo_lock(target_root)
        with outer_lock, _path_lock(path):
            res = worktree_mgr.integrate_worktree(target_root, path,
                mode=str(payload.get("mode") or "auto"), base_ref=str(payload.get("baseRef") or ""),
                cleanup=bool(payload.get("cleanup")), dry_run=dry_run)
            if res.get("ok") and not dry_run and tid > 0:
                note = f"已集成 Worktree 改动 ({res.get('strategy') or res.get('mode') or 'auto'})" + (" 并清理 Worktree" if res.get("cleanedUp") else "")
                if res.get("cleanedUp"):
                    board.set_task_worktree(tid, "", actor=actor, note=note)
                else:
                    board.say(tid, actor, note)
            if res.get("ok"):
                mcp_fs.invalidate_worktree_cache(target_root)
            elif res.get("conflict"):
                worktree_policy.ConflictMemory(getattr(board, "dir", None)).record(res.get("conflictFiles") or [])
        return _json(200 if res.get("ok") else (409 if res.get("conflict") else 400), res)

    with _path_lock(path):
        path_norm = _norm_wt_lock_key(path)
        with _PATH_LOCKS_GUARD:
            is_pending = path_norm in _PENDING_WORKTREE_PATHS
        if is_pending:
            return _json(409, {"ok": False, "error": "Worktree 正在创建或恢复中，请稍后再试"})
        in_use, use_reason = worktree_auto.is_worktree_in_use(board, path, exclude_task_id=tid)
        if in_use:
            return _json(409, {"ok": False, "error": f"Worktree 正被 {use_reason} 使用，禁止删除"})
        allow_snap_fallback = bool(payload.get("allowSnapshotFallback", False))
        res = worktree_mgr.remove_worktree(
            target_root,
            path,
            force=bool(payload.get("force")),
            delete_branch=bool(payload.get("deleteBranch", True)),
            snapshot=bool(payload.get("snapshot", True)),
            unlock=bool(payload.get("unlock", True)),
            force_unlock=bool(payload.get("forceUnlock", False)),
            allow_snapshot_fallback=allow_snap_fallback,
            cleanup_unregistered=True,
        )
        if res.get("ok"):
            mcp_fs.invalidate_worktree_cache(target_root)
            if tid > 0:
                board.set_task_worktree(tid, "", actor=actor, note=f"已清理 Worktree: {path}")
            try:
                res["worktrees"] = board.runner.discover_worktrees()
            except Exception:
                pass
    return _json(200 if res.get("ok") else 400, res)
