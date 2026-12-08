"""Autonomous Multi-Agent Coordination Engine (Hybrid Push+Pull DAG, Self-Healing & Gates).

Zero third-party dependencies (Python 3.11+ stdlib only).
Coordinates heterogeneous Mesh workers and pull-mode connected agents over a
persistent SQLite WAL DAG with:
- Scope conflict detection & automatic Git worktree isolation / 3-way integration
- Circuit-breaker & capability-aware harness routing (with distinct reviewer selection)
- Closed-loop ``gateway_verified`` command verification, bounded auto-rework, and stagnation detection
- ``runtime_requests`` decision-gate escalation without blocking sibling DAG branches
- Secret-redacted shared Blackboard memory and zero-polling Condition wakeups
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from . import (
    agent_mesh,
    autonomy_store,
    circuit_breaker,
    evidence_ledger,
    runtime_requests,
    worktree_mgr,
)

_VERDICT_JSON_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_VERDICT_LINE_RE = re.compile(r"(?im)^VERDICT\s*[:=]\s*(APPROVE|REQUEST_CHANGES|ESCALATE)\b")


class _MissionStoppedDuringSettlement(RuntimeError):
    """Internal signal when a mission stops/pauses mid-settlement."""


def _jdump(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def _available_harnesses(board: Any) -> list[str]:
    try:
        hub = getattr(board, "hub", None)
        if hub is not None and hasattr(hub, "snapshot"):
            snap = hub.snapshot() or {}
            items = snap.get("harnesses") or snap.get("clients") or []
            out = [
                str(h.get("id") or h.get("harness") or "").strip().lower()
                for h in items
                if isinstance(h, dict) and (h.get("installed") or h.get("available") or h.get("ready"))
            ]
            out = [x for x in out if x]
            if out:
                return out
    except Exception:
        pass
    try:
        from . import harness_matrix
        if hasattr(harness_matrix, "FIRST_CLASS_HARNESSES"):
            return list(harness_matrix.FIRST_CLASS_HARNESSES)
    except Exception:
        pass
    return ["claude-code", "codex", "opencode"]


def select_node_harness(
    board: Any,
    node: dict[str, Any],
    *,
    auto_fallback: bool = True,
    exclude_harnesses: tuple[str, ...] | set[str] = (),
) -> str:
    """Choose the best healthy harness for a node, honoring breaker state and heterogeneity."""
    breaker = circuit_breaker.GLOBAL_BREAKER
    avail = _available_harnesses(board)
    excluded = {str(x).strip().lower() for x in exclude_harnesses if str(x or "").strip()}
    requested = str(node.get("harness") or "auto").strip().lower()

    if requested and requested != "auto":
        allowed, _ = breaker.allow_request(f"harness:{requested}")
        if allowed:
            return requested
        if auto_fallback:
            fb = circuit_breaker.select_fallback_harness(requested, [h for h in avail if h not in excluded], breaker=breaker)
            if fb:
                return fb
        return requested

    preferred_order = ("claude-code", "codex", "opencode", "devin", "gemini-cli", "codebuddy", "deepseek-harness")
    candidates = [h for h in preferred_order if h in avail] + [h for h in avail if h not in preferred_order]
    for cand in candidates:
        if cand in excluded:
            continue
        allowed, _ = breaker.allow_request(f"harness:{cand}")
        if allowed:
            return cand
    for cand in candidates:
        if cand in excluded:
            continue
        return cand
    return candidates[0] if candidates else "codex"


def parse_review_verdict(text: str) -> tuple[str, list[str]]:
    """Extract structured verdict (APPROVE | REQUEST_CHANGES | ESCALATE) and findings."""
    raw = str(text or "").strip()
    if not raw:
        return "ESCALATE", ["reviewer produced empty output"]
    for m in _VERDICT_JSON_RE.finditer(raw):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and obj.get("verdict"):
                v = str(obj["verdict"]).strip().upper()
                if v in ("APPROVE", "REQUEST_CHANGES", "ESCALATE"):
                    raw_f = obj.get("findings") or []
                    findings = [str(x).strip()[:300] for x in raw_f if str(x or "").strip()][:15] if isinstance(raw_f, list) else []
                    return v, findings
        except Exception:
            pass
    m_line = _VERDICT_LINE_RE.search(raw)
    if m_line:
        v = m_line.group(1).upper()
        lines = [ln.strip("-* \t") for ln in raw.splitlines() if ln.strip().startswith(("-", "*"))]
        return v, [ln[:300] for ln in lines[:10]]
    return "ESCALATE", [f"missing structured review verdict: {raw[:240]}"]


def compile_node_prompt(
    storage: Any,
    mission: dict[str, Any],
    node: dict[str, Any],
    all_nodes: list[dict[str, Any]],
    board: Any = None,
) -> str:
    """Compile a compact, secret-redacted prompt with upstream outputs and Blackboard context."""
    by_key = {n["key"]: n for n in all_nodes}
    parts: list[str] = [
        f"[Autonomous Mission] {mission.get('title') or mission.get('id')}",
        f"Goal: {autonomy_store.redact_secrets(str(mission.get('goal') or ''))[:1500]}",
        f"Node: {node['key']} (role={node['role']}, attempt={int(node.get('attempt') or 0)}, reworkRound={int(node.get('reworkRound') or 0)})",
    ]
    if node.get("scope"):
        parts.append(f"Allowed Scope: {', '.join(node['scope'])}")
    if node.get("verifyCmds"):
        parts.append(f"Verification Commands: {'; '.join(node['verifyCmds'])}")
    parts.append(f"Task Spec:\n{autonomy_store.redact_secrets(str(node.get('spec') or ''))[:4000]}")

    deps = node.get("dependsOn") or []
    dep_lines: list[str] = []
    for dk in deps:
        dn = by_key.get(dk)
        if dn and dn.get("outputSummary"):
            dep_lines.append(f"- {dk} ({dn['status']}): {autonomy_store.redact_secrets(dn['outputSummary'])[:500]}")
    if dep_lines:
        parts.append("Upstream Dependencies:\n" + "\n".join(dep_lines[:8]))

    bb = autonomy_store.query_blackboard(storage, mission["id"], limit=12)
    if bb:
        bb_lines = [
            f"- [{b['entryType']}] {b['nodeKey'] or b['author']} · {b['topic']}: {b['body'][:320]}"
            for b in reversed(bb)
        ]
        parts.append("Shared Blackboard (recent):\n" + "\n".join(bb_lines))

    if node.get("error"):
        parts.append(f"Previous Failure / Rework Context:\n{autonomy_store.redact_secrets(str(node['error']))[:1000]}")

    if board is not None:
        try:
            from . import extensions, kb_curator
            if extensions.is_enabled("kb"):
                kb_blk = kb_curator.render_prompt_kb_block(board, str(mission.get("project") or "_global"), objective=f"{mission.get('title') or ''} {node.get('spec') or ''}", max_tokens=200)
                if kb_blk:
                    parts.append("Project Knowledge Base (L0):\n" + kb_blk)
        except Exception:
            pass

    if node["role"] == "review":
        parts.append(
            "Review Output Contract: End your response with `VERDICT: APPROVE` or `VERDICT: REQUEST_CHANGES` or `VERDICT: ESCALATE`, "
            "or include a ```json {\"verdict\": \"...\", \"findings\": [...]} ``` block."
        )

    compiled = "\n\n".join(parts)
    return compiled[:12000]


class AutonomyEngine:
    """Event-driven hybrid Push+Pull DAG coordinator."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.storage = board.storage
        autonomy_store.ensure_schema(self.storage)
        self._cond = threading.Condition()
        self._stop_event = threading.Event()
        self._active_watchers: dict[str, threading.Thread] = {}
        self._watchers_lock = threading.Lock()
        self._dispatch_locks: dict[str, threading.RLock] = {}
        self._dispatch_locks_guard = threading.Lock()
        self._claim_backoff: dict[str, float] = {}
        self._scheduler_thread: threading.Thread | None = None
        self._start_scheduler()

    def _mission_dispatch_lock(self, mission_id: str) -> threading.RLock:
        mid = str(mission_id)
        with self._dispatch_locks_guard:
            lk = self._dispatch_locks.get(mid)
            if lk is None:
                lk = threading.RLock()
                self._dispatch_locks[mid] = lk
            return lk

    def _confirm_node_dispatches_stopped(
        self,
        mesh: Any,
        mid: str,
        node: dict[str, Any],
        *,
        actor: str,
        reason: str,
    ) -> bool:
        cand_ids: list[str] = []
        if node.get("dispatchId"):
            cand_ids.append(str(node["dispatchId"]))
        all_ok = True
        try:
            for d in mesh.find_dispatches_by_operation_prefix(f"autonomy:{mid}:{node['key']}:"):
                did_item = str(d.get("id") or "")
                if did_item and did_item not in cand_ids:
                    cand_ids.append(did_item)
        except Exception:
            all_ok = False
        for cand_did in cand_ids:
            try:
                res = mesh.confirm_stopped(cand_did, actor=actor, reason=reason)
                if not (res and res.get("stopped")):
                    all_ok = False
            except Exception:
                all_ok = False
        return all_ok

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _publish(self, event_type: str, mission_id: str, payload: dict[str, Any]) -> None:
        bus = getattr(self.board, "stream_bus", None)
        if bus is not None:
            try:
                bus.publish(event_type, f"autonomy:{mission_id}", {"missionId": mission_id, **payload})
            except Exception:
                pass
        self._wake()

    def _start_scheduler(self) -> None:
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            return
        t = threading.Thread(target=self._scheduler_loop, name="autonomy-scheduler", daemon=True)
        self._scheduler_thread = t
        t.start()

    def shutdown(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._wake()
        t = self._scheduler_thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=timeout)
        with self._watchers_lock:
            watchers = list(self._active_watchers.values())
        for wt in watchers:
            if wt.is_alive() and threading.current_thread() is not wt:
                wt.join(timeout=0.5)

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                has_active = self._schedule_tick()
            except Exception:
                has_active = False
            with self._cond:
                if self._stop_event.is_set():
                    break
                if has_active:
                    self._cond.wait(timeout=1.5)
                else:
                    self._cond.wait(timeout=30.0)

    def _schedule_tick(self) -> bool:
        now = time.time()
        reclaimed = autonomy_store.reclaim_expired_leases(self.storage, now=now)
        for item in reclaimed:
            autonomy_store.append_event(
                self.storage,
                mission_id=item["missionId"],
                node_key=item["nodeKey"],
                event_type="lease_reclaimed",
                detail=item,
            )
            self._publish("autonomy.node_updated", item["missionId"], item)

        has_any = False
        last_created_at: float | None = None
        last_id = ""
        while True:
            batch = autonomy_store.list_missions(
                self.storage,
                status="running",
                limit=100,
                stable_order=True,
                after_created_at=last_created_at,
                after_id=last_id,
            )
            if not batch:
                break
            has_any = True
            for m in batch:
                try:
                    self._tick_mission(m, now)
                except Exception:
                    pass
            last_created_at = float(batch[-1]["createdAt"])
            last_id = str(batch[-1]["id"])
            if len(batch) < 100:
                break
        return has_any

    def _tick_mission(self, mission: dict[str, Any], now: float) -> None:
        mid = mission["id"]
        budget = mission.get("budget") or {}
        timeout_sec = float(budget.get("missionTimeoutSec") or 3600)
        started_at = float(mission.get("startedAt") or mission.get("createdAt") or now)
        if now - started_at > timeout_sec:
            with self._mission_dispatch_lock(mid):
                autonomy_store.transition_mission(
                    self.storage, mid, status="failed", error="mission timeout budget exceeded", bump_generation=True
                )
                mesh = agent_mesh.mesh_manager(self.board)
                for n in autonomy_store.list_nodes(self.storage, mid):
                    stop_ok = self._confirm_node_dispatches_stopped(
                        mesh, mid, n, actor="autonomy", reason="mission timeout"
                    )
                    if n["status"] not in autonomy_store.TERMINAL_NODE_STATUSES:
                        try:
                            autonomy_store.update_node(
                                self.storage, n["id"], status="cancelled",
                                fence_token=int(n.get("fenceToken") or 0) + 1,
                                error="mission timeout" if stop_ok else "mission timeout (worker stop unconfirmed; resources retained)",
                            )
                        except Exception:
                            pass
                    if stop_ok:
                        self._release_board_task(int(n.get("boardTaskId") or 0), status_note="mission timeout")
                        self._cleanup_node_gate_and_worktree(n, actor="autonomy", reason="mission timeout")
                        if int(n.get("boardTaskId") or 0) > 0:
                            try:
                                autonomy_store.update_node(self.storage, n["id"], board_task_id=0)
                            except Exception:
                                pass
                    else:
                        autonomy_store.append_event(
                            self.storage, mission_id=mid, node_key=n["key"],
                            event_type="worker_stop_unconfirmed", actor="autonomy",
                            detail={"dispatchId": n.get("dispatchId") or "", "reason": "mission timeout"},
                        )
                autonomy_store.append_event(
                    self.storage, mission_id=mid, event_type="mission_timeout", detail={"timeoutSec": timeout_sec}
                )
                try:
                    for rq in runtime_requests.list_requests(self.storage, status="pending"):
                        if (rq.get("payload") or {}).get("missionId") == mid:
                            runtime_requests.respond_request(
                                self.storage, rq["id"], {"decision": "cancelled", "note": "mission timeout sweep"},
                                responder="autonomy", status="cancelled", bus=getattr(self.board, "stream_bus", None),
                            )
                except Exception:
                    pass
            self._publish("autonomy.mission_done", mid, {"status": "failed", "reason": "timeout"})
            return

        nodes = autonomy_store.list_nodes(self.storage, mid)
        by_key = {n["key"]: n for n in nodes}

        # 1. Promote pending -> ready or cascade cancel if upstream failed/cancelled
        changed = False
        for n in nodes:
            if n["status"] != "pending":
                continue
            deps = [by_key.get(dk) for dk in (n.get("dependsOn") or [])]
            if any(d and d["status"] in ("failed", "cancelled") for d in deps):
                autonomy_store.update_node(
                    self.storage, n["id"], status="cancelled",
                    fence_token=int(n.get("fenceToken") or 0) + 1,
                    error="upstream dependency failed or cancelled",
                )
                changed = True
                continue
            if all(d and d["status"] in ("completed", "skipped") for d in deps):
                autonomy_store.update_node(self.storage, n["id"], status="ready")
                changed = True

        if changed:
            nodes = autonomy_store.list_nodes(self.storage, mid)

        # 2. Check mission completion
        if nodes and all(n["status"] in autonomy_store.TERMINAL_NODE_STATUSES for n in nodes):
            failed_nodes = [n for n in nodes if n["status"] == "failed"]
            final_st = "failed" if failed_nodes else "completed"
            err = f"{len(failed_nodes)} node(s) failed: {', '.join(x['key'] for x in failed_nodes[:5])}" if failed_nodes else ""
            summary = "; ".join(
                f"{n['key']}={n['status']}" for n in nodes[:12]
            )
            autonomy_store.transition_mission(self.storage, mid, status=final_st, summary=summary, error=err)
            autonomy_store.append_event(
                self.storage, mission_id=mid, event_type=f"mission_{final_st}", detail={"summary": summary}
            )
            if final_st == "completed":
                try:
                    from . import extensions, kb_curator
                    if extensions.is_enabled("kb"):
                        kb_curator.ingest_autonomy_mission(self.board, mission, nodes, autonomy_store.query_blackboard(self.storage, mid, limit=30))
                except Exception:
                    pass
            self._publish("autonomy.mission_done", mid, {"status": final_st, "summary": summary})
            return

        # 3. Dispatch ready push nodes within concurrency & dispatch budgets
        max_parallel = int(budget.get("maxParallel") or 4)
        max_total = int(budget.get("maxTotalDispatches") or 24)
        metrics = dict(mission.get("metrics") or {})
        total_dispatches = int(metrics.get("totalDispatches") or 0)

        active_nodes = [n for n in nodes if n["status"] in autonomy_store.ACTIVE_NODE_STATUSES]
        for an in active_nodes:
            if an["status"] == "running" and an.get("dispatchId"):
                wkey = f"{an['id']}:{int(an.get('fenceToken') or 0)}"
                with self._watchers_lock:
                    existing_wt = self._active_watchers.get(wkey)
                    alive = bool(existing_wt and existing_wt.is_alive())
                if not alive:
                    self._start_push_watcher(
                        mission,
                        node_id=an["id"],
                        node_key=an["key"],
                        dispatch_id=str(an["dispatchId"]),
                        fence_token=int(an.get("fenceToken") or 0),
                        actor=str(an.get("assignedAgent") or an.get("harness") or "codex"),
                        board_task_id=int(an.get("boardTaskId") or 0),
                    )
        ready_nodes = [n for n in nodes if n["status"] == "ready"]
        if total_dispatches >= max_total and not active_nodes and ready_nodes:
            autonomy_store.transition_mission(
                self.storage, mid, status="failed", error="maxTotalDispatches budget exhausted", bump_generation=True
            )
            for rn in ready_nodes:
                try:
                    autonomy_store.update_node(
                        self.storage, rn["id"], status="cancelled",
                        fence_token=int(rn.get("fenceToken") or 0) + 1,
                        error="maxTotalDispatches budget exhausted",
                    )
                except Exception:
                    pass
            self._publish("autonomy.mission_done", mid, {"status": "failed", "reason": "budget_exhausted"})
            return

        slots = max_parallel - len(active_nodes)
        if slots <= 0:
            return

        ready_push = [
            n for n in ready_nodes
            if n["dispatchMode"] in ("push", "auto")
        ]
        ready_push.sort(key=lambda x: (-int(x.get("priority") or 0), float(x.get("createdAt") or 0.0)))

        for cand in ready_push:
            if slots <= 0:
                break
            if total_dispatches >= max_total:
                if not active_nodes:
                    autonomy_store.transition_mission(
                        self.storage, mid, status="failed", error="maxTotalDispatches budget exhausted"
                    )
                    self._publish("autonomy.mission_done", mid, {"status": "failed", "reason": "budget_exhausted"})
                return

            if not self._can_schedule_node(cand, active_nodes, project=mission.get("project") or "default"):
                continue

            if self._launch_push_node(mission, cand, nodes):
                total_dispatches += 1
                active_nodes.append(cand)
                slots -= 1

    def _can_schedule_node(self, cand: dict[str, Any], active_nodes: list[dict[str, Any]], *, project: str = "default") -> bool:
        if time.monotonic() < self._claim_backoff.get(cand["id"], 0.0):
            return False
        scope = cand.get("scope") or []
        overlaps_sibling = any(autonomy_store.scopes_overlap(scope, act.get("scope") or []) for act in active_nodes)
        if overlaps_sibling and cand.get("isolation") == "shared":
            return False
        if scope and cand.get("isolation") == "shared":
            try:
                chk = self.board.check(agent="autonomy", scope=scope, project=project)
                if chk.get("level") == "block" or any(c.get("kind") == "lock" for c in (chk.get("conflicts") or [])):
                    return False
            except Exception:
                return False
        return True

    def _allocate_board_and_worktree(
        self,
        mission: dict[str, Any],
        node: dict[str, Any],
        active_nodes: list[dict[str, Any]],
        *,
        agent_name: str,
    ) -> tuple[int, str, str]:
        """Claim a Board task for visibility and create isolated worktree when needed."""
        scope = node.get("scope") or []
        project = str(mission.get("project") or "default")
        overlaps = any(autonomy_store.scopes_overlap(scope, act.get("scope") or []) for act in active_nodes)
        if not overlaps and scope:
            try:
                chk = self.board.check(agent=agent_name, scope=scope, project=project)
                if chk.get("level") == "block" or any(c.get("kind") == "lock" for c in (chk.get("conflicts") or [])):
                    overlaps = True
            except Exception:
                overlaps = True

        iso = str(node.get("isolation") or "auto").lower()
        wt_path = str(node.get("worktreePath") or "")
        if wt_path and not Path(wt_path).is_dir():
            wt_path = ""
        if iso == "shared" and not wt_path and overlaps:
            raise RuntimeError("board claim rejected (shared scope blocked by active conflict)")
        use_worktree = iso == "worktree"
        if iso == "auto":
            from . import worktree_policy
            dec = worktree_policy.decide_isolation(
                repo_root=self.board.repo_root,
                task={"id": 0, "scope": scope},
                active_tasks=active_nodes,
                purpose="fanout",
                known_overlap=overlaps,
            )
            if dec["mode"] == "serialize":
                reason0 = (dec.get("reasons") or ["hotspot_contention"])[0]
                raise RuntimeError(f"board claim rejected (serialize: {reason0})")
            use_worktree = dec["mode"] == "worktree"

        task_id = int(node.get("boardTaskId") or 0)
        newly_claimed = False
        if task_id <= 0:
            claim_res = self.board.claim(
                agent=agent_name,
                title=f"[Autonomy:{mission['id']}] {node['title']}",
                scope=scope or ["."],
                project=project,
                force=bool(use_worktree),
            )
            if not claim_res.get("ok") or claim_res.get("decision") in ("locked", "queued", "blocked"):
                raise RuntimeError(f"board claim rejected ({claim_res.get('decision') or claim_res.get('error')})")
            task_obj = claim_res.get("task") or {}
            task_id = int(task_obj.get("id") or 0)
            if task_id <= 0:
                raise RuntimeError("board claim did not return a valid task id")
            newly_claimed = True

        if use_worktree and not wt_path:
            from . import worktree_api, worktree_auto
            wt_repo = worktree_auto.resolve_repo_root(self.board, project=project, task_id=task_id)
            wt_name = f"auto-{mission['id']}-{node['key']}-t{task_id}"
            exp_wt = str((wt_repo / ".agents" / "worktrees" / wt_name).resolve())
            try:
                with worktree_api._pending_worktree(exp_wt):
                    wt_res = worktree_mgr.ensure_worktree(wt_repo, task_id, name=wt_name)
                    if not wt_res.get("ok") or not wt_res.get("path"):
                        raise RuntimeError(str(wt_res.get("error") or "worktree 创建失败，拒绝降级到共享目录"))
                    wt_path = str(wt_res["path"])
                    if hasattr(self.board, "set_task_worktree"):
                        self.board.set_task_worktree(
                            task_id, wt_path, actor=agent_name,
                            note=f"Autonomy 自动隔离 Worktree ({wt_res.get('branch')})",
                        )
            except Exception:
                if newly_claimed:
                    self._release_board_task(task_id, status_note="worktree creation failed")
                raise
        cwd = wt_path if wt_path else str(self.board.repo_root)
        return task_id, wt_path, cwd

    def _release_board_task(self, task_id: int, *, status_note: str) -> None:
        if int(task_id or 0) <= 0:
            return
        try:
            self.board.close(int(task_id), note=status_note[:200], force=True)
        except Exception:
            pass

    def _cleanup_node_gate_and_worktree(
        self,
        node: dict[str, Any],
        *,
        actor: str,
        reason: str,
        force_worktree: bool = False,
    ) -> None:
        gid = str(node.get("gateRequestId") or "")
        gate_closed = False
        if gid:
            try:
                r_res = runtime_requests.respond_request(
                    self.storage, gid, {"decision": "cancelled", "note": reason},
                    responder=actor, status="cancelled", bus=getattr(self.board, "stream_bus", None),
                )
                gate_closed = bool((r_res or {}).get("ok")) or (r_res or {}).get("code") in ("already_settled", "not_found")
            except Exception:
                gate_closed = False
        wt_path = str(node.get("worktreePath") or "")
        removed = False
        if wt_path:
            existed_before = Path(wt_path).exists()
            try:
                from . import worktree_auto
                wt_repo = worktree_auto.resolve_repo_root(
                    self.board, worktree_path=wt_path, task_id=int(node.get("boardTaskId") or 0),
                )
                rm_res = worktree_mgr.remove_worktree(wt_repo, wt_path, force=bool(force_worktree))
                if isinstance(rm_res, dict) and "ok" in rm_res:
                    removed = bool(rm_res.get("ok"))
                else:
                    removed = bool(rm_res) or (existed_before and not Path(wt_path).exists())
                if removed and int(node.get("boardTaskId") or 0) > 0 and hasattr(self.board, "set_task_worktree"):
                    self.board.set_task_worktree(int(node["boardTaskId"]), "", actor=actor)
            except Exception:
                removed = existed_before and not Path(wt_path).exists()
        upd_fields: dict[str, Any] = {}
        if gate_closed:
            upd_fields["gate_request_id"] = ""
        if removed:
            upd_fields["worktree_path"] = ""
        if upd_fields:
            try:
                autonomy_store.update_node(self.storage, node["id"], **upd_fields)
            except Exception:
                pass

    def _launch_push_node(
        self,
        mission: dict[str, Any],
        node: dict[str, Any],
        all_nodes: list[dict[str, Any]],
    ) -> bool:
        mid = mission["id"]
        nid = node["id"]
        nkey = node["key"]
        policy = mission.get("policy") or {}
        auto_fallback = bool(policy.get("autoFallback", True))

        exclude: set[str] = set()
        if node["role"] == "review":
            for dk in node.get("dependsOn") or []:
                dep = next((x for x in all_nodes if x["key"] == dk), None)
                if dep and dep.get("assignedAgent"):
                    exclude.add(str(dep["assignedAgent"]).split(":", 1)[0].lower())

        chosen_harness = select_node_harness(
            self.board, node, auto_fallback=auto_fallback, exclude_harnesses=exclude
        )
        claimed_node = autonomy_store.claim_push_node_atomic(
            self.storage,
            mission_id=mid,
            node_id=nid,
            expected_fence_token=int(node.get("fenceToken") or 0),
            agent_name=chosen_harness,
        )
        if not claimed_node:
            return False

        new_fence = int(claimed_node["fenceToken"])
        new_attempt = int(claimed_node["attempt"])

        try:
            active_sibs = [x for x in all_nodes if x["id"] != nid and x["status"] in autonomy_store.ACTIVE_NODE_STATUSES]
            board_task_id, wt_path, cwd = self._allocate_board_and_worktree(
                mission, claimed_node, active_sibs, agent_name=chosen_harness
            )
        except Exception as exc:
            err_msg = str(exc)[:500]
            nxt_st = "ready" if "board claim rejected" in err_msg else "failed"
            if nxt_st == "ready":
                self._claim_backoff[nid] = time.monotonic() + min(15.0, 2.0 * max(1, new_attempt))
            try:
                autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
            except Exception:
                pass
            try:
                autonomy_store.update_node(
                    self.storage, nid, expected_fence_token=new_fence, status=nxt_st, error=err_msg
                )
            except Exception:
                pass
            autonomy_store.append_event(
                self.storage, mission_id=mid, node_key=nkey, event_type="node_isolation_failed", detail={"error": err_msg[:300]}
            )
            self._publish("autonomy.node_updated", mid, {"nodeKey": nkey, "status": nxt_st})
            return False

        self._claim_backoff.pop(nid, None)
        try:
            autonomy_store.update_node(
                self.storage,
                nid,
                expected_fence_token=new_fence,
                board_task_id=board_task_id,
                worktree_path=wt_path,
            )
        except PermissionError:
            try:
                autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
            except Exception:
                pass
            self._release_board_task(board_task_id, status_note="mission stopped during launch")
            if wt_path:
                existed_before = Path(wt_path).exists()
                wt_removed = False
                try:
                    rm_res = worktree_mgr.remove_worktree(self.board.repo_root, wt_path, force=False)
                    if isinstance(rm_res, dict) and "ok" in rm_res:
                        wt_removed = bool(rm_res.get("ok"))
                    else:
                        wt_removed = bool(rm_res) or (existed_before and not Path(wt_path).exists())
                except Exception:
                    wt_removed = existed_before and not Path(wt_path).exists()
                if not wt_removed:
                    try:
                        autonomy_store.update_node(self.storage, nid, worktree_path=wt_path)
                    except Exception:
                        pass
            return False
        except Exception as exc:
            try:
                autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
            except Exception:
                pass
            self._release_board_task(board_task_id, status_note="bind task failed")
            wt_removed = False
            if wt_path:
                existed_before = Path(wt_path).exists()
                try:
                    rm_res = worktree_mgr.remove_worktree(self.board.repo_root, wt_path, force=False)
                    if isinstance(rm_res, dict) and "ok" in rm_res:
                        wt_removed = bool(rm_res.get("ok"))
                    else:
                        wt_removed = bool(rm_res) or (existed_before and not Path(wt_path).exists())
                except Exception:
                    wt_removed = existed_before and not Path(wt_path).exists()
                if not wt_removed:
                    try:
                        autonomy_store.update_node(
                            self.storage, nid, expected_fence_token=new_fence, worktree_path=wt_path
                        )
                    except Exception:
                        pass
            try:
                self._handle_execution_failure(
                    mission,
                    autonomy_store.get_node(self.storage, nid) or claimed_node,
                    f"bind task failed: {str(exc)[:260]}",
                    expected_fence_token=new_fence,
                )
            except Exception:
                try:
                    autonomy_store.update_node(
                        self.storage, nid, expected_fence_token=new_fence, status="failed", error=str(exc)[:300]
                    )
                except Exception:
                    pass
            return False
        cur_m_dispatch = autonomy_store.get_mission(self.storage, mid)
        if not cur_m_dispatch or cur_m_dispatch["status"] != "running":
            try:
                autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
            except Exception:
                pass
            self._release_board_task(board_task_id, status_note="mission stopped before dispatch")
            self._cleanup_node_gate_and_worktree(
                autonomy_store.get_node(self.storage, nid) or claimed_node,
                actor="autonomy",
                reason="mission stopped before dispatch",
            )
            try:
                rst_st = "ready" if (cur_m_dispatch and cur_m_dispatch["status"] == "paused") else "cancelled"
                autonomy_store.update_node(
                    self.storage, nid, expected_fence_token=new_fence, status=rst_st,
                    board_task_id=0, error="" if rst_st == "ready" else "mission stopped before dispatch",
                )
            except Exception:
                pass
            return False
        op_id = f"autonomy:{mid}:{nkey}:a{new_attempt}:r{int(claimed_node.get('reworkRound') or 0)}"
        did = ""
        mesh = None
        try:
            prompt = compile_node_prompt(self.storage, mission, claimed_node, all_nodes, board=self.board)
            mesh = agent_mesh.mesh_manager(self.board)
            with self._mission_dispatch_lock(mid):
                cur_m_now = autonomy_store.get_mission(self.storage, mid)
                cur_n_now = autonomy_store.get_node(self.storage, nid)
                if (
                    not cur_m_now
                    or cur_m_now["status"] != "running"
                    or not cur_n_now
                    or cur_n_now["status"] != "running"
                    or int(cur_n_now["fenceToken"]) != new_fence
                ):
                    try:
                        autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
                    except Exception:
                        pass
                    self._release_board_task(board_task_id, status_note="mission stopped before dispatch")
                    self._cleanup_node_gate_and_worktree(
                        cur_n_now or claimed_node,
                        actor="autonomy",
                        reason="mission stopped before dispatch",
                    )
                    if cur_n_now and int(cur_n_now["fenceToken"]) == new_fence:
                        try:
                            rst_st = "ready" if (cur_m_now and cur_m_now["status"] == "paused") else "cancelled"
                            autonomy_store.update_node(
                                self.storage,
                                nid,
                                expected_fence_token=new_fence,
                                status=rst_st,
                                board_task_id=0,
                                error="" if rst_st == "ready" else "mission stopped before dispatch",
                            )
                        except Exception:
                            pass
                    return False
                disp_res = mesh.dispatch(
                    {
                        "operationId": op_id,
                        "harness": chosen_harness,
                        "model": claimed_node.get("model") or "",
                        "effort": claimed_node.get("effort") or "",
                        "permissionMode": claimed_node.get("permissionMode") or "read-only",
                        "isolation": "shared",  # worktree already managed by autonomy_engine
                        "taskId": board_task_id,
                        "cwd": cwd,
                        "spec": prompt,
                        "name": f"{nkey}-{chosen_harness}",
                        "autoFallback": auto_fallback,
                    },
                    actor=f"autonomy:{mid}",
                )
                did = (disp_res.get("dispatchIds") or [""])[0]
                if not did:
                    raise RuntimeError("mesh.dispatch returned no dispatchIds")
                autonomy_store.update_node(self.storage, nid, expected_fence_token=new_fence, dispatch_id=did)
        except Exception as exc:
            cancel_confirmed = False
            if did and mesh is not None:
                try:
                    c_res = mesh.cancel_dispatch(did, actor=f"autonomy:{mid}", reason="post-dispatch write failed")
                    cancel_confirmed = bool((c_res or {}).get("ok")) and bool((c_res or {}).get("chatCancelled", False))
                except Exception:
                    cancel_confirmed = False
            if did and not cancel_confirmed:
                try:
                    autonomy_store.update_node(self.storage, nid, expected_fence_token=new_fence, dispatch_id=did)
                except Exception:
                    pass
                try:
                    self._escalate_gate(
                        mission,
                        autonomy_store.get_node(self.storage, nid) or claimed_node,
                        reason=f"worker {did} 已启动但取消确认失败，保留额度与任务绑定待核查: {str(exc)[:220]}",
                        expected_fence_token=new_fence,
                    )
                except Exception:
                    try:
                        autonomy_store.update_node(
                            self.storage, nid, expected_fence_token=new_fence, status="failed", error=str(exc)[:300]
                        )
                    except Exception:
                        pass
                return True
            try:
                autonomy_store.increment_mission_metric(self.storage, mid, "totalDispatches", -1)
            except Exception:
                pass
            self._release_board_task(board_task_id, status_note="mesh dispatch failed")
            try:
                autonomy_store.update_node(self.storage, nid, expected_fence_token=new_fence, board_task_id=0)
            except Exception:
                pass
            self._handle_execution_failure(
                mission, autonomy_store.get_node(self.storage, nid) or claimed_node, str(exc), expected_fence_token=new_fence
            )
            return True

        try:
            autonomy_store.append_event(
                self.storage,
                mission_id=mid,
                node_key=nkey,
                event_type="node_dispatched",
                actor=chosen_harness,
                detail={"dispatchId": did, "harness": chosen_harness, "worktree": bool(wt_path), "fenceToken": new_fence},
            )
        except Exception:
            pass
        self._publish("autonomy.node_updated", mid, {"nodeKey": nkey, "status": "running", "dispatchId": did})
        self._start_push_watcher(
            mission,
            node_id=nid,
            node_key=nkey,
            dispatch_id=did,
            fence_token=new_fence,
            actor=chosen_harness,
            board_task_id=board_task_id,
        )
        return True

    def _start_push_watcher(
        self,
        mission: dict[str, Any],
        *,
        node_id: str,
        node_key: str,
        dispatch_id: str,
        fence_token: int,
        actor: str,
        board_task_id: int,
    ) -> bool:
        mid = mission["id"]
        nid = node_id
        nkey = node_key
        did = dispatch_id
        new_fence = int(fence_token)
        chosen_harness = actor
        mesh = agent_mesh.mesh_manager(self.board)
        wkey = f"{nid}:{new_fence}"

        def _watch_push() -> None:
            try:
                while not self._stop_event.is_set():
                    cur_m = autonomy_store.get_mission(self.storage, mid)
                    cur_n = autonomy_store.get_node(self.storage, nid)
                    if not cur_m or cur_m["status"] not in ("running", "paused"):
                        return
                    if not cur_n or cur_n["status"] != "running" or int(cur_n["fenceToken"]) != new_fence:
                        return
                    w_res = mesh.wait({"dispatchIds": [did], "timeoutSec": 15.0}, actor="autonomy")
                    disps = w_res.get("dispatches") or []
                    if disps and disps[0]["status"] in ("completed", "failed", "cancelled", "interrupted", "circuit_broken"):
                        while not self._stop_event.is_set():
                            cur_m2 = autonomy_store.get_mission(self.storage, mid)
                            if not cur_m2 or cur_m2["status"] not in ("running", "paused"):
                                return
                            if cur_m2["status"] == "running":
                                break
                            with self._cond:
                                self._cond.wait(timeout=1.0)
                        if self._stop_event.is_set():
                            return
                        d_full = mesh.get_dispatch(did) or disps[0]
                        d_st = d_full.get("status")
                        if d_st == "completed":
                            out_text = str(d_full.get("resultSummary") or "")
                            while not self._stop_event.is_set():
                                try:
                                    self._finalize_node_output(
                                        mission_id=mid,
                                        node_id=nid,
                                        fence_token=new_fence,
                                        actor=chosen_harness,
                                        summary=out_text,
                                        output={"dispatchId": did, "harness": chosen_harness, "text": out_text},
                                    )
                                    break
                                except PermissionError as p_exc:
                                    if "paused" in str(p_exc):
                                        with self._cond:
                                            self._cond.wait(timeout=1.0)
                                        cur_m3 = autonomy_store.get_mission(self.storage, mid)
                                        if not cur_m3 or cur_m3["status"] not in ("running", "paused"):
                                            break
                                        continue
                                    break
                        elif d_st == "cancelled":
                            cur_n2 = autonomy_store.get_node(self.storage, nid)
                            if cur_n2 and int(cur_n2["fenceToken"]) == new_fence and cur_n2["status"] not in autonomy_store.TERMINAL_NODE_STATUSES:
                                autonomy_store.update_node(
                                    self.storage, nid, expected_fence_token=new_fence, status="cancelled", error="mesh dispatch cancelled"
                                )
                            self._release_board_task(board_task_id, status_note="autonomy cancelled")
                            self._publish("autonomy.node_updated", mid, {"nodeKey": nkey, "status": "cancelled"})
                        else:
                            err_msg = str(d_full.get("error") or f"mesh worker ended with {d_st}")
                            self._handle_execution_failure(mission, cur_n, err_msg, expected_fence_token=new_fence)
                        return
            except Exception as exc:
                cur_err_n = autonomy_store.get_node(self.storage, nid)
                if cur_err_n and int(cur_err_n["fenceToken"]) == new_fence:
                    try:
                        self._handle_execution_failure(
                            mission, cur_err_n, f"watcher error: {str(exc)[:260]}", expected_fence_token=new_fence
                        )
                    except Exception:
                        pass
            finally:
                with self._watchers_lock:
                    self._active_watchers.pop(wkey, None)

        wt = threading.Thread(target=_watch_push, name=f"auto-watch-{nkey}", daemon=True)
        with self._watchers_lock:
            self._active_watchers[wkey] = wt
        try:
            wt.start()
            return True
        except Exception:
            with self._watchers_lock:
                self._active_watchers.pop(wkey, None)
            return False

    def _handle_execution_failure(
        self,
        mission: dict[str, Any],
        node: dict[str, Any],
        error_text: str,
        *,
        expected_fence_token: int | None = None,
    ) -> None:
        mid = mission["id"]
        cur_m = autonomy_store.get_mission(self.storage, mid)
        if not cur_m or cur_m["status"] not in ("running", "paused"):
            return
        nid = node["id"]
        nkey = node["key"]
        ft = int(expected_fence_token if expected_fence_token is not None else node.get("fenceToken") or 0)
        err_hash = autonomy_store.compute_error_hash(error_text)
        same_cnt = int(node.get("consecutiveSameErr") or 0) + 1 if err_hash == node.get("lastErrorHash") else 1
        attempt = int(node.get("attempt") or 0)
        max_retries = int(node["maxRetries"]) if node.get("maxRetries") is not None else 1

        if same_cnt >= 2 or attempt > max_retries:
            self._escalate_gate(
                cur_m,
                node,
                reason=f"节点 {nkey} 执行失败（attempt={attempt}, sameErr={same_cnt}）: {error_text[:280]}",
                error_hash=err_hash,
                same_cnt=same_cnt,
                expected_fence_token=ft,
            )
            return

        try:
            autonomy_store.update_node(
                self.storage,
                nid,
                expected_fence_token=ft,
                status="ready",
                last_error_hash=err_hash,
                consecutive_same_err=same_cnt,
                error=error_text[:500],
            )
        except PermissionError:
            return
        autonomy_store.append_blackboard(
            self.storage,
            mission_id=mid,
            node_key=nkey,
            author="autonomy",
            entry_type="verify_failure",
            topic=f"{nkey} execution failure",
            body=f"attempt={attempt} failed: {error_text[:600]}",
            provenance="gateway_verified",
        )
        autonomy_store.increment_mission_metric(self.storage, mid, "autoRecoveries", 1)
        self._publish("autonomy.node_updated", mid, {"nodeKey": nkey, "status": "ready", "retrying": True})

    def _escalate_gate(
        self,
        mission: dict[str, Any],
        node: dict[str, Any],
        *,
        reason: str,
        error_hash: str = "",
        same_cnt: int = 0,
        expected_fence_token: int | None = None,
    ) -> None:
        mid = mission["id"]
        nid = node["id"]
        nkey = node["key"]
        req_id = ""
        with self._mission_dispatch_lock(mid):
            cur_m_eg = autonomy_store.get_mission(self.storage, mid)
            cur_n_eg = autonomy_store.get_node(self.storage, nid)
            if not cur_m_eg or cur_m_eg["status"] not in ("running", "paused") or not cur_n_eg:
                raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
            if expected_fence_token is not None and int(cur_n_eg["fenceToken"]) != int(expected_fence_token):
                raise PermissionError(f"stale_fence_token: expected={cur_n_eg['fenceToken']} got={expected_fence_token}")
            req = runtime_requests.create_request(
                self.storage,
                kind="autonomy_gate",
                title=f"[Autonomy Gate] {mission.get('title') or mid} · {nkey}",
                payload={
                    "missionId": mid,
                    "nodeId": nid,
                    "nodeKey": nkey,
                    "reason": reason[:600],
                    "worktreePath": cur_n_eg.get("worktreePath") or node.get("worktreePath") or "",
                    "options": ["approve", "retry", "skip", "reject"],
                },
                task_id=int(cur_n_eg.get("boardTaskId") or node.get("boardTaskId") or 0),
                harness=str(cur_n_eg.get("assignedAgent") or cur_n_eg.get("harness") or ""),
                response_capability="live",
                bus=getattr(self.board, "stream_bus", None),
            )
            req_id = str(req["id"])
            try:
                autonomy_store.update_node(
                    self.storage,
                    nid,
                    expected_fence_token=expected_fence_token,
                    status="waiting_gate",
                    gate_request_id=req_id,
                    last_error_hash=error_hash or str(cur_n_eg.get("lastErrorHash") or ""),
                    consecutive_same_err=same_cnt,
                    error=reason[:500],
                )
            except BaseException:
                try:
                    runtime_requests.respond_request(
                        self.storage,
                        req_id,
                        {"decision": "cancelled", "note": "gate bind to node failed"},
                        responder="autonomy",
                        status="cancelled",
                        bus=getattr(self.board, "stream_bus", None),
                    )
                except Exception:
                    pass
                raise
            autonomy_store.append_event(
                self.storage,
                mission_id=mid,
                node_key=nkey,
                event_type="gate_escalated",
                detail={"requestId": req_id, "reason": reason[:300]},
            )
        self._publish("autonomy.gate_created", mid, {"nodeKey": nkey, "requestId": req_id, "reason": reason[:200]})

    def _finalize_node_output(
        self,
        *,
        mission_id: str,
        node_id: str,
        fence_token: int,
        actor: str,
        summary: str,
        output: dict[str, Any] | None = None,
        findings: list[str] | None = None,
        verdict: str = "",
    ) -> dict[str, Any]:
        if verdict:
            v_norm = str(verdict).strip().upper()
            if v_norm not in ("APPROVE", "REQUEST_CHANGES", "ESCALATE"):
                raise ValueError(f"无效的评审结论 verdict: {verdict!r}")

        node_pre = autonomy_store.get_node(self.storage, node_id)
        if not node_pre:
            raise ValueError("node 不存在")
        verify_cmds = node_pre.get("verifyCmds") or []
        rev_pol = node_pre.get("reviewPolicy") or {}
        is_review = (node_pre["role"] == "review") or bool(rev_pol.get("enabled"))

        # Atomically claim exclusive settling lock before any side-effects (Blackboard, verify, worktree)
        node = autonomy_store.begin_node_settling_atomic(
            self.storage,
            mission_id=mission_id,
            node_id=node_id,
            expected_fence_token=fence_token,
            target_status=("verifying" if verify_cmds or not is_review else "reviewing"),
        )
        mission = autonomy_store.get_mission(self.storage, mission_id)
        if not mission:
            raise ValueError("mission 不存在")

        nkey = node["key"]
        board_task_id = int(node.get("boardTaskId") or 0)
        try:
            if findings:
                for f in findings[:10]:
                    if str(f or "").strip():
                        autonomy_store.append_blackboard(
                            self.storage,
                            mission_id=mission_id,
                            node_key=nkey,
                            author=actor,
                            entry_type="finding",
                            topic=f"{nkey} finding",
                            body=str(f),
                            provenance="agent",
                        )

            # 1. Gateway-verified commands if configured
            cwd = str(node.get("worktreePath") or self.board.repo_root)
            if verify_cmds:
                if board_task_id <= 0:
                    board_task_id, _, _ = self._allocate_board_and_worktree(
                        mission, node, [], agent_name=actor
                    )
                    autonomy_store.update_node(self.storage, node_id, expected_fence_token=fence_token, board_task_id=board_task_id)

                for cmd in verify_cmds:
                    vres: dict[str, Any] | None = None
                    while not self._stop_event.is_set():
                        wait_paused_cmd = False
                        with self._mission_dispatch_lock(mission_id):
                            cur_m_cmd = autonomy_store.get_mission(self.storage, mission_id)
                            cur_n_cmd = autonomy_store.get_node(self.storage, node_id)
                            if (
                                not cur_m_cmd
                                or cur_m_cmd["status"] not in ("running", "paused")
                                or not cur_n_cmd
                                or int(cur_n_cmd["fenceToken"]) != fence_token
                            ):
                                raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                            if cur_m_cmd["status"] == "paused":
                                wait_paused_cmd = True
                            else:
                                vres = evidence_ledger.run_gateway_verification(
                                    self.storage,
                                    task_id=board_task_id,
                                    command=cmd,
                                    cwd=cwd,
                                    actor=f"autonomy:{nkey}",
                                    timeout_sec=120,
                                )
                                break
                        if wait_paused_cmd:
                            with self._cond:
                                self._cond.wait(timeout=1.0)
                    if self._stop_event.is_set() or vres is None:
                        raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                    ver_obj = vres.get("verification") or {}
                    if not (vres.get("ok") and ver_obj.get("passed")):
                        verr = str(vres.get("error") or ver_obj.get("outputTail") or ver_obj.get("summary") or f"verify failed: {cmd}")[:600]
                        return self._trigger_rework_or_gate(
                            mission, autonomy_store.get_node(self.storage, node_id) or node,
                            reason=f"verifyCmds 失败 ({cmd}): {verr}",
                            entry_type="verify_failure",
                            expected_fence_token=fence_token,
                        )

            # 2. Review verdict handling (for review nodes or reviewPolicy.enabled)
            if is_review:
                if node["status"] != "reviewing":
                    autonomy_store.update_node(self.storage, node_id, expected_fence_token=fence_token, status="reviewing")
                parsed_verdict, rev_findings = (str(verdict).strip().upper(), list(findings or [])) if verdict else parse_review_verdict(summary)
                if parsed_verdict == "ESCALATE":
                    self._escalate_gate(
                        mission, node,
                        reason=f"评审要求人工裁决: {'; '.join(rev_findings)[:280]}",
                        expected_fence_token=fence_token,
                    )
                    return autonomy_store.get_node(self.storage, node_id) or node
                if parsed_verdict == "REQUEST_CHANGES":
                    feedback_reason = f"独立评审打回: {'; '.join(rev_findings) or summary[:240]}"
                    if node["role"] == "review" and node.get("dependsOn"):
                        reopened_any = False
                        impl_deps: list[dict[str, Any]] = []
                        stale_req_ret: tuple[str, str] | None = None
                        upd_stale: dict[str, Any] = {}
                        while not self._stop_event.is_set():
                            wait_paused_req = False
                            with self._mission_dispatch_lock(mission_id):
                                cur_m_req = autonomy_store.get_mission(self.storage, mission_id)
                                cur_n_req = autonomy_store.get_node(self.storage, node_id)
                                if (
                                    not cur_m_req
                                    or cur_m_req["status"] not in ("running", "paused")
                                    or not cur_n_req
                                    or int(cur_n_req["fenceToken"]) != fence_token
                                ):
                                    raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                                if cur_m_req["status"] == "paused":
                                    wait_paused_req = True
                                else:
                                    all_nodes = autonomy_store.list_nodes(self.storage, mission_id)
                                    by_key_req = {x["key"]: x for x in all_nodes}
                                    dep_keys_req = list(node.get("dependsOn") or [])
                                    reopened_deps = [
                                        by_key_req[dk]
                                        for dk in dep_keys_req
                                        if dk in by_key_req and by_key_req[dk]["role"] == "implement" and by_key_req[dk]["status"] not in ("completed", "skipped")
                                    ]
                                    dep_snap = (node.get("reviewPolicy") or {}).get("_reviewedDepSnapshot") or {}
                                    gen_changed = False
                                    for dk, snap_info in dep_snap.items():
                                        cur_dep = by_key_req.get(dk)
                                        if not cur_dep or (
                                            int(cur_dep.get("fenceToken") or 0),
                                            int(cur_dep.get("attempt") or 0),
                                            int(cur_dep.get("reworkRound") or 0),
                                        ) != (
                                            int(snap_info.get("fenceToken") or 0),
                                            int(snap_info.get("attempt") or 0),
                                            int(snap_info.get("reworkRound") or 0),
                                        ):
                                            gen_changed = True
                                            break
                                    if reopened_deps or gen_changed:
                                        next_rev_st = "pending" if reopened_deps else "ready"
                                        stale_reason = "upstream implement advanced; stale REQUEST_CHANGES discarded"
                                        upd_stale = autonomy_store.update_node(
                                            self.storage, node_id, expected_fence_token=fence_token, status=next_rev_st, error=stale_reason
                                        )
                                        autonomy_store.append_event(
                                            self.storage, mission_id=mission_id, node_key=nkey, event_type="review_feedback_stale",
                                            actor=actor, detail={"nextStatus": next_rev_st, "reason": stale_reason},
                                        )
                                        stale_req_ret = (next_rev_st, stale_reason)
                                    else:
                                        if board_task_id > 0:
                                            wf = evidence_ledger.get_workflow(self.storage, board_task_id)
                                            author_name = str(wf.get("author") or f"impl:{nkey}")
                                            reviewer_name = str(wf.get("reviewer") or (actor if actor != author_name else f"reviewer:{actor}"))
                                            if wf.get("stage") == "implement" or not wf.get("reviewer"):
                                                evidence_ledger.advance_workflow(
                                                    self.storage,
                                                    task_id=board_task_id,
                                                    stage="independent_review",
                                                    actor=reviewer_name,
                                                    author_hint=author_name,
                                                    to_agent=reviewer_name,
                                                    allow_same_reviewer=False,
                                                )
                                            evidence_ledger.advance_workflow(
                                                self.storage,
                                                task_id=board_task_id,
                                                stage="rework",
                                                actor=reviewer_name,
                                                findings=rev_findings or [summary[:240]],
                                                note="autonomy review requested changes",
                                            )
                                        impl_deps = [
                                            by_key_req[dk]
                                            for dk in dep_keys_req
                                            if dk in by_key_req and by_key_req[dk]["status"] == "completed" and by_key_req[dk]["role"] == "implement"
                                        ]
                                        for dep_n in impl_deps:
                                            reopened = autonomy_store.reopen_completed_node_atomic(
                                                self.storage, node_id=dep_n["id"], error=feedback_reason
                                            )
                                            if reopened is not None:
                                                reopened_any = True
                                    break
                            if wait_paused_req:
                                with self._cond:
                                    self._cond.wait(timeout=1.0)
                        if self._stop_event.is_set():
                            raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                        if stale_req_ret is not None:
                            self._publish("autonomy.node_updated", mission_id, {"nodeKey": nkey, "status": stale_req_ret[0]})
                            return upd_stale
                        if impl_deps:
                            if reopened_any:
                                autonomy_store.append_blackboard(
                                    self.storage,
                                    mission_id=mission_id,
                                    node_key=nkey,
                                    author=actor,
                                    entry_type="review_feedback",
                                    topic=f"{nkey} requested rework",
                                    body=feedback_reason[:1200],
                                    provenance="agent",
                                )
                                upd_rev = autonomy_store.update_node(
                                    self.storage, node_id, expected_fence_token=fence_token, status="pending", error=feedback_reason[:500]
                                )
                                self._publish("autonomy.node_updated", mission_id, {"nodeKey": nkey, "status": "pending", "reopenedImpl": True})
                                return upd_rev
                            self._escalate_gate(
                                mission,
                                node,
                                reason=f"上游实现节点已耗尽返工额度，需人工裁决: {feedback_reason[:240]}",
                                expected_fence_token=fence_token,
                            )
                            return autonomy_store.get_node(self.storage, node_id) or node
                    elif board_task_id > 0:
                        with self._mission_dispatch_lock(mission_id):
                            cur_m_nr = autonomy_store.get_mission(self.storage, mission_id)
                            cur_n_nr = autonomy_store.get_node(self.storage, node_id)
                            if (
                                not cur_m_nr
                                or cur_m_nr["status"] not in ("running", "paused")
                                or not cur_n_nr
                                or int(cur_n_nr["fenceToken"]) != fence_token
                            ):
                                raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                            wf = evidence_ledger.get_workflow(self.storage, board_task_id)
                            author_name = str(wf.get("author") or f"impl:{nkey}")
                            reviewer_name = str(wf.get("reviewer") or (actor if actor != author_name else f"reviewer:{actor}"))
                            if wf.get("stage") == "implement" or not wf.get("reviewer"):
                                evidence_ledger.advance_workflow(
                                    self.storage,
                                    task_id=board_task_id,
                                    stage="independent_review",
                                    actor=reviewer_name,
                                    author_hint=author_name,
                                    to_agent=reviewer_name,
                                    allow_same_reviewer=False,
                                )
                            evidence_ledger.advance_workflow(
                                self.storage,
                                task_id=board_task_id,
                                stage="rework",
                                actor=reviewer_name,
                                findings=rev_findings or [summary[:240]],
                                note="autonomy review requested changes",
                            )
                    return self._trigger_rework_or_gate(
                        mission,
                        autonomy_store.get_node(self.storage, node_id) or node,
                        reason=feedback_reason,
                        entry_type="review_feedback",
                        expected_fence_token=fence_token,
                    )
            # 3-4. Atomically verify review deps, advance ledger, integrate worktree & complete under mission lock
            wt_path = str(node.get("worktreePath") or "")
            new_wt_path = wt_path
            policy = mission.get("policy") or {}
            need_integrate = bool(wt_path and board_task_id > 0 and bool(policy.get("autoIntegrateWorktree", True)))
            clean_summary = autonomy_store.redact_secrets(summary)[:1200]
            final_node: dict[str, Any] | None = None
            stale_ret: tuple[str, str] | None = None
            escalate_reason: str | None = None

            while not self._stop_event.is_set():
                wait_paused = False
                with self._mission_dispatch_lock(mission_id):
                    cur_m_mid = autonomy_store.get_mission(self.storage, mission_id)
                    cur_n_mid = autonomy_store.get_node(self.storage, node_id)
                    if (
                        not cur_m_mid
                        or cur_m_mid["status"] not in ("running", "paused")
                        or not cur_n_mid
                        or int(cur_n_mid["fenceToken"]) != fence_token
                    ):
                        raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
                    if cur_m_mid["status"] == "paused":
                        wait_paused = True
                    else:
                        if is_review and node["role"] == "review" and node.get("dependsOn"):
                            by_key_chk = {x["key"]: x for x in autonomy_store.list_nodes(self.storage, mission_id)}
                            reopened_deps = [
                                by_key_chk[dk]
                                for dk in (node.get("dependsOn") or [])
                                if dk in by_key_chk and by_key_chk[dk]["role"] == "implement" and by_key_chk[dk]["status"] not in ("completed", "skipped")
                            ]
                            dep_snap = (node.get("reviewPolicy") or {}).get("_reviewedDepSnapshot") or {}
                            gen_changed = False
                            for dk, snap_info in dep_snap.items():
                                cur_dep = by_key_chk.get(dk)
                                if not cur_dep or (
                                    int(cur_dep.get("fenceToken") or 0),
                                    int(cur_dep.get("attempt") or 0),
                                    int(cur_dep.get("reworkRound") or 0),
                                ) != (
                                    int(snap_info.get("fenceToken") or 0),
                                    int(snap_info.get("attempt") or 0),
                                    int(snap_info.get("reworkRound") or 0),
                                ):
                                    gen_changed = True
                                    break
                            if reopened_deps or gen_changed:
                                next_rev_st = "pending" if reopened_deps else "ready"
                                stale_reason = (
                                    "upstream implement reopened by parallel review"
                                    if reopened_deps
                                    else "upstream implement advanced to newer generation; stale approval discarded"
                                )
                                upd_wait = autonomy_store.update_node(
                                    self.storage, node_id, expected_fence_token=fence_token, status=next_rev_st, error=stale_reason
                                )
                                autonomy_store.append_event(
                                    self.storage, mission_id=mission_id, node_key=nkey, event_type="review_approval_stale",
                                    actor=actor, detail={"nextStatus": next_rev_st, "reason": stale_reason},
                                )
                                final_node = upd_wait
                                stale_ret = (next_rev_st, stale_reason)
                                break

                        if is_review and board_task_id > 0:
                            wf = evidence_ledger.get_workflow(self.storage, board_task_id)
                            author_name = str(wf.get("author") or f"impl:{nkey}")
                            reviewer_name = str(wf.get("reviewer") or (actor if actor != author_name else f"reviewer:{actor}"))
                            vsum = evidence_ledger.verification_summary(self.storage, board_task_id)
                            allow_same = not bool(vsum.get("gatewayVerifiedPassed"))
                            if wf.get("stage") not in ("independent_review", "rework", "accepted") or not wf.get("reviewer"):
                                evidence_ledger.advance_workflow(
                                    self.storage,
                                    task_id=board_task_id,
                                    stage="independent_review",
                                    actor=reviewer_name,
                                    author_hint=author_name,
                                    to_agent=reviewer_name,
                                    allow_same_reviewer=allow_same,
                                )
                            if wf.get("stage") != "accepted":
                                acc_res = evidence_ledger.advance_workflow(
                                    self.storage,
                                    task_id=board_task_id,
                                    stage="accepted",
                                    actor=reviewer_name,
                                    note="autonomy review approved",
                                    allow_same_reviewer=allow_same,
                                )
                                if not acc_res.get("ok"):
                                    escalate_reason = f"证据账本拒绝 accepted: {acc_res.get('error') or 'workflow rejected'}"
                                    break

                        if need_integrate:
                            from . import worktree_auto
                            wt_repo = worktree_auto.resolve_repo_root(self.board, worktree_path=wt_path, task_id=board_task_id)
                            int_res = worktree_mgr.integrate_worktree(
                                wt_repo, wt_path, mode="auto", cleanup=True
                            )
                            if not int_res.get("ok"):
                                escalate_reason = f"worktree 自动合并失败/冲突: {int_res.get('error') or 'conflict'}"
                                break
                            cleaned = bool(int_res.get("cleanedUp")) if isinstance(int_res, dict) and "cleanedUp" in int_res else (not Path(wt_path).exists())
                            if cleaned:
                                new_wt_path = ""
                                if board_task_id > 0 and hasattr(self.board, "set_task_worktree"):
                                    self.board.set_task_worktree(board_task_id, "", actor=actor)

                        try:
                            final_node = autonomy_store.update_node(
                                self.storage,
                                node_id,
                                expected_fence_token=fence_token,
                                status="completed",
                                worktree_path=new_wt_path,
                                output_summary=clean_summary,
                                result_json=_jdump(output or {}),
                                error="",
                                finished_at=time.time(),
                            )
                        except PermissionError as stale_pe:
                            if str(stale_pe) in ("stale_review_reopened", "stale_review_generation"):
                                next_rev_st = "pending" if str(stale_pe) == "stale_review_reopened" else "ready"
                                stale_reason = (
                                    "upstream implement reopened before review commit"
                                    if next_rev_st == "pending"
                                    else "upstream implement advanced before review commit; stale approval discarded"
                                )
                                upd_wait = autonomy_store.update_node(
                                    self.storage, node_id, expected_fence_token=fence_token, status=next_rev_st, error=stale_reason
                                )
                                autonomy_store.append_event(
                                    self.storage, mission_id=mission_id, node_key=nkey, event_type="review_approval_stale",
                                    actor=actor, detail={"nextStatus": next_rev_st, "reason": stale_reason},
                                )
                                final_node = upd_wait
                                stale_ret = (next_rev_st, stale_reason)
                                break
                            raise
                        break
                if wait_paused:
                    with self._cond:
                        self._cond.wait(timeout=1.0)
            if self._stop_event.is_set() or (final_node is None and escalate_reason is None):
                raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
            if escalate_reason is not None:
                self._escalate_gate(
                    mission,
                    node,
                    reason=escalate_reason,
                    expected_fence_token=fence_token,
                )
                return autonomy_store.get_node(self.storage, node_id) or node
            if stale_ret is not None and final_node is not None:
                self._publish("autonomy.node_updated", mission_id, {"nodeKey": nkey, "status": stale_ret[0]})
                return final_node
            if clean_summary:
                autonomy_store.append_blackboard(
                    self.storage,
                    mission_id=mission_id,
                    node_key=nkey,
                    author=actor,
                    entry_type="decision" if node["role"] in ("plan", "review") else "artifact",
                    topic=f"{nkey} completed",
                    body=clean_summary,
                    provenance="gateway_verified" if verify_cmds else "agent",
                )
            self._release_board_task(board_task_id, status_note=f"autonomy {nkey} completed")
            autonomy_store.append_event(
                self.storage, mission_id=mission_id, node_key=nkey, event_type="node_completed", actor=actor
            )
            self._publish("autonomy.node_updated", mission_id, {"nodeKey": nkey, "status": "completed"})
            return final_node
        except _MissionStoppedDuringSettlement as stop_exc:
            raise PermissionError(str(stop_exc)) from stop_exc
        except Exception as exc:
            cur_n_err = autonomy_store.get_node(self.storage, node_id) or node
            try:
                self._handle_execution_failure(
                    mission, cur_n_err, f"settlement error: {str(exc)[:300]}", expected_fence_token=fence_token
                )
            except Exception:
                try:
                    autonomy_store.update_node(
                        self.storage, node_id, expected_fence_token=fence_token, status="failed", error=str(exc)[:500]
                    )
                except Exception:
                    pass
            return autonomy_store.get_node(self.storage, node_id) or cur_n_err

    def _trigger_rework_or_gate(
        self,
        mission: dict[str, Any],
        node: dict[str, Any],
        *,
        reason: str,
        entry_type: str,
        expected_fence_token: int | None = None,
    ) -> dict[str, Any]:
        mid = mission["id"]
        nid = node["id"]
        nkey = node["key"]
        cur_m_eg = autonomy_store.get_mission(self.storage, mid)
        cur_n_eg = autonomy_store.get_node(self.storage, nid)
        if not cur_m_eg or cur_m_eg["status"] not in ("running", "paused") or not cur_n_eg:
            raise _MissionStoppedDuringSettlement("mission_stopped_during_settlement")
        if expected_fence_token is not None and int(cur_n_eg["fenceToken"]) != int(expected_fence_token):
            raise PermissionError(f"stale_fence_token: expected={cur_n_eg['fenceToken']} got={expected_fence_token}")
        ft = int(expected_fence_token if expected_fence_token is not None else node.get("fenceToken") or 0)
        err_hash = autonomy_store.compute_error_hash(reason)
        same_cnt = int(node.get("consecutiveSameErr") or 0) + 1 if err_hash == node.get("lastErrorHash") else 1
        cur_rw = int(node.get("reworkRound") or 0)
        max_rw = int(node["maxReworkRounds"]) if node.get("maxReworkRounds") is not None else 2

        autonomy_store.append_blackboard(
            self.storage,
            mission_id=mid,
            node_key=nkey,
            author="autonomy",
            entry_type=entry_type,
            topic=f"{nkey} rework round {cur_rw + 1}",
            body=reason[:1200],
            provenance="gateway_verified",
        )
        if same_cnt >= 2 or cur_rw >= max_rw:
            self._escalate_gate(
                mission,
                node,
                reason=f"达到返工/停滞上限 (rework={cur_rw}/{max_rw}, sameErr={same_cnt}): {reason[:240]}",
                error_hash=err_hash,
                same_cnt=same_cnt,
                expected_fence_token=ft,
            )
            return autonomy_store.get_node(self.storage, nid) or node

        updated = autonomy_store.update_node(
            self.storage,
            nid,
            expected_fence_token=ft,
            status="ready",
            rework_round=cur_rw + 1,
            last_error_hash=err_hash,
            consecutive_same_err=same_cnt,
            error=reason[:500],
        )
        autonomy_store.increment_mission_metric(self.storage, mid, "reworkCount", 1)
        self._publish("autonomy.node_updated", mid, {"nodeKey": nkey, "status": "ready", "reworkRound": cur_rw + 1})
        return updated

    # ── Pull Worker API ──────────────────────────────────────────────────────────
    def claim_next_work(
        self,
        agent_name: str,
        *,
        mission_id: str = "",
        roles: list[str] | None = None,
        lease_sec: float = 300.0,
    ) -> dict[str, Any]:
        agent = str(agent_name or "").strip()
        if not agent:
            raise ValueError("agent 名称不能为空")

        locked_scopes: list[list[str]] = []
        try:
            locks_data = self.board.locks() or {}
            for lk in locks_data.get("locks") or locks_data.get("items") or []:
                sc = lk.get("scope") if isinstance(lk, dict) else None
                if isinstance(sc, list) and sc:
                    locked_scopes.append([str(x) for x in sc if x])
        except Exception:
            locked_scopes = []

        def _check_board(cand: dict[str, Any], _active_sibs: list[dict[str, Any]]) -> bool:
            if cand.get("scope") and cand.get("isolation") == "shared" and locked_scopes:
                if any(autonomy_store.scopes_overlap(cand["scope"], lsc) for lsc in locked_scopes):
                    return False
            return True

        claimed = autonomy_store.claim_ready_node_atomic(
            self.storage,
            agent_name=agent,
            mission_id=mission_id,
            roles=roles,
            lease_sec=lease_sec,
            can_schedule_fn=_check_board,
        )
        if not claimed:
            return {"ok": True, "claimed": False, "node": None}

        mission = autonomy_store.get_mission(self.storage, claimed["missionId"]) or {}
        all_nodes = autonomy_store.list_nodes(self.storage, claimed["missionId"])
        active_sibs = [x for x in all_nodes if x["id"] != claimed["id"] and x["status"] in autonomy_store.ACTIVE_NODE_STATUSES]
        try:
            task_id, wt_path, cwd = self._allocate_board_and_worktree(
                mission, claimed, active_sibs, agent_name=agent
            )
            claimed = autonomy_store.update_node(
                self.storage,
                claimed["id"],
                expected_fence_token=int(claimed["fenceToken"]),
                board_task_id=task_id,
                worktree_path=wt_path,
            )
        except Exception as exc:
            try:
                autonomy_store.update_node(
                    self.storage,
                    claimed["id"],
                    expected_fence_token=int(claimed["fenceToken"]),
                    status="failed",
                    error=str(exc)[:400],
                )
            except Exception:
                pass
            raise

        prompt_ctx = compile_node_prompt(self.storage, mission, claimed, all_nodes, board=self.board)
        bb = autonomy_store.query_blackboard(self.storage, claimed["missionId"], limit=15)
        autonomy_store.append_event(
            self.storage,
            mission_id=claimed["missionId"],
            node_key=claimed["key"],
            event_type="work_claimed",
            actor=agent,
            detail={"fenceToken": claimed["fenceToken"], "cwd": cwd},
        )
        self._publish("autonomy.node_updated", claimed["missionId"], {"nodeKey": claimed["key"], "status": "claimed", "agent": agent})
        return {
            "ok": True,
            "claimed": True,
            "node": claimed,
            "fenceToken": int(claimed["fenceToken"]),
            "leaseExpiresAt": claimed["leaseExpiresAt"],
            "cwd": cwd,
            "promptContext": prompt_ctx,
            "blackboard": bb,
            "mission": mission,
        }

    def heartbeat_work(self, node_id: str, fence_token: int, *, lease_sec: float = 300.0) -> dict[str, Any]:
        updated = autonomy_store.heartbeat_lease_atomic(
            self.storage, node_id=node_id, fence_token=fence_token, lease_sec=lease_sec
        )
        return {"ok": True, "node": updated, "leaseExpiresAt": updated["leaseExpiresAt"]}

    def submit_work(
        self,
        node_id: str,
        fence_token: int,
        *,
        actor: str = "worker",
        status: str = "completed",
        summary: str = "",
        output: dict[str, Any] | None = None,
        findings: list[str] | None = None,
        verdict: str = "",
        error: str = "",
    ) -> dict[str, Any]:
        node = autonomy_store.get_node(self.storage, node_id)
        if not node:
            raise ValueError(f"node {node_id} 不存在")
        if int(node["fenceToken"]) != int(fence_token):
            raise PermissionError(f"stale_fence_token: expected={node['fenceToken']} got={fence_token}")
        mission = autonomy_store.get_mission(self.storage, node["missionId"])
        if not mission:
            raise ValueError("mission 不存在")

        st_norm = str(status or "completed").strip().lower()
        if st_norm not in ("completed", "failed"):
            raise ValueError(f"无效的 submit status: {status!r}")
        if st_norm == "failed":
            locked_n = autonomy_store.begin_node_settling_atomic(
                self.storage,
                mission_id=mission["id"],
                node_id=node_id,
                expected_fence_token=fence_token,
                target_status="verifying",
            )
            self._handle_execution_failure(
                mission, locked_n, error or summary or "pull worker reported failure", expected_fence_token=fence_token
            )
            return {"ok": True, "node": autonomy_store.get_node(self.storage, node_id)}

        final_node = self._finalize_node_output(
            mission_id=mission["id"],
            node_id=node_id,
            fence_token=fence_token,
            actor=actor,
            summary=summary,
            output=output,
            findings=findings,
            verdict=verdict,
        )
        return {"ok": True, "node": final_node}

    # ── Control, Wait & Recovery ─────────────────────────────────────────────────
    def control_mission(self, mission_id: str, action: str, payload: dict[str, Any] | None = None, *, actor: str = "operator") -> dict[str, Any]:
        data = dict(payload or {})
        act = str(action or "").strip().lower()
        mission = autonomy_store.get_mission(self.storage, mission_id)
        if not mission:
            raise ValueError(f"mission {mission_id} 不存在")

        if act in ("start", "resume"):
            updated = autonomy_store.transition_mission(self.storage, mission_id, status="running", bump_generation=(act == "resume"))
            for n in autonomy_store.list_nodes(self.storage, mission_id):
                if n["status"] == "interrupted":
                    autonomy_store.update_node(self.storage, n["id"], status="ready")
            autonomy_store.append_event(self.storage, mission_id=mission_id, event_type=f"mission_{act}", actor=actor)
            self._publish(f"autonomy.mission_{act}", mission_id, {"status": "running"})
            return {"ok": True, "mission": updated}

        if act == "pause":
            with self._mission_dispatch_lock(mission_id):
                updated = autonomy_store.transition_mission(self.storage, mission_id, status="paused")
                autonomy_store.append_event(self.storage, mission_id=mission_id, event_type="mission_paused", actor=actor)
            self._publish("autonomy.mission_paused", mission_id, {"status": "paused"})
            return {"ok": True, "mission": updated}

        if act == "cancel":
            unconfirmed_stops: list[str] = []
            with self._mission_dispatch_lock(mission_id):
                cur_m_c = autonomy_store.get_mission(self.storage, mission_id) or mission
                if cur_m_c["status"] != "cancelled":
                    updated = autonomy_store.transition_mission(
                        self.storage, mission_id, status="cancelled", error=f"cancelled by {actor}", bump_generation=True
                    )
                else:
                    updated = cur_m_c
                mesh = agent_mesh.mesh_manager(self.board)
                nodes = autonomy_store.list_nodes(self.storage, mission_id)
                for n in nodes:
                    stop_ok = self._confirm_node_dispatches_stopped(
                        mesh, mission_id, n, actor=actor, reason=f"mission {mission_id} cancelled"
                    )
                    if n["status"] not in autonomy_store.TERMINAL_NODE_STATUSES:
                        try:
                            autonomy_store.update_node(
                                self.storage, n["id"], status="cancelled",
                                fence_token=int(n.get("fenceToken") or 0) + 1,
                                error=f"cancelled by {actor}" if stop_ok else f"cancelled by {actor} (worker stop unconfirmed; resources retained)",
                            )
                        except Exception:
                            pass
                    if stop_ok:
                        self._release_board_task(int(n.get("boardTaskId") or 0), status_note="mission cancelled")
                        self._cleanup_node_gate_and_worktree(n, actor=actor, reason=f"mission {mission_id} cancelled")
                        if int(n.get("boardTaskId") or 0) > 0:
                            try:
                                autonomy_store.update_node(self.storage, n["id"], board_task_id=0)
                            except Exception:
                                pass
                    else:
                        unconfirmed_stops.append(n["key"])
                        autonomy_store.append_event(
                            self.storage, mission_id=mission_id, node_key=n["key"],
                            event_type="worker_stop_unconfirmed", actor=actor,
                            detail={"dispatchId": n.get("dispatchId") or "", "reason": "mission cancel"},
                        )
                autonomy_store.append_event(
                    self.storage, mission_id=mission_id, event_type="mission_cancelled", actor=actor,
                    detail={"unconfirmedStops": unconfirmed_stops} if unconfirmed_stops else {},
                )
                try:
                    for rq in runtime_requests.list_requests(self.storage, status="pending"):
                        if (rq.get("payload") or {}).get("missionId") == mission_id:
                            runtime_requests.respond_request(
                                self.storage, rq["id"], {"decision": "cancelled", "note": "mission cancel sweep"},
                                responder=actor, status="cancelled", bus=getattr(self.board, "stream_bus", None),
                            )
                except Exception:
                    pass
            self._publish("autonomy.mission_done", mission_id, {"status": "cancelled", "stopConfirmed": len(unconfirmed_stops) == 0})
            return {
                "ok": len(unconfirmed_stops) == 0,
                "stopConfirmed": len(unconfirmed_stops) == 0,
                "unconfirmedStops": unconfirmed_stops,
                "mission": updated,
            }

        if act == "steer":
            text = str(data.get("text") or data.get("body") or "").strip()
            nkey = str(data.get("nodeKey") or "").strip()
            entry = autonomy_store.append_blackboard(
                self.storage,
                mission_id=mission_id,
                node_key=nkey,
                author=actor,
                entry_type="steering",
                topic=str(data.get("topic") or "operator steering"),
                body=text,
                provenance="operator",
            )
            if nkey:
                node = autonomy_store.get_node_by_key(self.storage, mission_id, nkey)
                if node and node.get("dispatchId") and node["status"] == "running":
                    try:
                        agent_mesh.mesh_manager(self.board).send(
                            {"to": f"dispatch:{node['dispatchId']}", "type": "steer", "body": text, "deliver": True},
                            actor=actor,
                        )
                    except Exception:
                        pass
            self._publish("autonomy.steering", mission_id, {"nodeKey": nkey, "entryId": entry["id"]})
            return {"ok": True, "entry": entry}

        if act == "add_node":
            node_spec = data.get("node") if isinstance(data.get("node"), dict) else data
            inserted = autonomy_store.insert_node(self.storage, mission_id, node_spec)
            autonomy_store.append_event(
                self.storage, mission_id=mission_id, node_key=inserted["key"], event_type="node_added", actor=actor
            )
            self._publish("autonomy.node_updated", mission_id, {"nodeKey": inserted["key"], "status": inserted["status"]})
            return {"ok": True, "node": inserted}

        if act in ("retry_node", "skip_node"):
            nkey = str(data.get("nodeKey") or "").strip()
            with self._mission_dispatch_lock(mission_id):
                node = autonomy_store.get_node_by_key(self.storage, mission_id, nkey)
                if not node:
                    raise ValueError(f"node {nkey} 不存在")
                if node["status"] in autonomy_store.ACTIVE_NODE_STATUSES:
                    raise ValueError(f"节点 {nkey} 正在执行 ({node['status']})，请先取消或等待其结束")
                nxt = "ready" if act == "retry_node" else "skipped"
                if node.get("gateRequestId"):
                    r_res = runtime_requests.respond_request(
                        self.storage, node["gateRequestId"], {"decision": act, "note": f"node {nkey} {nxt}"},
                        responder=actor, status="cancelled", bus=getattr(self.board, "stream_bus", None),
                    )
                    if not r_res.get("ok") and r_res.get("code") not in ("already_settled", "not_found"):
                        raise RuntimeError(f"无法关闭关联关口 {node['gateRequestId']}: {r_res.get('error') or r_res.get('code')}")
                upd = autonomy_store.update_node(
                    self.storage,
                    node["id"],
                    expected_fence_token=int(node["fenceToken"]),
                    status=nxt,
                    gate_request_id="",
                    board_task_id=0 if nxt == "ready" else int(node.get("boardTaskId") or 0),
                    consecutive_same_err=0,
                    last_error_hash="",
                    error="",
                )
                if nxt == "skipped":
                    self._release_board_task(int(node.get("boardTaskId") or 0), status_note=f"node {nkey} skipped")
                    self._cleanup_node_gate_and_worktree(upd, actor=actor, reason=f"node {nkey} skipped")
            self._publish("autonomy.node_updated", mission_id, {"nodeKey": nkey, "status": nxt})
            return {"ok": True, "node": upd}

        if act == "approve_gate":
            nkey = str(data.get("nodeKey") or "").strip()
            node = autonomy_store.get_node_by_key(self.storage, mission_id, nkey)
            if not node or node["status"] != "waiting_gate":
                raise ValueError(f"节点 {nkey} 当前未处于 waiting_gate")
            decision = str(data.get("decision") or "approve").strip().lower()
            if node.get("gateRequestId"):
                r_res = runtime_requests.respond_request(
                    self.storage,
                    node["gateRequestId"],
                    {"decision": decision, "note": str(data.get("note") or "")},
                    responder=actor,
                    status="cancelled" if decision == "reject" else "resolved",
                    bus=getattr(self.board, "stream_bus", None),
                )
                if not r_res.get("ok") and r_res.get("code") not in ("already_settled", "not_found"):
                    raise RuntimeError(f"无法关闭关联关口 {node['gateRequestId']}: {r_res.get('error') or r_res.get('code')}")
            if decision in ("approve", "retry"):
                upd = autonomy_store.update_node(
                    self.storage, node["id"], status="ready", gate_request_id="", consecutive_same_err=0, last_error_hash="", error=""
                )
            elif decision == "skip":
                self._release_board_task(int(node.get("boardTaskId") or 0), status_note=f"gate {nkey} skipped")
                self._cleanup_node_gate_and_worktree(node, actor=actor, reason="skipped by gate")
                upd = autonomy_store.update_node(
                    self.storage, node["id"], status="skipped", gate_request_id="", error="skipped by gate"
                )
            else:
                self._release_board_task(int(node.get("boardTaskId") or 0), status_note=f"gate {nkey} rejected")
                self._cleanup_node_gate_and_worktree(node, actor=actor, reason="rejected by gate")
                upd = autonomy_store.update_node(
                    self.storage, node["id"], status="failed", gate_request_id="", error="rejected by gate"
                )
            self._publish("autonomy.gate_resolved", mission_id, {"nodeKey": nkey, "decision": decision})
            return {"ok": True, "node": upd}

        raise ValueError(f"不支持的 control action: {action}")

    def wait_mission(
        self,
        mission_id: str,
        *,
        node_keys: list[str] | None = None,
        wait_mode: str = "mission",
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.05, min(300.0, float(timeout_sec or 30.0)))
        targets = {str(k).strip() for k in (node_keys or []) if str(k or "").strip()}
        mode = str(wait_mode or "mission").strip().lower()

        def _snap() -> tuple[bool, dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
            m = autonomy_store.get_mission(self.storage, mission_id)
            if not m:
                return True, None, [], []
            ns = autonomy_store.list_nodes(self.storage, mission_id)
            gates = [n for n in ns if n["status"] == "waiting_gate"]
            if m["status"] in autonomy_store.TERMINAL_MISSION_STATUSES or gates:
                return True, m, ns, gates
            if targets:
                t_nodes = [n for n in ns if n["key"] in targets]
                if mode == "any":
                    settled = any(n["status"] in autonomy_store.TERMINAL_NODE_STATUSES for n in t_nodes)
                else:
                    settled = len(t_nodes) == len(targets) and all(n["status"] in autonomy_store.TERMINAL_NODE_STATUSES for n in t_nodes)
                return settled, m, ns, gates
            return False, m, ns, gates

        with self._cond:
            while True:
                settled, m, ns, gates = _snap()
                if settled:
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=rem)

        return {
            "ok": True,
            "settled": settled,
            "timedOut": not settled,
            "mission": m,
            "nodes": ns,
            "waitingGates": gates,
        }


