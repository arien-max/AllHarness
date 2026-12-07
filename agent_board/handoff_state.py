"""Task handoff state derivation & topology augmentation for Agent Board.

Derives unified handoff & currentExecutor views across three real-world shapes:
  A) Formal takeover via `continuedFrom` (e.g. #558 taking over #554);
  B) Origin task superseded by a `continued_from` successor (#554 -> #558);
  C) In-flight cross-client ACP/CLI chat session attached to a task (e.g. #554 -> Chat #32 Devin),
     or explicit `assignee` pending takeover.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .client_family import client_family


def _canonical_harness(raw: Any, actor: str = "") -> str:
    val = str(raw or "").strip().lower()
    aliases = {
        "claude": "claude-code",
        "claudecode": "claude-code",
        "gemini": "gemini-cli",
        "geminicli": "gemini-cli",
        "agy-cli": "agy",
        "agycli": "agy",
        "antigravity-cli": "agy",
        "chatgpt": "codex",
        "openai": "codex",
        "devincli": "devin",
        "deepseek": "deepseek-harness",
        "mimo": "mimo-harness",
    }
    if val in aliases:
        return aliases[val]
    if val:
        return val
    low_actor = str(actor or "").strip().lower()
    if low_actor in ("operator", "gateway-operator", "console", "cockpit", "board-console"):
        return "console"
    fam = client_family(actor=actor)
    return "" if fam == "other" else fam


def _task_origin(task: dict[str, Any], agents_map: dict[str, dict[str, Any]] | None = None) -> tuple[str, str, str]:
    agent = str(task.get("agent") or "")
    client = task.get("client") or {}
    harness = _canonical_harness(task.get("activeHarness") or client.get("harness"), agent)
    model = str(client.get("model") or "")
    if not model and agents_map and agent in agents_map:
        model = str(agents_map[agent].get("model") or "")
    return harness, agent, model


def _load_db_context(
    storage: Any, task_ids: list[int], parent_ids: list[int]
) -> tuple[dict[int, list[dict]], dict[int, dict], dict[int, list[dict]], dict[str, dict]]:
    chats_by_task: dict[int, list[dict]] = {}
    parents_by_id: dict[int, dict] = {}
    children_by_parent: dict[int, list[dict]] = {}
    agents_map: dict[str, dict] = {}
    conn = getattr(storage, "conn", None)
    db_lock = getattr(storage, "_db_lock", None)
    if conn is None or db_lock is None:
        return chats_by_task, parents_by_id, children_by_parent, agents_map

    clean_tids = sorted({int(x) for x in task_ids if x})
    clean_pids = sorted({int(x) for x in parent_ids if x})
    try:
        with db_lock:
            for row in conn.execute("SELECT name, harness, model, label FROM agents").fetchall():
                agents_map[str(row["name"])] = {
                    "name": str(row["name"]),
                    "harness": str(row["harness"] or ""),
                    "model": str(row["model"] or ""),
                    "label": str(row["label"] or ""),
                }
            if clean_tids:
                ph = ",".join("?" for _ in clean_tids)
                sql = (
                    f"SELECT c.id, c.task_id, c.harness, c.model, c.status, c.title, c.updated_at, "
                    f"COUNT(m.id) AS msg_count "
                    f"FROM chat_sessions c LEFT JOIN chat_messages m ON m.chat_id = c.id "
                    f"WHERE c.task_id IN ({ph}) "
                    f"GROUP BY c.id ORDER BY c.updated_at DESC, c.id DESC"
                )
                for r in conn.execute(sql, clean_tids).fetchall():
                    tid = int(r["task_id"] or 0)
                    chats_by_task.setdefault(tid, []).append({
                        "id": int(r["id"]),
                        "taskId": tid,
                        "harness": str(r["harness"] or ""),
                        "model": str(r["model"] or ""),
                        "status": str(r["status"] or ""),
                        "title": str(r["title"] or ""),
                        "updatedAt": r["updated_at"],
                        "messageCount": int(r["msg_count"] or 0),
                    })
                child_sql = (
                    f"SELECT id, agent, assignee, title, status, project, harness, active_harness, "
                    f"client_json, continued_from, updated_at FROM tasks WHERE continued_from IN ({ph}) ORDER BY id DESC"
                )
                for r in conn.execute(child_sql, clean_tids).fetchall():
                    parent_id = int(r["continued_from"] or 0)
                    cjson = {}
                    try:
                        cjson = json.loads(r["client_json"] or "{}") if r["client_json"] else {}
                    except ValueError:
                        cjson = {}
                    children_by_parent.setdefault(parent_id, []).append({
                        "id": int(r["id"]),
                        "agent": str(r["agent"] or ""),
                        "assignee": str(r["assignee"] or ""),
                        "title": str(r["title"] or ""),
                        "status": str(r["status"] or ""),
                        "project": str(r["project"] or ""),
                        "activeHarness": str(r["active_harness"] or r["harness"] or cjson.get("harness") or ""),
                        "client": cjson,
                        "updatedAt": r["updated_at"],
                    })
            if clean_pids:
                ph = ",".join("?" for _ in clean_pids)
                p_sql = (
                    f"SELECT id, agent, assignee, title, status, project, harness, active_harness, "
                    f"client_json, continued_from, updated_at FROM tasks WHERE id IN ({ph})"
                )
                for r in conn.execute(p_sql, clean_pids).fetchall():
                    cjson = {}
                    try:
                        cjson = json.loads(r["client_json"] or "{}") if r["client_json"] else {}
                    except ValueError:
                        cjson = {}
                    parents_by_id[int(r["id"])] = {
                        "id": int(r["id"]),
                        "agent": str(r["agent"] or ""),
                        "assignee": str(r["assignee"] or ""),
                        "title": str(r["title"] or ""),
                        "status": str(r["status"] or ""),
                        "project": str(r["project"] or ""),
                        "activeHarness": str(r["active_harness"] or r["harness"] or cjson.get("harness") or ""),
                        "client": cjson,
                        "updatedAt": r["updated_at"],
                    }
    except sqlite3.Error:
        pass
    return chats_by_task, parents_by_id, children_by_parent, agents_map


def _pick_takeover_chat(
    chats: list[dict], from_harness: str, assignee: str
) -> dict | None:
    from_fam = client_family(from_harness) if from_harness else ""
    assign_fam = client_family(actor=assignee) if assignee else ""
    candidates = []
    for c in chats or []:
        ch = _canonical_harness(c.get("harness"))
        if not ch:
            continue
        cfam = client_family(ch)
        is_cross = (from_fam and cfam != from_fam) or (assign_fam and assign_fam != "other" and cfam == assign_fam)
        if not is_cross:
            continue
        running = bool(c.get("running") or c.get("booting") or c.get("status") in ("running", "starting", "booting"))
        msgs = int(c.get("messageCount") or 0)
        candidates.append((1 if running else 0, 1 if msgs > 0 else 0, msgs, int(c.get("id") or 0), c))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[:4], reverse=True)
    return candidates[0][4]


def _resolve_agent_name(target_harness: str, assignee: str, agents_map: dict[str, dict]) -> str:
    if assignee:
        return assignee
    tfam = client_family(target_harness)
    for name, rec in agents_map.items():
        if client_family(rec.get("harness"), actor=name) == tfam:
            return name
    return target_harness


def build_task_handoff(
    task: dict[str, Any],
    chats: list[dict] | None = None,
    *,
    parent_task: dict[str, Any] | None = None,
    child_tasks: list[dict[str, Any]] | None = None,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Build normalized handoff metadata for a task (or None if not handed off)."""
    agents_map = agents_map or {}
    tid = int(task.get("id") or 0)
    cur_harness, cur_agent, cur_model = _task_origin(task, agents_map)
    assignee = str(task.get("assignee") or "").strip()

    # Shape A: formal takeover task via continuedFrom (e.g. #558 continued from #554)
    if parent_task:
        from_h, from_a, from_m = _task_origin(parent_task, agents_map)
        to_h, to_a, to_m = cur_harness, cur_agent, cur_model
        if from_a and to_a and (from_a != to_a or client_family(from_h) != client_family(to_h)):
            status = "executing" if task.get("status") == "active" else "handed_off"
            best_chat = _pick_takeover_chat(chats or [], from_h, to_a)
            if best_chat and not to_m:
                to_m = str(best_chat.get("model") or "")
            return {
                "active": True,
                "kind": "takeover",
                "status": status,
                "fromTaskId": int(parent_task.get("id") or 0),
                "toTaskId": tid,
                "fromHarness": from_h,
                "fromAgent": from_a,
                "fromModel": from_m,
                "toHarness": to_h,
                "toAgent": to_a,
                "toModel": to_m,
                "chatId": int(best_chat.get("id") or 0) if best_chat else 0,
                "chatStatus": str(best_chat.get("status") or "") if best_chat else "",
                "chatMessageCount": int(best_chat.get("messageCount") or 0) if best_chat else 0,
                "updatedAt": str(task.get("updatedAt") or ""),
                "summary": f"{from_h or from_a} → {to_h or to_a} 接管续作 (#{parent_task.get('id')}→#{tid})",
            }

    # Shape B: origin task superseded by a child task (e.g. #554 -> #558)
    if child_tasks:
        child = next((c for c in child_tasks if c.get("status") == "active"), child_tasks[0])
        to_h, to_a, to_m = _task_origin(child, agents_map)
        if to_a and (to_a != cur_agent or client_family(to_h) != client_family(cur_harness)):
            status = "executing" if child.get("status") == "active" else "handed_off"
            return {
                "active": True,
                "kind": "superseded",
                "status": status,
                "fromTaskId": tid,
                "toTaskId": int(child.get("id") or 0),
                "fromHarness": cur_harness,
                "fromAgent": cur_agent,
                "fromModel": cur_model,
                "toHarness": to_h,
                "toAgent": to_a,
                "toModel": to_m,
                "chatId": 0,
                "chatStatus": str(child.get("status") or ""),
                "chatMessageCount": 0,
                "updatedAt": str(task.get("updatedAt") or ""),
                "summary": f"{cur_harness or cur_agent} → {to_h or to_a} 已接管 (#{tid}→#{child.get('id')})",
            }

    # Shape C: cross-client chat session on the same task (e.g. #554 + Devin Chat #32)
    best_chat = _pick_takeover_chat(chats or [], cur_harness, assignee)
    if best_chat:
        to_h = _canonical_harness(best_chat.get("harness"))
        to_m = str(best_chat.get("model") or "")
        to_a = _resolve_agent_name(to_h, assignee, agents_map)
        running = bool(best_chat.get("running") or best_chat.get("status") in ("running", "starting", "booting"))
        msgs = int(best_chat.get("messageCount") or 0)
        status = "executing" if running else ("handed_off" if msgs > 0 else "assigned")
        return {
            "active": True,
            "kind": "chat",
            "status": status,
            "fromTaskId": tid,
            "toTaskId": tid,
            "fromHarness": cur_harness,
            "fromAgent": cur_agent,
            "fromModel": cur_model,
            "toHarness": to_h,
            "toAgent": to_a,
            "toModel": to_m,
            "chatId": int(best_chat.get("id") or 0),
            "chatStatus": str(best_chat.get("status") or ""),
            "chatMessageCount": msgs,
            "updatedAt": str(best_chat.get("updatedAt") or task.get("updatedAt") or ""),
            "summary": f"{cur_harness or cur_agent} → {to_h} (Chat #{best_chat.get('id')})",
        }

    # Shape D: explicit assignee pointing to a different client/agent
    if assignee and assignee != cur_agent:
        to_h = _canonical_harness("", assignee)
        if to_h and client_family(to_h) != client_family(cur_harness):
            to_m = str((agents_map.get(assignee) or {}).get("model") or "")
            return {
                "active": True,
                "kind": "assigned",
                "status": "assigned",
                "fromTaskId": tid,
                "toTaskId": tid,
                "fromHarness": cur_harness,
                "fromAgent": cur_agent,
                "fromModel": cur_model,
                "toHarness": to_h,
                "toAgent": assignee,
                "toModel": to_m,
                "chatId": 0,
                "chatStatus": "",
                "chatMessageCount": 0,
                "updatedAt": str(task.get("updatedAt") or ""),
                "summary": f"{cur_harness or cur_agent} → {assignee} (待接管)",
            }
    return None


