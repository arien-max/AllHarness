"""任务板敏锐自愈引擎：自动收敛已干净的超时/退出/部署完成任务为 done，避免残留进行中。"""
from __future__ import annotations

import time


def cached_dirty_scope(board, ttl_sec: float = 15.0):
    """带 15 秒内存缓存的 git 脏文件集，避免高频 board() 读取重复拉起 git status。"""
    from .store import _lock_overlap
    now = time.time()
    cached_at = getattr(board, "_dirty_cache_at", 0.0)
    if now - cached_at < ttl_sec and hasattr(board, "_dirty_cache_val"):
        return board._dirty_cache_val
    dirty = board._dirty_scope()
    board._dirty_cache_at = now
    board._dirty_cache_val = set(dirty) if dirty is not None else None
    return board._dirty_cache_val


def scope_is_clean(scope: list[str], dirty_set) -> bool:
    if dirty_set is None or not scope:
        return False
    from .store import _claimed
    scope_set = set(scope)
    return not any(_claimed(d, scope_set) for d in dirty_set)


def mark_auto_done(board, t: dict, reason: str, now: float) -> None:
    t["status"] = "done"
    t["closed_at"] = now
    t["updated_at"] = now
    t["result"] = "done"
    t["expire_reason"] = reason
    t["note"] = ((t.get("note") or "") + f" [自动收工:{reason}]")[:400]
    rec = board.state["agents"].get(t.get("agent") or "")
    if rec is not None:
        rec["done"] = int(rec.get("done") or 0) + 1
    board.log(f"auto-done#{t['id']} agent={t.get('agent')} why={reason}")
    board._emit("reap", agent=t.get("agent"), task_id=t["id"], outcome="auto_done", reason=reason)


def reap_tasks(board, stale_after: int, host: str, pid_alive_fn) -> int:
    """回收或自动收敛任务：进程退出 / 超时且工作区干净 → 自动 done，否则 expired。"""
    from .store import _lock_overlap
    now = time.time()
    n = 0
    dirty_set = ...
    for t in board.state["tasks"]:
        if t.get("status") not in ("active", "waiting"):
            continue
        reason = ""
        beat = float(t.get("beat_at") or t.get("updated_at") or t.get("created_at") or now)
        is_stale = (now - beat) > stale_after
        if float(t.get("expires_at") or 0) <= now:
            reason = "排队超时" if t.get("status") == "waiting" else "租约到期"
        elif t.get("pid") and (t.get("host") or host) == host and not pid_alive_fn(t.get("pid")):
            reason = "进程已退出"
        elif t.get("status") == "active" and t.get("mode") != "exclusive" and is_stale:
            reason = "工作区已干净且超时无心跳"
        if not reason:
            continue
        can_done = t.get("status") == "active" and t.get("mode") != "exclusive" and bool(t.get("scope"))
        if can_done:
            if dirty_set is ...:
                dirty_set = cached_dirty_scope(board)
            if scope_is_clean(t.get("scope") or [], dirty_set):
                mark_auto_done(board, t, reason if "干净" in reason else f"{reason}且工作区已干净", now)
                n += 1
                continue
            if reason == "工作区已干净且超时无心跳":
                continue
        t["status"] = "expired"
        t["closed_at"] = now
        t["updated_at"] = now
        t["result"] = "expired"
        t["expire_reason"] = reason
        t["note"] = ((t.get("note") or "") + f" [自动回收:{reason}]")[:400]
        n += 1
        board.log(f"reap#{t['id']} agent={t.get('agent')} mode={t.get('mode')} why={reason}")
        board._emit("reap", agent=t.get("agent"), task_id=t["id"], outcome="auto_fixed", reason=reason)
    if n:
        board._grant_next_locked()
        board._break_cycles_locked()
    return n


def heal_old_agent_tasks(board, agent: str, project: str, title: str, scope: list[str], now: float) -> int:
    """同一 agent 开启新任务时，自动收尾名下超过 2 分钟无心跳且工作区已干净的旧任务。"""
    cands = [
        t for t in board.state["tasks"]
        if t.get("status") == "active" and t.get("agent") == agent
        and t.get("mode") != "exclusive" and t.get("project") == project
        and (t.get("title") != title or set(t.get("scope") or []) != set(scope))
        and (now - float(t.get("beat_at") or t.get("updated_at") or now)) > 120
    ]
    if not cands:
        return 0
    dirty_set = cached_dirty_scope(board)
    healed = 0
    for ot in cands:
        if scope_is_clean(ot.get("scope") or [], dirty_set):
            mark_auto_done(board, ot, "同agent开启新任务且旧scope已干净", now)
            healed += 1
    if healed:
        board._grant_next_locked()
        board._save(event_type="reap", actor="board", payload={"autoDone": healed})
    return healed


def complete_by_deploy(board, round_id: int, participants: list[dict]) -> int:
    """部署轮次 done 时联动收工：将参与者已覆盖或工作区已干净的 active 任务自动标为 done。"""
    agents = {str(p.get("agent") or "").strip() for p in (participants or []) if p.get("agent")}
    deploy_scopes: list[str] = []
    for p in (participants or []):
        deploy_scopes.extend(p.get("scope") or [])
    if not agents and not deploy_scopes:
        return 0
    from .store import _lock_overlap
    now = time.time()
    with board.lock:
        dirty_set = cached_dirty_scope(board)
        closed_ids = []
        for t in board.state["tasks"]:
            if t.get("status") != "active" or t.get("mode") == "exclusive":
                continue
            if t.get("agent") not in agents:
                continue
            t_scope = t.get("scope") or []
            clean = scope_is_clean(t_scope, dirty_set)
            covered = bool(t_scope and deploy_scopes and _lock_overlap(t_scope, deploy_scopes))
            if clean or covered:
                mark_auto_done(board, t, f"发布#{round_id}完成自动收工", now)
                closed_ids.append(t["id"])
        if closed_ids:
            board._grant_next_locked()
            board._save(event_type="close", actor="deployq", payload={"roundId": round_id, "autoDone": closed_ids})
        return len(closed_ids)
