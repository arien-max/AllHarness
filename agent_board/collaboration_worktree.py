"""Multi-Agent Collaboration Worktree Isolation & Lossless Review Evidence Pack.

Provides MRO Mixin (`CollaborationWorktreeMixin`) so concurrent write-capable tasks in a
Collaboration DAG automatically run inside isolated Git worktrees without colliding on
the main working tree, and collects lossless diff/violation evidence for the Reviewer.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import collaboration_mcp, collaboration_tools, worktree_mgr

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _git_capture(cwd: str | Path, args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode, proc.stdout or ""
    except Exception:
        return -1, ""


def _is_git_repo(root: Path) -> bool:
    rc, out = _git_capture(root, ["rev-parse", "--is-inside-work-tree"], timeout=5.0)
    return rc == 0 and out.strip().lower() == "true"


def _is_write_capable_task(run: dict[str, Any], task: dict[str, Any]) -> bool:
    team = run.get("team") or {}
    exp = team.get(task.get("expertId")) or {}
    if exp.get("backend") == "api":
        pol = collaboration_tools.resolve_effective_policy(exp, run.get("room"))
        return bool(pol.get("allowWrite") or pol.get("collabFullAccess"))
    perm = str(exp.get("resolvedPermission") or exp.get("permissionMode") or "read-only").lower()
    return perm in ("read-write", "bypass", "workspace-write", "danger-full-access", "full-auto")


def needs_lane_isolation(run: dict[str, Any], tasks: list[dict[str, Any]], room: dict[str, Any]) -> bool:
    bound = run.get("project")
    if not bound or not bound.get("rootPath"):
        return False
    root = Path(str(bound["rootPath"])).resolve()
    if not root.is_dir() or not _is_git_repo(root):
        return False
    if room.get("isolateWorktrees"):
        return any(_is_write_capable_task(run, t) for t in tasks)
    write_tasks = [t for t in tasks if _is_write_capable_task(run, t)]
    return len(write_tasks) >= 2


def _check_allowed_paths(changed_files: list[str], allowed_paths: list[str]) -> list[str]:
    if not allowed_paths:
        return []
    norm_allowed = [str(p).replace("\\", "/").strip().lstrip("./").rstrip("/") for p in allowed_paths if str(p).strip()]
    if not norm_allowed:
        return []
    violations: list[str] = []
    for cf in changed_files:
        ncf = str(cf).replace("\\", "/").lstrip("./")
        if not any(ncf == ap or ncf.startswith(ap + "/") for ap in norm_allowed):
            violations.append(ncf)
    return violations


def integrate_collab_lane(board: Any, store: Any, run_id: str, task_id: str) -> dict[str, Any]:
    """Integrate a completed collaboration task worktree back into the bound project root."""
    run = store.get("run", run_id)
    if not run:
        raise ValueError(f"运行记录不存在: {run_id}")
    lanes = run.get("laneWorktrees") or {}
    lane = lanes.get(task_id)
    if not isinstance(lane, dict) or not lane.get("worktreePath"):
        raise ValueError(f"任务 {task_id} 没有待合入的独立 Worktree 泳道")
    repo_root = str(lane.get("repoRoot") or (run.get("project") or {}).get("rootPath") or "")
    if not repo_root or not Path(repo_root).is_dir():
        raise ValueError("绑定仓库路径不可用")
    from . import mcp_fs, worktree_api, worktree_auto
    wt_path = str(lane["worktreePath"])
    with worktree_mgr.integrate_repo_lock(repo_root), worktree_api._path_lock(wt_path):
        res = worktree_mgr.integrate_worktree(
            repo_root,
            wt_path,
            mode="auto",
            cleanup=True,
            verify=True,
        )
    if res.get("ok"):
        lane["integrated"] = True
        lane["status"] = "integrated"
        mcp_fs.invalidate_worktree_cache(repo_root)
        worktree_auto.unregister_collab_lane_worktree(board, wt_path)
        if lane.get("boardTaskId"):
            try:
                if hasattr(board, "set_task_worktree"):
                    board.set_task_worktree(int(lane["boardTaskId"]), "", actor="collaboration")
                c_res = board.close(
                    int(lane["boardTaskId"]),
                    agent=str(lane.get("boardAgent") or ""),
                    result="done",
                    note="collab lane integrated",
                    force=True,
                )
                if isinstance(c_res, dict) and not c_res.get("ok"):
                    import logging
                    logging.warning("collab lane close failed (#%s): %s", lane["boardTaskId"], c_res.get("error"))
            except Exception as exc:
                import logging
                logging.warning("collab lane close error (#%s): %s", lane.get("boardTaskId"), exc)
        store.save("run", run)
    return res


def build_review_evidence_pack(run: dict[str, Any], max_total_chars: int = 24000) -> str:
    """Build a lossless-priority review evidence block preserving metrics, code & lane diffs."""
    parts: list[str] = []
    lane_wts = run.get("laneWorktrees") or {}
    if lane_wts:
        wt_lines = ["[Worktree 隔离泳道实测差异]"]
        for tid, info in lane_wts.items():
            if not isinstance(info, dict):
                continue
            files = info.get("changedFiles") or []
            viols = info.get("scopeViolations") or []
            diff_stat = str(info.get("diffStat") or "").strip()
            wt_lines.append(f"- 任务 {tid} ({info.get('branch') or '-'}): 改动 {len(files)} 个文件 {files[:10]}")
            if viols:
                wt_lines.append(f"  [越界告警] 超出 allowedPaths: {viols[:10]}")
            if diff_stat:
                wt_lines.append("  " + diff_stat.replace("\n", " | ")[:400])
            if info.get("diffPatch"):
                wt_lines.append(f"```diff\n{str(info['diffPatch'])[:3200]}\n```")
        parts.append("\n".join(wt_lines))
    results = run.get("results") or {}
    per_budget = max(1600, min(6000, max_total_chars // max(1, len(results))))
    for tid, val in results.items():
        txt = str(val or "").strip()
        if not txt:
            continue
        if len(txt) <= per_budget:
            parts.append(f"### 任务 {tid} 完整产出\n{txt}")
        else:
            head = txt[: int(per_budget * 0.65)]
            tail = txt[-int(per_budget * 0.30) :]
            parts.append(f"### 任务 {tid} 核心首尾证据\n{head}\n...[已省略中间 {len(txt) - len(head) - len(tail)} 字]...\n{tail}")
    joined = "\n\n".join(parts)
    return joined[:max_total_chars]


class CollaborationWorktreeMixin:
    """MRO Mixin that isolates concurrent write tasks in Collaboration DAGs into Git Worktrees."""

    def _lane_map(self) -> dict[tuple[str, str], dict[str, Any]]:
        m = getattr(self, "_collab_lane_map", None)
        if m is None:
            m = {}
            self._collab_lane_map = m
        return m

    def _lane_lock(self) -> threading.RLock:
        lk = getattr(self, "_collab_lane_lock", None)
        if lk is None:
            lk = threading.RLock()
            self._collab_lane_lock = lk
        return lk

    def _clarification_decision(self, run, output):
        decision = super()._clarification_decision(run, output)
        if decision.get("action") == "plan" and isinstance(decision.get("tasks"), list):
            try:
                from .collaboration import json_object
                raw_obj = json_object(output)
                raw_tasks = raw_obj.get("tasks") if isinstance(raw_obj.get("tasks"), list) else []
                by_id = {str(rt.get("id") or ""): rt for rt in raw_tasks if isinstance(rt, dict)}
                for t in decision["tasks"]:
                    rt = by_id.get(str(t.get("id") or ""))
                    if not rt:
                        continue
                    ap = rt.get("allowedPaths")
                    if isinstance(ap, list):
                        t["allowedPaths"] = [str(x).strip()[:240] for x in ap[:20] if str(x or "").strip()]
                    vc = str(rt.get("verifyCmd") or "").strip()[:300]
                    if vc:
                        t["verifyCmd"] = vc
            except Exception:
                pass
        return decision

    def _cli_call_once(self, run, expert, prompt, stop, started, *, step_key: str = "", policy: dict | None = None, allow_reuse: bool = True):
        if step_key.startswith("task:") or step_key.startswith("repair:"):
            parts = step_key.split(":")
            tid = parts[-1] if parts[0] == "repair" or len(parts) == 2 else parts[1]
            with self._lane_lock():
                lane = self._lane_map().get((str(run.get("id") or ""), tid))
            if lane and lane.get("worktreePath") and Path(lane["worktreePath"]).is_dir():
                run_view = dict(run)
                proj_copy = dict(run.get("project") or {})
                proj_copy["rootPath"] = lane["worktreePath"]
                run_view["project"] = proj_copy
                try:
                    return super()._cli_call_once(
                        run_view, expert, prompt, stop, started,
                        step_key=step_key, policy=policy, allow_reuse=allow_reuse,
                    )
                finally:
                    with self.lock:
                        for k in ("_warmCliChats", "_tempMcpConfigs"):
                            if k in run_view:
                                run[k] = run_view[k]
        return super()._cli_call_once(
            run, expert, prompt, stop, started,
            step_key=step_key, policy=policy, allow_reuse=allow_reuse,
        )

    def _execute_task_dag(self, run: dict, base: str, ctx_full: str, team_roster_brief: str, stop, started: float) -> None:
        tasks = [t for t in (run.get("tasks") or []) if t.get("id") not in (run.get("results") or {})]
        room = run.get("room") or {}
        allocated: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if tasks and needs_lane_isolation(run, tasks, room):
            repo_root = Path(str((run.get("project") or {}).get("rootPath"))).resolve()
            run_slug = _SAFE_SLUG_RE.sub("-", str(run.get("id") or "run"))[-10:]
            from . import worktree_api, worktree_auto
            for t in tasks:
                if not _is_write_capable_task(run, t):
                    continue
                tid = str(t.get("id") or "t")
                t_slug = _SAFE_SLUG_RE.sub("-", tid)[:16] or "task"
                wt_name = f"collab-{run_slug}-{t_slug}"
                board_tid = 0
                board_agent = f"collab:{t.get('expertId') or 'worker'}"
                try:
                    if hasattr(self.board, "claim"):
                        cl = self.board.claim(
                            agent=board_agent,
                            title=f"[协作泳道] {tid}: {str(t.get('instruction') or '')[:60]}",
                            scope=t.get("allowedPaths") or [str(repo_root.name)],
                            project=str((run.get("project") or {}).get("key") or getattr(self.board, "default_project", "") or "default"),
                            intent="edit",
                            ttl_min=60,
                        )
                        board_tid = int((cl.get("task") or {}).get("id") or 0)
                except Exception:
                    board_tid = 0
                exp_wt = str((repo_root / ".agents" / "worktrees" / wt_name).resolve())
                with worktree_api._pending_worktree(exp_wt):
                    wt_res = worktree_mgr.ensure_worktree(
                        repo_root,
                        board_tid or f"{run_slug}-{t_slug}",
                        name=wt_name,
                        branch=f"collab/{run_slug}/{t_slug}",
                        run_setup=False,
                    )
                if wt_res.get("ok") and wt_res.get("path"):
                    wt_p_str = str(wt_res["path"])
                    if board_tid > 0 and hasattr(self.board, "set_task_worktree"):
                        try:
                            self.board.set_task_worktree(
                                board_tid, wt_p_str, actor="collaboration",
                                note=f"协作泳道隔离 Worktree ({wt_res.get('branch')})",
                            )
                        except Exception:
                            pass
                    worktree_auto.register_collab_lane_worktree(self.board, wt_p_str)
                    lane_info = {
                        "taskId": tid,
                        "repoRoot": str(repo_root),
                        "worktreePath": wt_p_str,
                        "branch": str(wt_res.get("branch") or ""),
                        "boardTaskId": board_tid,
                        "boardAgent": board_agent,
                        "allowedPaths": list(t.get("allowedPaths") or []),
                    }
                    with self._lane_lock():
                        self._lane_map()[(str(run.get("id") or ""), tid)] = lane_info
                    allocated.append((t, lane_info))
        try:
            super()._execute_task_dag(run, base, ctx_full, team_roster_brief, stop, started)
        finally:
            if allocated:
                from . import worktree_auto
                lane_records = run.setdefault("laneWorktrees", {})
                for t_obj, lane_info in allocated:
                    tid = lane_info["taskId"]
                    wt_path = lane_info["worktreePath"]
                    repo_root = lane_info["repoRoot"]
                    with self._lane_lock():
                        self._lane_map().pop((str(run.get("id") or ""), tid), None)
                    _, status_out = _git_capture(wt_path, ["status", "--porcelain"], timeout=8.0)
                    dirty_files = [ln[3:].strip().replace("\\", "/") for ln in status_out.splitlines() if len(ln) > 3]
                    diff_info = worktree_mgr.diff_worktree(repo_root, wt_path) if Path(wt_path).is_dir() else {"ok": False}
                    diff_files = [str(f.get("path") or "").replace("\\", "/") for f in (diff_info.get("files") or ()) if f.get("path")]
                    changed = list(dict.fromkeys(dirty_files + diff_files))
                    commit_cnt = int(diff_info.get("commitCount") or 0) if diff_info.get("ok") else 0
                    if not changed and commit_cnt == 0:
                        worktree_auto.unregister_collab_lane_worktree(self.board, wt_path)
                        try:
                            worktree_mgr.remove_worktree(repo_root, wt_path, force=True, delete_branch=True)
                        except Exception:
                            pass
                        if lane_info.get("boardTaskId"):
                            try:
                                if hasattr(self.board, "set_task_worktree"):
                                    self.board.set_task_worktree(int(lane_info["boardTaskId"]), "", actor="collaboration")
                                c_res = self.board.close(
                                    int(lane_info["boardTaskId"]),
                                    agent=str(lane_info.get("boardAgent") or ""),
                                    result="done",
                                    note="no file changes",
                                    force=True,
                                )
                                if isinstance(c_res, dict) and not c_res.get("ok"):
                                    import logging
                                    logging.warning("collab noop close failed (#%s): %s", lane_info["boardTaskId"], c_res.get("error"))
                            except Exception as exc:
                                import logging
                                logging.warning("collab noop close error (#%s): %s", lane_info.get("boardTaskId"), exc)
                    else:
                        diff_stat = str(diff_info.get("statText") or "")
                        diff_patch = str(diff_info.get("patchPreview") or "")
                        if not diff_stat:
                            _, diff_stat = _git_capture(wt_path, ["diff", "--stat"], timeout=8.0)
                        if not diff_patch:
                            _, diff_patch = _git_capture(wt_path, ["diff"], timeout=8.0)
                        viols = _check_allowed_paths(changed, lane_info.get("allowedPaths") or [])
                        lane_records[tid] = {
                            "taskId": tid,
                            "repoRoot": repo_root,
                            "worktreePath": wt_path,
                            "branch": lane_info["branch"],
                            "boardTaskId": lane_info["boardTaskId"],
                            "boardAgent": lane_info.get("boardAgent") or "",
                            "changedFiles": changed[:50],
                            "commitCount": commit_cnt,
                            "commits": list(diff_info.get("commits") or ())[:20],
                            "scopeViolations": viols[:20],
                            "diffStat": diff_stat[:1000],
                            "diffPatch": diff_patch[:16000],
                            "status": "ready_to_integrate",
                            "integrated": False,
                        }
                try:
                    self._save(run)
                except Exception:
                    pass

    # ── MCP 服务器管理 / 网关全量 Skills / 一键最大化权限 ───────────────────────

    def list_mcp_servers(self):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        return {"servers": reg.list_servers(include_builtin=True, include_secrets=False)}

    def save_mcp_server(self, payload):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        saved = reg.save_server(payload or {})
        self._invalidate_meta_caches(cap=True)
        return {"server": saved, "servers": reg.list_servers(include_builtin=True, include_secrets=False)}

    def delete_mcp_server(self, payload):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        sid = str((payload or {}).get("id") or (payload or {}).get("serverId") or "").strip()
        res = reg.delete_server(sid)
        self._invalidate_meta_caches(cap=True)
        return res

    def test_mcp_server(self, payload):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        sid = str((payload or {}).get("id") or (payload or {}).get("serverId") or "").strip()
        return reg.probe_server(sid, force=bool((payload or {}).get("force", True)))

    def discover_mcp_servers(self, room_id=""):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        extra_roots = []
        if room_id:
            room = self.store.get("room", str(room_id))
            if room and room.get("projectId"):
                info = self._bound_project_info(room.get("projectId"))
                if info and info.get("available") and info.get("rootPath"):
                    extra_roots.append(Path(info["rootPath"]))
        repo_root = getattr(self.board, "repo_root", None)
        items = reg.discover_local_configs(repo_root=Path(repo_root) if repo_root else None, extra_roots=extra_roots)
        return {"discovered": items, "servers": reg.list_servers(include_builtin=True, include_secrets=False)}

    def import_mcp_servers(self, payload):
        reg = collaboration_mcp.get_mcp_registry(self.board)
        res = reg.import_servers(payload or {})
        self._invalidate_meta_caches(cap=True)
        return res

    def list_gateway_skills(self, q="", harness="", origin="", shared_only=False, refresh=False, limit=200):
        return collaboration_tools.list_all_gateway_skills(
            self.board,
            q=q,
            harness=harness,
            origin=origin,
            shared_only=shared_only,
            refresh=refresh,
            limit=limit,
        )

    def get_gateway_skill_detail(self, skill_id):
        det = collaboration_tools.get_gateway_skill(self.board, str(skill_id or ""))
        if not det:
            raise ValueError("未找到指定的网关 Skill")
        return det

    def maximize_permissions(self, payload=None):
        """一键将指定群聊或全部专家拉满最大权限（Bypass + 全 MCP + 网关全部 Skills + Shell/Python + 免审批）。"""
        from .collaboration import resolve_permission

        payload = payload if isinstance(payload, dict) else {}
        room_id = str(payload.get("roomId") or "").strip()
        raw_eids = payload.get("expertIds") if isinstance(payload.get("expertIds"), list) else []
        apply_all = bool(payload.get("all", False)) or (not room_id and not raw_eids)

        max_mcp = collaboration_tools.default_mcp_config()
        max_skills = collaboration_tools.default_skills_config()
        max_tp = collaboration_tools.default_tool_policy(auto_approve=True)

        updated_experts = []
        updated_rooms = []
        with self.lock:
            target_eids = set(str(x) for x in raw_eids if str(x or "").strip())
            rooms_to_update = []
            if room_id:
                r = self.store.get("room", room_id)
                if not r:
                    raise ValueError("群聊不存在")
                rooms_to_update.append(r)
                for mid in (r.get("members") or []):
                    target_eids.add(str(mid))
            elif apply_all:
                rooms_to_update = [r for r in self.store.list("room") if not r.get("archived")]
                for e in self.store.list("expert"):
                    if not e.get("archived") and e.get("enabled", True) is not False:
                        target_eids.add(str(e["id"]))

            for eid in sorted(target_eids):
                exp = self.store.get("expert", eid)
                if not exp or exp.get("archived"):
                    continue
                next_perm = "bypass"
                resolved_perm = exp.get("resolvedPermission") or ""
                if exp.get("backend") != "api":
                    item = self._harness_item(exp.get("harness"))
                    if item:
                        try:
                            resolved_perm = resolve_permission(item, "bypass")
                        except ValueError:
                            try:
                                next_perm = "read-write"
                                resolved_perm = resolve_permission(item, "read-write")
                            except ValueError:
                                next_perm = str(exp.get("permissionMode") or "default")
                patched = dict(
                    exp,
                    createdAt=float(exp.get("createdAt") or exp.get("updatedAt") or time.time()),
                    permissionMode=next_perm,
                    resolvedPermission=resolved_perm,
                    mcpConfig=dict(max_mcp),
                    skillsConfig=dict(max_skills),
                    toolPolicy=dict(max_tp),
                )
                saved_exp = self.store.save("expert", patched, exp.get("version", 0))
                updated_experts.append(saved_exp)

            for r in rooms_to_update:
                patched_r = dict(
                    r,
                    mcpConfig=dict(max_mcp),
                    skillsConfig=dict(max_skills),
                    toolPolicy=dict(max_tp),
                )
                saved_r = self.store.save("room", patched_r, r.get("version", 0))
                updated_rooms.append(saved_r)

        return {
            "updatedExperts": len(updated_experts),
            "updatedRooms": len(updated_rooms),
            "experts": updated_experts,
            "rooms": updated_rooms,
        }