def _attach_task_fields(
    task: dict[str, Any], handoff: dict[str, Any] | None, agents_map: dict[str, dict[str, Any]]
) -> None:
    harness, agent, model = _task_origin(task, agents_map)
    if handoff and handoff.get("active"):
        task["handoff"] = handoff
        task["currentExecutor"] = {
            "harness": handoff.get("toHarness") or harness,
            "model": handoff.get("toModel") or model,
            "agent": handoff.get("toAgent") or agent,
            "chatId": int(handoff.get("chatId") or 0),
            "status": str(handoff.get("status") or ""),
        }
    else:
        task["handoff"] = None
        task["currentExecutor"] = {
            "harness": harness,
            "model": model,
            "agent": agent,
            "chatId": 0,
            "status": str(task.get("status") or ""),
        }


def enrich_tasks_with_handoff(tasks: list[dict[str, Any]], storage: Any) -> list[dict[str, Any]]:
    """Attach `handoff` and `currentExecutor` to a list of task dicts in one batch query."""
    if not tasks:
        return tasks
    tids = [int(t.get("id") or 0) for t in tasks if t.get("id")]
    pids = [int(t.get("continuedFrom") or 0) for t in tasks if t.get("continuedFrom")]
    chats_by_task, parents_by_id, children_by_parent, agents_map = _load_db_context(storage, tids, pids)
    for t in tasks:
        tid = int(t.get("id") or 0)
        pid = int(t.get("continuedFrom") or 0)
        h = build_task_handoff(
            t,
            chats_by_task.get(tid, []),
            parent_task=parents_by_id.get(pid),
            child_tasks=children_by_parent.get(tid),
            agents_map=agents_map,
        )
        _attach_task_fields(t, h, agents_map)
    return tasks