def autonomy_manager(board: Any) -> AutonomyEngine:
    with board.lock:
        mgr = getattr(board, "autonomy", None)
        if mgr is None:
            mgr = AutonomyEngine(board)
            board.autonomy = mgr
        return mgr


def reconcile_on_boot(board: Any) -> dict[str, Any]:
    """Recover interrupted autonomy missions/nodes safely after gateway restart."""
    autonomy_store.ensure_schema(board.storage)
    reclaimed = autonomy_store.reclaim_expired_leases(board.storage)
    interrupted_nodes = 0
    resumed_missions = 0
    interrupted_missions = 0

    for m in autonomy_store.list_missions(board.storage, status="running", limit=50):
        mid = m["id"]
        for n in autonomy_store.list_nodes(board.storage, mid):
            if n["status"] in ("running", "verifying", "reviewing"):
                autonomy_store.update_node(
                    board.storage,
                    n["id"],
                    status="interrupted",
                    error="gateway restarted while node was active",
                )
                interrupted_nodes += 1
        pol = m.get("policy") or {}
        if pol.get("autoResumeOnBoot"):
            for n in autonomy_store.list_nodes(board.storage, mid):
                if n["status"] == "interrupted":
                    autonomy_store.update_node(board.storage, n["id"], status="ready")
            autonomy_store.transition_mission(board.storage, mid, bump_generation=True)
            resumed_missions += 1
        else:
            autonomy_store.transition_mission(
                board.storage, mid, status="interrupted", error="gateway restarted; call resume to continue"
            )
            interrupted_missions += 1

    mgr = autonomy_manager(board)
    mgr._wake()
    return {
        "ok": True,
        "reclaimedLeases": len(reclaimed),
        "interruptedNodes": interrupted_nodes,
        "resumedMissions": resumed_missions,
        "interruptedMissions": interrupted_missions,
    }


def shutdown_manager(board: Any) -> None:
    mgr = getattr(board, "autonomy", None)
    if mgr is not None and hasattr(mgr, "shutdown"):
        mgr.shutdown()
