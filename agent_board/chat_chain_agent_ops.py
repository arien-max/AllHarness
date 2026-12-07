"""Cross-agent wait, parallel subagent fan-out/join, and target discovery for AllHarness."""
from __future__ import annotations

import time
from typing import Any, Callable

from .chat_chain_probes import _make_result, render_template
from .chat_chain_store import redact_text

_MESH_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})
_COLLAB_TERMINAL = frozenset({"completed", "awaiting_acceptance", "rejected", "failed", "cancelled"})
_DEFAULT_COLLAB_ACCEPT = frozenset({"completed", "awaiting_acceptance"})
_DEFAULT_TASK_TARGETS = frozenset({"done", "released", "handed_off", "cancelled"})


def _clean_str_list(val: Any) -> list[str]:
    if isinstance(val, str):
        return [x.strip() for x in val.split(",") if x.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(x or "").strip() for x in val if str(x or "").strip()]
    return []


def normalize_wait_targets(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize explicit `targets` array or shorthand single/multi-target fields."""
    raw_targets = cfg.get("targets")
    items: list[dict[str, Any]] = []
    if isinstance(raw_targets, list) and raw_targets:
        for t in raw_targets:
            if isinstance(t, dict):
                items.append(dict(t))
            elif isinstance(t, str) and ":" in t:
                tp, tid = t.split(":", 1)
                items.append({"type": tp.strip(), "id": tid.strip()})
    else:
        ttype = str(cfg.get("targetType") or cfg.get("type") or "").strip().lower()
        if not ttype:
            if cfg.get("dispatchIds") or cfg.get("dispatchId"):
                ttype = "mesh"
            elif cfg.get("chatId"):
                ttype = "chat"
            elif cfg.get("runId") or cfg.get("roomId"):
                ttype = "collab"
            elif cfg.get("taskId"):
                ttype = "board_task"
        if ttype == "mesh":
            dids = _clean_str_list(cfg.get("dispatchIds") or cfg.get("dispatchId") or cfg.get("targetId") or cfg.get("id"))
            for did in dids:
                items.append({"type": "mesh", "id": did.removeprefix("dispatch:").strip()})
        elif ttype == "chat":
            cid = cfg.get("chatId") or cfg.get("targetId") or cfg.get("id")
            if cid:
                items.append({
                    "type": "chat",
                    "id": str(cid).removeprefix("chat:").strip(),
                    "expectNewTurn": bool(cfg.get("expectNewTurn", False)),
                    "afterMessageId": int(cfg.get("afterMessageId") or 0),
                })
        elif ttype == "collab":
            rid = cfg.get("runId") or cfg.get("roomId") or cfg.get("targetId") or cfg.get("id")
            if rid:
                items.append({
                    "type": "collab",
                    "id": str(rid).strip(),
                    "runId": str(cfg.get("runId") or "").strip(),
                    "roomId": str(cfg.get("roomId") or "").strip(),
                    "acceptStatuses": cfg.get("acceptStatuses"),
                })
        elif ttype == "board_task":
            tid = cfg.get("taskId") or cfg.get("targetId") or cfg.get("id")
            if tid:
                items.append({
                    "type": "board_task",
                    "id": str(tid).removeprefix("#").strip(),
                    "targetStatuses": cfg.get("targetStatuses"),
                })

    normalized: list[dict[str, Any]] = []
    for raw in items:
        tp = str(raw.get("type") or raw.get("targetType") or "chat").strip().lower()
        if tp in ("task", "board"):
            tp = "board_task"
        elif tp in ("room", "collaboration"):
            tp = "collab"
        elif tp in ("dispatch", "subagent"):
            tp = "mesh"
        tid = str(raw.get("id") or raw.get("targetId") or raw.get("runId") or raw.get("roomId") or raw.get("chatId") or raw.get("taskId") or "").strip()
        if tp == "mesh":
            tid = tid.removeprefix("dispatch:").strip()
        elif tp == "chat":
            tid = tid.removeprefix("chat:").strip()
        elif tp == "board_task":
            tid = tid.removeprefix("#").strip()
        if not tid:
            continue
        label = str(raw.get("label") or f"{tp}:{tid}").strip()
        normalized.append({
            "type": tp,
            "id": tid,
            "label": label,
            "expectNewTurn": bool(raw.get("expectNewTurn", False)),
            "afterMessageId": int(raw.get("afterMessageId") or 0),
            "runId": str(raw.get("runId") or "").strip(),
            "roomId": str(raw.get("roomId") or "").strip(),
            "acceptStatuses": tuple(_clean_str_list(raw.get("acceptStatuses"))) or tuple(_DEFAULT_COLLAB_ACCEPT),
            "targetStatuses": tuple(_clean_str_list(raw.get("targetStatuses"))) or tuple(_DEFAULT_TASK_TARGETS),
        })
    return normalized


def _init_target_baselines(board: Any, targets: list[dict[str, Any]]) -> None:
    """Capture baseline message IDs or active room run IDs once when waiting begins."""
    storage = getattr(board, "storage", None)
    for tgt in targets:
        tp = tgt["type"]
        if tp == "chat" and tgt["expectNewTurn"] and not tgt["afterMessageId"] and storage is not None:
            try:
                cid = int(tgt["id"])
                msgs = storage.list_chat_messages(cid, limit=1)
                tgt["afterMessageId"] = int(msgs[-1]["id"]) if msgs else 0
            except Exception:
                tgt["afterMessageId"] = 0
        elif tp == "collab" and not tgt["runId"]:
            try:
                from . import collaboration
                svc = collaboration.manager(board)
                room_id = tgt["roomId"] or tgt["id"]
                runs = svc.store.list("run") if hasattr(svc, "store") else []
                room_runs = [r for r in runs if str(r.get("roomId") or "") == str(room_id)]
                room_runs.sort(key=lambda r: float(r.get("createdAt") or 0), reverse=True)
                active = next((r for r in room_runs if r.get("status") not in _COLLAB_TERMINAL), None)
                chosen = active or (room_runs[0] if room_runs else None)
                if chosen:
                    tgt["runId"] = str(chosen["id"])
                    tgt["roomId"] = str(room_id)
                else:
                    # Fallback: id might itself be a runId
                    by_id = svc.store.get("run", tgt["id"]) if hasattr(svc, "store") else None
                    if by_id:
                        tgt["runId"] = str(by_id["id"])
                        tgt["roomId"] = str(by_id.get("roomId") or "")
            except Exception:
                pass


def _eval_chat_target(board: Any, tgt: dict[str, Any]) -> dict[str, Any]:
    cid = int(tgt["id"])
    storage = getattr(board, "storage", None)
    if storage is None:
        return {"settled": True, "ok": False, "status": "failed", "summary": "storage unavailable", "output": ""}
    chat = storage.get_chat_session(cid)
    if not chat:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"会话 #{cid} 不存在", "output": ""}

    active = False
    chat_mgr = getattr(board, "chat", None)
    if chat_mgr is not None and hasattr(chat_mgr, "_state"):
        try:
            st = chat_mgr._state(cid)
            with st.lock:
                active = bool(st.prompt_active or st.booting)
        except Exception:
            active = False
    chat_status = str(chat.get("status") or "")
    busy = active or chat_status in ("running", "starting")

    after_id = int(tgt.get("afterMessageId") or 0)
    if tgt.get("expectNewTurn"):
        msgs = storage.list_chat_messages_delta(cid, after_id=after_id, limit=50)
        replies = [m for m in msgs if m.get("role") == "assistant" and m.get("kind") == "text"]
        errs = [m for m in msgs if m.get("role") == "system" and m.get("kind") == "error"]
        if busy or (not replies and not errs):
            return {"settled": False, "ok": False, "status": "running", "summary": f"会话 #{cid} 执行中…", "output": ""}
        reply_text = "\n\n".join(str(m.get("content") or "") for m in replies if str(m.get("content") or "").strip()).strip()
        err_text = "\n".join(str(m.get("content") or "") for m in errs).strip()
        is_err = (chat_status == "error" and not reply_text) or (bool(errs) and not reply_text)
        out = err_text if is_err else reply_text
        return {
            "settled": True,
            "ok": not is_err,
            "status": "failed" if is_err else "succeeded",
            "summary": (f"会话 #{cid} 失败: {err_text[:160]}" if is_err else f"会话 #{cid} 完成（{len(reply_text)} 字符）"),
            "output": out[-4000:],
        }

    if busy:
        return {"settled": False, "ok": False, "status": "running", "summary": f"会话 #{cid} 运行中…", "output": ""}
    msgs = storage.list_chat_messages(cid, limit=12)
    replies = [str(m.get("content") or "") for m in msgs if m.get("role") == "assistant" and m.get("kind") == "text"]
    latest = replies[-1].strip() if replies else ""
    is_err = chat_status == "error" and not latest
    err_text = str(chat.get("last_error") or "会话异常")
    return {
        "settled": True,
        "ok": not is_err,
        "status": "failed" if is_err else "succeeded",
        "summary": (f"会话 #{cid} 异常: {err_text[:160]}" if is_err else f"会话 #{cid} 已空闲（{len(latest)} 字符）"),
        "output": (err_text if is_err else latest)[-4000:],
    }


def _eval_mesh_target(board: Any, tgt: dict[str, Any]) -> dict[str, Any]:
    try:
        from . import agent_mesh
        mgr = agent_mesh.mesh_manager(board)
        disp = mgr.get_dispatch(tgt["id"])
    except Exception as exc:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"Mesh 不可用: {exc}", "output": ""}
    if not disp:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"子任务 {tgt['id']} 不存在", "output": ""}
    st = str(disp.get("status") or "")
    label = f"{disp.get('agentName') or tgt['id']} ({disp.get('harness') or 'mesh'})"
    if st not in _MESH_TERMINAL:
        return {"settled": False, "ok": False, "status": st or "running", "summary": f"{label}: {st}", "output": ""}
    ok = st == "completed"
    body = str(disp.get("resultSummary") or disp.get("error") or "").strip()
    return {
        "settled": True,
        "ok": ok,
        "status": "succeeded" if ok else st,
        "summary": f"{label} -> {st}" + (f": {body[:120]}" if body else ""),
        "output": body[-4000:],
    }


def _eval_collab_target(board: Any, tgt: dict[str, Any]) -> dict[str, Any]:
    try:
        from . import collaboration
        svc = collaboration.manager(board)
    except Exception as exc:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"协作模块不可用: {exc}", "output": ""}
    rid = tgt.get("runId") or tgt["id"]
    run = svc.store.get("run", rid) if hasattr(svc, "store") else None
    if not run:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"协作轮次 {rid} 不存在", "output": ""}
    st = str(run.get("status") or "")
    if st not in _COLLAB_TERMINAL:
        return {"settled": False, "ok": False, "status": st or "running", "summary": f"群聊 {run.get('roomId')} ({st})", "output": ""}
    accept = set(tgt.get("acceptStatuses") or _DEFAULT_COLLAB_ACCEPT)
    ok = st in accept
    final_txt = str(run.get("final") or "").strip()
    if not final_txt and isinstance(run.get("results"), dict):
        final_txt = "\n\n".join(f"[{k}] {str(v)[:1000]}" for k, v in run["results"].items())
    if not final_txt:
        final_txt = str(run.get("error") or st)
    verdict = str((run.get("review") or {}).get("verdict") or "")
    return {
        "settled": True,
        "ok": ok,
        "status": st,
        "summary": f"群聊 {run.get('roomId')} -> {st}" + (f" (审计:{verdict})" if verdict else ""),
        "output": final_txt[-4000:],
    }


def _eval_board_task_target(board: Any, tgt: dict[str, Any]) -> dict[str, Any]:
    storage = getattr(board, "storage", None)
    if storage is None:
        return {"settled": True, "ok": False, "status": "failed", "summary": "storage unavailable", "output": ""}
    tid = int(tgt["id"])
    task, msgs, _ = storage.get_task_full(tid)
    if not task:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"任务 #{tid} 不存在", "output": ""}
    st = str(task.get("status") or "")
    targets = set(tgt.get("targetStatuses") or _DEFAULT_TASK_TARGETS)
    if st not in targets:
        return {"settled": False, "ok": False, "status": st, "summary": f"任务 #{tid} ({st})", "output": ""}
    ok = st != "cancelled"
    last_msg = str(msgs[-1].get("text") or "") if msgs else ""
    summary = f"任务 #{tid}《{task.get('title') or ''}》-> {st}"
    out = f"{summary}\n负责人: {task.get('owner') or '-'}\n{last_msg}".strip()
    return {"settled": True, "ok": ok, "status": st, "summary": summary, "output": out[-4000:]}


def _evaluate_target(board: Any, tgt: dict[str, Any]) -> dict[str, Any]:
    tp = tgt["type"]
    try:
        if tp == "chat":
            return _eval_chat_target(board, tgt)
        if tp == "mesh":
            return _eval_mesh_target(board, tgt)
        if tp == "collab":
            return _eval_collab_target(board, tgt)
        if tp == "board_task":
            return _eval_board_task_target(board, tgt)
        return {"settled": True, "ok": False, "status": "failed", "summary": f"未知目标类型: {tp}", "output": ""}
    except Exception as exc:
        return {"settled": True, "ok": False, "status": "failed", "summary": f"探查异常: {exc}", "output": ""}


def _format_targets_tail(evaluated: list[tuple[dict[str, Any], dict[str, Any]]]) -> str:
    blocks: list[str] = []
    for tgt, res in evaluated:
        header = f"## [{tgt['label']}] ({res['status']})"
        body = str(res.get("output") or res.get("summary") or "").strip()
        blocks.append(f"{header}\n{body}" if body else header)
    return redact_text("\n\n".join(blocks))[-12000:]


def wait_agent_targets(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: Any,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Wait for one or more heterogeneous agent targets (chat/mesh/collab/board_task) to settle."""
    cfg = step.get("config") or {}
    board = ctx.get("board")
    if board is None:
        return _make_result(False, "网关上下文缺失，无法等待其他 Agent", error="missing board")
    targets = normalize_wait_targets(cfg)
    if not targets:
        return _make_result(False, "未指定任何要等待的 Agent 目标", error="missing wait targets")

    join_mode = str(cfg.get("joinMode") or cfg.get("waitMode") or "all").strip().lower()
    if join_mode not in ("all", "any"):
        join_mode = "all"
    on_target_failure = str(cfg.get("onTargetFailure") or "fail").strip().lower()
    timeout_sec = max(0.2, min(86400.0, float(cfg.get("timeoutSec") or 1800)))
    interval_sec = max(0.05, min(10.0, float(cfg.get("intervalSec") or 0.35)))
    dispatch_ids = [t["id"] for t in targets if t["type"] == "mesh"]

    _init_target_baselines(board, targets)
    started = time.monotonic()
    started_wall = time.time()
    last_emit = 0.0
    evaluated: list[tuple[dict[str, Any], dict[str, Any]]] = []

    while not cancel_event.is_set():
        evaluated = [(tgt, _evaluate_target(board, tgt)) for tgt in targets]
        settled_cnt = sum(1 for _, r in evaluated if r["settled"])
        failed_cnt = sum(1 for _, r in evaluated if r["settled"] and not r["ok"])
        total_cnt = len(evaluated)
        elapsed = time.monotonic() - started

        done = (settled_cnt >= total_cnt) if join_mode == "all" else (settled_cnt >= 1)
        target_views = [
            {
                "type": tgt["type"],
                "id": tgt["id"],
                "label": tgt["label"],
                "status": res["status"],
                "settled": bool(res["settled"]),
                "ok": bool(res["ok"]),
                "summary": res["summary"][:200],
            }
            for tgt, res in evaluated
        ]
        tail_txt = _format_targets_tail(evaluated)

        now_m = time.monotonic()
        if on_progress is not None and (done or (now_m - last_emit) >= 0.45):
            last_emit = now_m
            ws = {
                "phase": "waiting_agent",
                "joinMode": join_mode,
                "settledCount": settled_cnt,
                "totalCount": total_cnt,
                "targets": target_views,
                "elapsedSec": int(elapsed),
                "timeoutSec": int(timeout_sec),
                "startedAt": started_wall,
                "tail": tail_txt[-3000:],
            }
            if dispatch_ids:
                ws["dispatchIds"] = dispatch_ids
            on_progress(ws)

        if done:
            all_ok = (failed_cnt == 0) if join_mode == "all" else any(r["settled"] and r["ok"] for _, r in evaluated)
            if on_target_failure == "partial" and settled_cnt > 0:
                all_ok = True
            summary = (
                f"等待 {total_cnt} 个 Agent 目标完成（{settled_cnt}/{total_cnt}, {join_mode}）"
                if all_ok else
                f"等待目标中有 {failed_cnt} 项失败（{settled_cnt}/{total_cnt}）"
            )
            return _make_result(
                all_ok,
                summary,
                tail=tail_txt,
                duration_ms=int(elapsed * 1000),
                attempts=1,
                error="" if all_ok else summary,
                extra={"joinMode": join_mode, "targets": target_views, "dispatchIds": dispatch_ids},
            )

        if elapsed >= timeout_sec:
            return _make_result(
                False,
                f"等待其他 Agent 超时（{int(elapsed)}s，已完成 {settled_cnt}/{total_cnt}）",
                tail=tail_txt,
                duration_ms=int(elapsed * 1000),
                error="wait_agent timeout",
                extra={"joinMode": join_mode, "targets": target_views, "dispatchIds": dispatch_ids},
            )

        cancel_event.wait(min(interval_sec, max(0.05, timeout_sec - elapsed)))

    return _make_result(
        False,
        "跨 Agent 等待已取消",
        tail=_format_targets_tail(evaluated),
        duration_ms=int((time.monotonic() - started) * 1000),
        error="cancelled",
        extra={"joinMode": join_mode, "dispatchIds": dispatch_ids},
    )


def dispatch_and_wait_agents(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: Any,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Fan out 1..6 heterogeneous Mesh subagents (idempotent on restart) and optionally join."""
    cfg = step.get("config") or {}
    board = ctx.get("board")
    if board is None:
        return _make_result(False, "网关上下文缺失，无法派发子 Agent", error="missing board")

    wait_mode = str(cfg.get("waitMode") or cfg.get("joinMode") or "all").strip().lower()
    if wait_mode not in ("all", "any", "none"):
        wait_mode = "all"

    existing_ids = _clean_str_list((step.get("waitState") or {}).get("dispatchIds"))
    dispatch_ids: list[str] = [d.removeprefix("dispatch:").strip() for d in existing_ids]

    if not dispatch_ids:
        raw_workers = cfg.get("workers") if isinstance(cfg.get("workers"), list) and cfg.get("workers") else None
        if raw_workers is None:
            raw_workers = [{
                "harness": str(cfg.get("harness") or cfg.get("agent") or "codex").strip(),
                "spec": str(cfg.get("spec") or cfg.get("prompt") or "").strip(),
                "name": str(cfg.get("name") or "").strip(),
                "model": str(cfg.get("model") or "").strip(),
                "effort": str(cfg.get("effort") or "").strip(),
                "permissionMode": str(cfg.get("permissionMode") or "read-only").strip(),
                "isolation": str(cfg.get("isolation") or "shared").strip(),
                "taskId": int(cfg.get("taskId") or 0),
                "cwd": str(cfg.get("cwd") or "").strip(),
                "quantContract": bool(cfg.get("quantContract", False)),
            }]
        workers: list[dict[str, Any]] = []
        for idx, w in enumerate(raw_workers[:6]):
            if not isinstance(w, dict):
                continue
            item = dict(w)
            spec_txt = render_template(str(item.get("spec") or item.get("prompt") or ""), ctx).strip()
            if not spec_txt:
                return _make_result(False, f"第 {idx + 1} 个子 Agent 任务指令不能为空", error="empty worker spec")
            item["spec"] = spec_txt
            if isinstance(item.get("cwd"), str) and item["cwd"].strip():
                item["cwd"] = render_template(item["cwd"], ctx)
            elif ctx.get("cwd"):
                item["cwd"] = ctx["cwd"]
            workers.append(item)
        if not workers:
            return _make_result(False, "没有有效的子 Agent 派发配置", error="empty workers")

        op_id = f"chain:{ctx.get('runId', 0)}:step:{step.get('id', 0)}:att:{step.get('attempt', 1)}"
        try:
            from . import agent_mesh
            mgr = agent_mesh.mesh_manager(board)
            disp_res = mgr.dispatch(
                {"workers": workers, "operationId": op_id},
                actor=str(ctx.get("actor") or "chain"),
            )
            dispatch_ids = [str(d["id"]) for d in (disp_res.get("dispatches") or []) if d.get("id")]
        except Exception as exc:
            return _make_result(False, f"并行子 Agent 派发失败: {exc}", error=str(exc))

        if on_progress is not None:
            on_progress({
                "phase": "waiting_agent",
                "joinMode": wait_mode,
                "settledCount": 0,
                "totalCount": len(dispatch_ids),
                "dispatchIds": dispatch_ids,
                "targets": [{"type": "mesh", "id": d, "label": f"mesh:{d}", "status": "queued", "settled": False, "ok": False, "summary": "queued"} for d in dispatch_ids],
                "elapsedSec": 0,
                "timeoutSec": int(cfg.get("timeoutSec") or 1800),
                "startedAt": time.time(),
            })

    if wait_mode == "none":
        return _make_result(
            True,
            f"已异步派发 {len(dispatch_ids)} 个子 Agent（{', '.join(dispatch_ids)}）",
            tail="dispatchIds:\n" + "\n".join(f"- {d}" for d in dispatch_ids),
            extra={"dispatchIds": dispatch_ids, "waitMode": "none"},
        )

    join_step = dict(step)
    join_cfg = dict(cfg)
    join_cfg["targets"] = [{"type": "mesh", "id": d, "label": f"mesh:{d}"} for d in dispatch_ids]
    join_cfg["joinMode"] = wait_mode
    join_step["config"] = join_cfg
    return wait_agent_targets(join_step, ctx, cancel_event=cancel_event, on_progress=on_progress)


def list_waitable_targets(board: Any) -> dict[str, Any]:
    """Return active/recent waitable chats, mesh dispatches, collab rooms, and board tasks."""
    chats: list[dict[str, Any]] = []
    dispatches: list[dict[str, Any]] = []
    collab_rooms: list[dict[str, Any]] = []
    board_tasks: list[dict[str, Any]] = []

    storage = getattr(board, "storage", None)
    if storage is not None:
        try:
            for c in storage.list_chat_sessions(limit=25, include_closed=False):
                chats.append({
                    "id": int(c["id"]),
                    "title": str(c.get("title") or f"Chat #{c['id']}"),
                    "harness": str(c.get("harness") or ""),
                    "status": str(c.get("status") or ""),
                })
        except Exception:
            pass
        try:
            qres = storage.query_tasks(page=1, page_size=25, include_closed=False)
            for t in (qres.get("tasks") or []):
                board_tasks.append({
                    "id": int(t["id"]),
                    "title": str(t.get("title") or ""),
                    "status": str(t.get("status") or ""),
                    "owner": str(t.get("owner") or ""),
                })
        except Exception:
            pass

    try:
        from . import agent_mesh
        m_st = agent_mesh.mesh_manager(board).status(limit=25)
        for d in (m_st.get("dispatches") or []):
            dispatches.append({
                "id": str(d["id"]),
                "agentName": str(d.get("agentName") or ""),
                "harness": str(d.get("harness") or ""),
                "status": str(d.get("status") or ""),
            })
    except Exception:
        pass

    try:
        from . import collaboration
        svc = collaboration.manager(board)
        cat = svc.summaries(include_archived=False)
        for rm in (cat.get("rooms") or []):
            latest = rm.get("latestRun") or {}
            collab_rooms.append({
                "roomId": str(rm["id"]),
                "name": str(rm.get("name") or rm["id"]),
                "latestRunId": str(latest.get("id") or ""),
                "latestRunStatus": str(latest.get("status") or ""),
            })
    except Exception:
        pass

    return {
        "ok": True,
        "chats": chats,
        "dispatches": dispatches,
        "collabRooms": collab_rooms,
        "boardTasks": board_tasks,
    }