def enrich_task_detail(task_view: dict[str, Any], chats: list[dict[str, Any]], storage: Any) -> dict[str, Any]:
    """Attach `handoff` and `currentExecutor` to a single task detail view."""
    if not task_view:
        return task_view
    tid = int(task_view.get("id") or 0)
    pid = int(task_view.get("continuedFrom") or 0)
    _, parents_by_id, children_by_parent, agents_map = _load_db_context(storage, [tid] if tid else [], [pid] if pid else [])
    h = build_task_handoff(
        task_view,
        chats or [],
        parent_task=parents_by_id.get(pid),
        child_tasks=children_by_parent.get(tid),
        agents_map=agents_map,
    )
    _attach_task_fields(task_view, h, agents_map)
    return task_view


def augment_cockpit_handoffs(data: dict[str, Any], storage: Any) -> dict[str, Any]:
    """Enrich cockpit snapshot with `handoffs` edges and topology agent/link nodes."""
    import time as _time
    from datetime import datetime as _dt

    tasks = list(data.get("tasks") or [])
    queue = list(data.get("queue") or [])
    recent_raw = list(data.get("recent") or [])
    all_live = tasks + queue
    enrich_tasks_with_handoff(all_live, storage)

    # Also enrich recent takeover/superseded tasks within the last 30 minutes so
    # recently completed cross-client handoffs remain visible in the topology.
    recent_handoffs: list[dict[str, Any]] = []
    now_ts = _time.time()
    for rt in recent_raw[-8:]:
        if not (rt.get("continuedFrom") or rt.get("assignee")):
            continue
        upd = str(rt.get("closedAt") or rt.get("updatedAt") or "").strip()
        try:
            ts = _dt.fromisoformat(upd).timestamp() if upd else 0.0
        except ValueError:
            ts = 0.0
        if ts and (now_ts - ts) <= 1800.0:
            recent_handoffs.append(rt)
    if recent_handoffs:
        enrich_tasks_with_handoff(recent_handoffs, storage)

    agents_by_name: dict[str, dict[str, Any]] = {
        str(a.get("name")): a for a in (data.get("agents") or []) if a.get("name")
    }
    links_set: set[tuple[str, str]] = {
        (str(l.get("agent")), str(l.get("project")))
        for l in (data.get("links") or []) if l.get("agent") and l.get("project")
    }
    links = list(data.get("links") or [])
    handoffs: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, int]] = set()
    seen_pairs: set[tuple[str, str]] = set()

    def _ensure_agent(name: str, harness: str, model: str, project: str, tid: int, role: str, active_inc: int) -> None:
        if not name:
            return
        row = agents_by_name.get(name)
        if row is None:
            row = {
                "name": name,
                "label": "",
                "model": model,
                "harness": harness,
                "modelSource": "handoff" if model else "",
                "modelEvidence": "",
                "modelUpdatedAt": "",
                "active": active_inc,
                "waiting": 0,
                "locks": 0,
                "stale": 0,
                "projects": [project] if project else [],
                "modules": [],
                "taskIds": [tid] if tid else [],
                "scopeCount": 0,
                "lastSeen": None,
                "busy": active_inc > 0,
            }
            agents_by_name[name] = row
            data.setdefault("agents", []).append(row)
        else:
            if harness and not row.get("harness"):
                row["harness"] = harness
            if model and not row.get("model"):
                row["model"] = model
            if project and project not in (row.get("projects") or []):
                row.setdefault("projects", []).append(project)
            if tid and tid not in (row.get("taskIds") or []):
                row.setdefault("taskIds", []).append(tid)
            if active_inc > 0 and not row.get("busy"):
                row["busy"] = True
        row["handoffActive"] = True
        if role == "takeover":
            row["handoffRole"] = "takeover"
        elif not row.get("handoffRole"):
            row["handoffRole"] = role
        htids = row.setdefault("handoffTaskIds", [])
        if tid and tid not in htids:
            htids.append(tid)
        if project and (name, project) not in links_set:
            links_set.add((name, project))
            links.append({"agent": name, "project": project, "tasks": int(row.get("active") or 0), "locks": 0, "stale": 0})

    for is_recent, bucket in ((False, all_live), (True, recent_handoffs)):
        for task in bucket:
            h = task.get("handoff")
            if not isinstance(h, dict) or not h.get("active"):
                continue
            tid = int(task.get("id") or 0)
            project = str(task.get("project") or data.get("defaultProject") or "")
            from_a = str(h.get("fromAgent") or "")
            to_a = str(h.get("toAgent") or "")
            edge_key = (from_a, to_a, tid)
            if not from_a or not to_a or from_a == to_a or edge_key in seen_edges:
                continue
            if is_recent and (from_a, to_a) in seen_pairs:
                continue
            seen_edges.add(edge_key)
            seen_pairs.add((from_a, to_a))
            _ensure_agent(from_a, str(h.get("fromHarness") or ""), str(h.get("fromModel") or ""), project, int(h.get("fromTaskId") or tid), "origin", 0)
            _ensure_agent(to_a, str(h.get("toHarness") or ""), str(h.get("toModel") or ""), project, tid, "takeover", 0 if is_recent else 1)
            handoffs.append({
                "taskId": tid,
                "fromTaskId": int(h.get("fromTaskId") or tid),
                "toTaskId": int(h.get("toTaskId") or tid),
                "taskTitle": str(task.get("title") or ""),
                "project": project,
                "fromAgent": from_a,
                "fromHarness": str(h.get("fromHarness") or ""),
                "fromModel": str(h.get("fromModel") or ""),
                "toAgent": to_a,
                "toHarness": str(h.get("toHarness") or ""),
                "toModel": str(h.get("toModel") or ""),
                "status": str(h.get("status") or "handed_off"),
                "chatId": int(h.get("chatId") or 0),
                "chatStatus": str(h.get("chatStatus") or ""),
                "recent": is_recent,
                "summary": str(h.get("summary") or ""),
            })

    data["links"] = links
    data["handoffs"] = handoffs
    return data


def plan_provider_transition(current: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """5-way transition policy for mid-thread model/provider switches (T3 Code pattern).

    Returns ``transition`` in ``{'reuse', 'switch_model_in_session',
    'restart_and_resume', 'create_with_handoff', 'reject'}``.
    """
    cur_h = _canonical_harness(str(current.get("harness") or ""))
    tgt_h = _canonical_harness(str(target.get("harness") or ""))
    if not tgt_h:
        return {"transition": "reject", "reason": "missing_target_harness", "requiresHandoff": False}

    cur_model = str(current.get("model") or "").strip()
    tgt_model = str(target.get("model") or "").strip()
    cur_cwd = str(current.get("cwd") or "").replace("\\", "/").rstrip("/").lower()
    tgt_cwd = str(target.get("cwd") or current.get("cwd") or "").replace("\\", "/").rstrip("/").lower()
    cur_sid = str(current.get("sessionId") or "").strip()
    runtime_changed = bool(target.get("runtimeChanged"))
    workspace_changed = bool(cur_cwd and tgt_cwd and cur_cwd != tgt_cwd)

    if cur_h != tgt_h:
        return {
            "transition": "create_with_handoff",
            "reason": f"driver_changed:{cur_h}->{tgt_h}",
            "requiresHandoff": True,
        }
    if not cur_sid:
        return {
            "transition": "create_with_handoff",
            "reason": "no_continuation_key",
            "requiresHandoff": True,
        }
    if workspace_changed or runtime_changed:
        return {
            "transition": "restart_and_resume",
            "reason": "workspace_or_runtime_changed",
            "requiresHandoff": False,
        }
    if cur_model != tgt_model:
        return {
            "transition": "switch_model_in_session",
            "reason": "model_changed_same_continuation",
            "requiresHandoff": False,
        }
    return {"transition": "reuse", "reason": "identical_session", "requiresHandoff": False}
