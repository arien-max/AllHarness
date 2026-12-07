"""High-concurrency multi-task dispatch, out-of-order return aggregation, and parallel executors."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import threading
import time
import uuid
from typing import Any

from . import collaboration_tools, env_compat
from .collaboration_store import EXECUTING_RUN_STATUSES, LIVE_ROOM_RUN_STATUSES, SETTLED_RUN_STATUSES, normalize_lane

DEFAULT_MAX_ROOM_RUNS = 8
DEFAULT_MAX_GLOBAL_WORKERS = 24
DEFAULT_MAX_DAG_WORKERS = 12
MAX_BATCH_TASKS = 32

_PROJ_PROMPT_LOCK = threading.Lock()
_PROJ_PROMPT_CACHE: dict[tuple[int, str], tuple[float, str]] = {}
_PROJ_PROMPT_INFLIGHT: dict[tuple[int, str], threading.Event] = {}


def get_cached_projects_prompt(
    board: Any,
    objective: str = "",
    *,
    bound_project_key: str = "",
    max_chars: int = 2400,
    ttl_sec: float = 20.0,
    timeout_sec: float = 0.4,
) -> str:
    """Singleflight + TTL cached project prompt builder with zero-project fast-path."""
    if board is None:
        return ""
    raw_items: list = []
    storage = getattr(board, "storage", None)
    if storage is not None and hasattr(storage, "list_projects"):
        try:
            raw_items = [x for x in (storage.list_projects() or []) if isinstance(x, dict)]
        except Exception:
            raw_items = []
    if not raw_items:
        hub = getattr(board, "hub", None)
        if hub is not None and hasattr(hub, "list_projects"):
            try:
                res = hub.list_projects()
                if isinstance(res, dict):
                    raw_items = [x for x in (res.get("items") or res.get("projects") or []) if isinstance(x, dict)]
                elif isinstance(res, list):
                    raw_items = [x for x in res if isinstance(x, dict)]
            except Exception:
                raw_items = []
    if not raw_items:
        return ""

    cache_key = (id(board), str(bound_project_key or ""))
    now = time.monotonic()
    stale_val = ""
    wait_ev: threading.Event | None = None
    is_owner = False
    with _PROJ_PROMPT_LOCK:
        hit = _PROJ_PROMPT_CACHE.get(cache_key)
        if hit is not None:
            ts, val = hit
            if (now - ts) < ttl_sec:
                return val
            stale_val = val
        wait_ev = _PROJ_PROMPT_INFLIGHT.get(cache_key)
        if wait_ev is None:
            wait_ev = threading.Event()
            _PROJ_PROMPT_INFLIGHT[cache_key] = wait_ev
            is_owner = True

    if is_owner:
        def _refresh() -> None:
            try:
                from . import project_ai_context
                proj_ctx = project_ai_context.build_global_api_projects_prompt(
                    board,
                    objective,
                    bound_project_key=bound_project_key,
                    include_snapshot=True,
                    max_chars=max_chars,
                )
                prompt_val = str((proj_ctx or {}).get("prompt") or "")
                with _PROJ_PROMPT_LOCK:
                    _PROJ_PROMPT_CACHE[cache_key] = (time.monotonic(), prompt_val)
            except Exception:
                pass
            finally:
                with _PROJ_PROMPT_LOCK:
                    _PROJ_PROMPT_INFLIGHT.pop(cache_key, None)
                wait_ev.set()

        threading.Thread(target=_refresh, name="collab-proj-ctx", daemon=True).start()

    wait_ev.wait(timeout=max(0.05, float(timeout_sec or 0.4)))
    with _PROJ_PROMPT_LOCK:
        hit2 = _PROJ_PROMPT_CACHE.get(cache_key)
        if hit2 is not None:
            return hit2[1]
    return stale_val


def resolve_concurrency_limit(
    env_names: tuple[str, ...],
    module_val: int,
    default_val: int,
    low: int,
    high: int,
) -> int:
    """Resolve concurrency limit: explicit test monkeypatch > env override > default."""
    if int(module_val) != int(default_val):
        return max(low, min(high, int(module_val)))
    if len(env_names) >= 2:
        return env_compat.env_int(env_names[0], env_names[1], default=default_val, minimum=low, maximum=high)
    if env_names:
        return env_compat.env_int(env_names[0], default=default_val, minimum=low, maximum=high)
    return max(low, min(high, int(default_val)))


def max_dag_workers() -> int:
    return env_compat.env_int(
        "ALLHARNESS_COLLAB_MAX_DAG_WORKERS",
        "FLOWOPS_COLLAB_MAX_DAG_WORKERS",
        default=DEFAULT_MAX_DAG_WORKERS,
        minimum=1,
        maximum=16,
    )


def run_parallel_consults(
    service: Any,
    run: dict,
    round_no: int,
    item: dict,
    pending_consults: list[tuple[int, str]],
    base: str,
    ctx_full: str,
    stop: Any,
    started: float,
    *,
    brief_fn: Any,
    brief_limit: int,
) -> None:
    """Execute clarification consults concurrently and persist each result as soon as it arrives."""
    outputs = item.setdefault("consultations", {})
    snap_existing = json.dumps({k: brief_fn(v, brief_limit) for k, v in outputs.items()}, ensure_ascii=False)

    def _consult_one(b_idx: int, idx_c: int, eid: str) -> tuple[str, str]:
        if b_idx > 0:
            time.sleep(min(0.06, 0.015 * b_idx))
        out_c = service._call(
            run,
            eid,
            f"clarify-consult:{round_no}:{idx_c}",
            base
            + ("\n\n" + ctx_full if ctx_full else "")
            + "\n群主澄清问题：" + item["question"]
            + "\n用户补充：" + item["answer"]
            + "\n已有咨询结果（待核验）：" + snap_existing
            + "\n你只负责补充本专业的可核查事实、假设和局限，不决定任务派发、不代替独立审计。",
            stop,
            started,
            label=f"第{round_no}轮专家咨询",
        )
        return eid, out_c

    first_err: BaseException | None = None
    pause_exc: BaseException | None = None
    workers = min(max_dag_workers(), max(1, len(pending_consults)))
    with ThreadPoolExecutor(max_workers=workers) as c_pool:
        c_futs = [c_pool.submit(_consult_one, bi, idx_c, eid) for bi, (idx_c, eid) in enumerate(pending_consults)]
        for cf in as_completed(c_futs):
            try:
                eid, out_c = cf.result()
                with service.lock:
                    outputs[eid] = out_c
                    service._save(run)
            except Exception as exc:
                if type(exc).__name__ == "PauseRun":
                    if pause_exc is None:
                        pause_exc = exc
                elif first_err is None:
                    first_err = exc
    if pause_exc is not None:
        raise pause_exc
    if first_err is not None:
        raise first_err


def run_parallel_repairs(
    service: Any,
    run: dict,
    round_no: int,
    by_expert: dict[str, list[dict]],
    repair_prompt_fn: Any,
    stop: Any,
    started: float,
) -> None:
    """Execute independent expert repairs concurrently, saving each task result immediately on return."""
    def _repair_expert_seq(b_idx: int, expert_tasks: list[dict]) -> None:
        if b_idx > 0:
            time.sleep(min(0.06, 0.015 * b_idx))
        for t_item in expert_tasks:
            out_r = service._call(
                run,
                t_item["expertId"],
                f"repair:{round_no}:{t_item['id']}",
                repair_prompt_fn(t_item),
                stop,
                started,
                label=f"定向返工 第{round_no}轮 {t_item['id']}",
            )
            with service.lock:
                run["results"][t_item["id"]] = out_r
                service._save(run)

    first_err: BaseException | None = None
    pause_exc: BaseException | None = None
    workers = min(max_dag_workers(), max(1, len(by_expert)))
    with ThreadPoolExecutor(max_workers=workers) as r_pool:
        r_futs = [r_pool.submit(_repair_expert_seq, bi, grp) for bi, grp in enumerate(by_expert.values())]
        for rf in as_completed(r_futs):
            try:
                rf.result()
            except Exception as exc:
                if type(exc).__name__ == "PauseRun":
                    if pause_exc is None:
                        pause_exc = exc
                elif first_err is None:
                    first_err = exc
    if pause_exc is not None:
        raise pause_exc
    if first_err is not None:
        raise first_err


def run_parallel_peer_questions(
    service: Any,
    run: dict,
    wave_tasks: list[dict],
    base: str,
    stop: Any,
    started: float,
    *,
    max_ex: int,
    extract_questions_fn: Any,
    extract_highlights_fn: Any,
    build_ledger_fn: Any,
) -> None:
    """Execute independent peer @ questions concurrently via as_completed, then refine blocking tasks."""
    if max_ex <= 0:
        return
    room = run["room"]
    exchanges = run.setdefault("peerExchanges", [])
    seen_fp = {x.get("fingerprint") for x in exchanges if x.get("fingerprint")}
    seen_pairs: set[tuple[str, str]] = set()
    pending_qs: list[dict] = []
    for task in wave_tasks:
        if len(exchanges) + len(pending_qs) >= max_ex:
            break
        from_id = task["expertId"]
        out_text = run["results"].get(task["id"]) or ""
        for q in extract_questions_fn(out_text, from_id, run["team"], room=room, max_items=2):
            if len(exchanges) + len(pending_qs) >= max_ex:
                break
            pair = (from_id, str(q.get("toExpertId") or ""))
            if pair in seen_pairs:
                continue
            fp = q["fingerprint"]
            if fp in seen_fp:
                continue
            seen_pairs.add(pair)
            seen_fp.add(fp)
            pending_qs.append({"task": task, "fromId": from_id, "outText": out_text, "q": q})
    if not pending_qs:
        return

    involved_eids = {item["q"]["toExpertId"] for item in pending_qs}
    involved_eids.update(item["fromId"] for item in pending_qs if item["q"].get("blocking"))
    all_auto = all(
        run["team"][eid]["backend"] == "api"
        or collaboration_tools.resolve_effective_policy(run["team"][eid], room).get("autoApprove")
        for eid in involved_eids
        if eid in run["team"]
    )

    def _emit_ask(item: dict) -> int:
        q = item["q"]
        from_id = item["fromId"]
        to_id = q["toExpertId"]
        to_name = q["toName"]
        with service.lock:
            ex_idx = len(exchanges) + 1
            exchanges.append({
                "id": ex_idx, "fingerprint": q["fingerprint"], "taskId": item["task"]["id"],
                "fromExpertId": from_id, "fromName": run["team"][from_id]["name"],
                "toExpertId": to_id, "toName": to_name,
                "question": q["question"], "answer": "", "blocking": q["blocking"], "at": time.time(),
            })
        service.store.message(
            run["roomId"], from_id, f"@{to_name} {q['question']}", runId=run["id"],
            step="peer-ask", fromAgentId=from_id, toAgentId=to_id, mentionIds=[to_id], blocking=q["blocking"],
        )
        return ex_idx

    def _answer_one(item: dict, ex_idx: int) -> tuple[dict, int, str]:
        q = item["q"]
        from_id = item["fromId"]
        from_name = run["team"][from_id]["name"]
        to_id = q["toExpertId"]
        to_name = q["toName"]
        ledger_block = build_ledger_fn(run.get("ledger"))
        reply = service._call(
            run,
            to_id,
            f"peer:{ex_idx}:{from_id[:8]}:{to_id[:8]}",
            base
            + ("\n当前任务台账：\n" + ledger_block if ledger_block else "")
            + f"\n成员互问（来自 @{from_name}）：{q['question']}"
            + "\n对方原输出摘要：\n" + extract_highlights_fn(item["outText"], limit=1000)
            + "\n请直接针对该问题给出精确、可核验的解答与证据等级（实测/日志/代码推断/猜测），若无法确认请明确说明边界。",
            stop,
            started,
            visible=False,
            label=f"@{to_name} 互问回复",
        )
        service.store.message(
            run["roomId"], to_id, f"@{from_name} {reply}", runId=run["id"],
            step="peer-reply", replyToAgentId=from_id, mentionIds=[from_id],
        )
        with service.lock:
            for rec in exchanges:
                if rec.get("id") == ex_idx:
                    rec["answer"] = reply
                    rec["at"] = time.time()
                    break
            ledger = run.setdefault("ledger", {})
            ledger.setdefault("facts", []).append(
                f"[@{from_name}->@{to_name}] {q['question'][:80]} => {extract_highlights_fn(reply, limit=180)}"
            )
            service._save(run)
        return item, ex_idx, reply

    def _refine_one(item: dict, ex_idx: int, reply: str) -> None:
        task = item["task"]
        from_id = item["fromId"]
        to_id = item["q"]["toExpertId"]
        to_name = item["q"]["toName"]
        from_name = run["team"][from_id]["name"]
        refined = service._call(
            run,
            from_id,
            f"peer-refine:{task['id']}:{ex_idx}",
            base
            + "\n原任务：" + json.dumps(task, ensure_ascii=False)
            + "\n你的上一版输出：\n" + extract_highlights_fn(item["outText"], limit=1400)
            + f"\n已收到 @{to_name} 对你阻塞疑问的回复：\n" + reply
            + "\n请结合该回复直接输出修订后的完整结论与可核验证据。",
            stop,
            started,
            visible=False,
            label=f"{from_name} 吸收互问修订",
        )
        with service.lock:
            run["results"][task["id"]] = refined
            service.store.message(run["roomId"], from_id, refined, runId=run["id"], step="peer-refine", replyToAgentId=to_id)
            service._save(run)

    if len(pending_qs) == 1 or not all_auto:
        for item in pending_qs:
            ex_idx = _emit_ask(item)
            _, _, reply = _answer_one(item, ex_idx)
            if item["q"].get("blocking"):
                _refine_one(item, ex_idx, reply)
        return

    indexed = [(item, _emit_ask(item)) for item in pending_qs]
    by_to: dict[str, list[tuple[dict, int]]] = {}
    for pair in indexed:
        by_to.setdefault(pair[0]["q"]["toExpertId"], []).append(pair)

    blocking_done: list[tuple[dict, int, str]] = []
    first_err: BaseException | None = None
    pause_exc: BaseException | None = None

    def _run_to_group(grp: list[tuple[dict, int]]) -> list[tuple[dict, int, str]]:
        return [_answer_one(it, idx) for it, idx in grp]

    with ThreadPoolExecutor(max_workers=min(max_dag_workers(), len(by_to))) as pool:
        futs = [pool.submit(_run_to_group, grp) for grp in by_to.values()]
        for fut in as_completed(futs):
            try:
                for it, idx, rep in fut.result():
                    if it["q"].get("blocking"):
                        blocking_done.append((it, idx, rep))
            except Exception as exc:
                if type(exc).__name__ == "PauseRun":
                    if pause_exc is None:
                        pause_exc = exc
                elif first_err is None:
                    first_err = exc
    if pause_exc is not None:
        raise pause_exc
    if first_err is not None:
        raise first_err
    if not blocking_done:
        return

    by_from: dict[str, list[tuple[dict, int, str]]] = {}
    for b_item in blocking_done:
        by_from.setdefault(b_item[0]["fromId"], []).append(b_item)

    def _run_from_group(grp: list[tuple[dict, int, str]]) -> None:
        for it, idx, rep in grp:
            _refine_one(it, idx, rep)

    with ThreadPoolExecutor(max_workers=min(max_dag_workers(), len(by_from))) as r_pool:
        r_futs = [r_pool.submit(_run_from_group, grp) for grp in by_from.values()]
        for rf in as_completed(r_futs):
            try:
                rf.result()
            except Exception as exc:
                if type(exc).__name__ == "PauseRun":
                    if pause_exc is None:
                        pause_exc = exc
                elif first_err is None:
                    first_err = exc
    if pause_exc is not None:
        raise pause_exc
    if first_err is not None:
        raise first_err


def submit_batch(service: Any, payload: dict) -> dict[str, Any]:
    """Dispatch a batch of concurrent independent tasks in one atomic API request."""
    if not isinstance(payload, dict):
        raise ValueError("请求必须为 JSON 对象")
    room_id = str(payload.get("roomId") or "").strip()
    if not room_id:
        raise ValueError("缺少 roomId")
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("tasks 必须为非空任务数组")
    if len(raw_tasks) > MAX_BATCH_TASKS:
        raise ValueError(f"单批并发派发最多支持 {MAX_BATCH_TASKS} 个任务")

    raw_batch = str(payload.get("batchId") or "").strip()
    batch_id = normalize_lane(raw_batch) if raw_batch else f"b-{uuid.uuid4().hex[:12]}"
    stop_on_error = bool(payload.get("stopOnError", False))
    total = len(raw_tasks)
    runs: list[dict] = []
    errors: list[dict] = []

    for idx, item in enumerate(raw_tasks):
        if isinstance(item, str):
            item_obj: dict[str, Any] = {"text": item}
        elif isinstance(item, dict):
            item_obj = dict(item)
        else:
            errors.append({"index": idx, "error": "任务项必须为字符串或对象"})
            if stop_on_error:
                raise ValueError("任务项必须为字符串或对象")
            continue

        req_id = str(item_obj.get("requestId") or f"{batch_id}:{idx}").strip()
        sub_payload = {
            "roomId": room_id,
            "requestId": req_id,
            "text": item_obj.get("text") if item_obj.get("text") is not None else item_obj.get("objective") or "",
            "concurrent": True,
            "forceParallelLane": not bool(item_obj.get("lane") or item_obj.get("topicId")),
            "batchId": batch_id,
            "batchIndex": idx,
            "batchTotal": total,
        }
        for opt_k in (
            "lane", "topicId", "mentionId", "mentionIds", "contextRefs",
            "reviewMode", "fileAttachments", "webResearch", "compressionConfig",
        ):
            if opt_k in item_obj and item_obj[opt_k] is not None:
                sub_payload[opt_k] = item_obj[opt_k]
            elif opt_k in payload and payload[opt_k] is not None and opt_k not in ("lane", "topicId"):
                sub_payload[opt_k] = payload[opt_k]
        try:
            run = service.submit(sub_payload)
            runs.append(run)
        except Exception as exc:
            if stop_on_error:
                raise
            errors.append({"index": idx, "requestId": req_id, "error": str(exc)})

    return {
        "batchId": batch_id,
        "roomId": room_id,
        "total": total,
        "submittedCount": len(runs),
        "errorCount": len(errors),
        "runIds": [r["id"] for r in runs],
        "runs": [service._slim_latest_run(r) for r in runs],
        "errors": errors,
    }


def _summarize_run_return(run: dict, include_outputs: bool) -> dict[str, Any]:
    status_val = str(run.get("status") or "")
    settled = status_val in SETTLED_RUN_STATUSES or status_val == "awaiting_user"
    rev = run.get("review") if isinstance(run.get("review"), dict) else None
    tasks = run.get("tasks") if isinstance(run.get("tasks"), list) else []
    results = run.get("results") if isinstance(run.get("results"), dict) else {}
    item: dict[str, Any] = {
        "runId": str(run.get("id") or ""),
        "roomId": str(run.get("roomId") or ""),
        "batchId": str(run.get("batchId") or ""),
        "batchIndex": run.get("batchIndex"),
        "lane": normalize_lane(run),
        "status": status_val,
        "phase": str(run.get("phase") or ""),
        "objective": str(run.get("objective") or ""),
        "settled": settled,
        "createdAt": run.get("createdAt"),
        "updatedAt": run.get("updatedAt"),
        "activeSeconds": round(float(run.get("activeSeconds") or 0.0), 3),
        "evidenceLevel": str(run.get("evidenceLevel") or ""),
        "reviewVerdict": str((rev or {}).get("verdict") or ""),
        "error": str(run.get("error") or ""),
        "tasksCount": len(tasks),
        "completedTasksCount": sum(1 for v in results.values() if v),
    }
    if include_outputs:
        item["final"] = str(run.get("final") or "")
        item["results"] = dict(results)
        if rev is not None:
            item["review"] = {
                "verdict": rev.get("verdict") or "",
                "findings": list(rev.get("findings") or [])[:12],
                "limitations": list(rev.get("limitations") or [])[:12],
            }
    return item


def build_batch_status(
    service: Any,
    *,
    batch_id: str = "",
    run_ids: list[str] | None = None,
    room_id: str = "",
    include_outputs: bool = True,
    limit: int = 32,
) -> dict[str, Any]:
    """Aggregate structured multi-task return status and outputs across concurrent runs."""
    lim = max(1, min(64, int(limit or 32)))
    bid = str(batch_id or "").strip()
    rid = str(room_id or "").strip()
    rids = [str(x).strip() for x in (run_ids or ()) if str(x or "").strip()]

    if bid:
        raw_runs = service.store.runs_by_batch(bid, room_id=rid, limit=lim)
    elif rids:
        raw_runs = service.store.runs_by_ids(rids, room_id=rid)
    elif rid:
        live = service.store.runs_in_room_by_statuses(rid, LIVE_ROOM_RUN_STATUSES, limit=lim)
        pending_acc = service.store.runs_in_room_by_statuses(rid, ("awaiting_acceptance",), limit=lim)
        seen_ids = {r["id"] for r in live}
        raw_runs = list(live)
        for r in pending_acc:
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                raw_runs.append(r)
        if len(raw_runs) < lim:
            recent = service.store.runs(room_id=rid, limit=lim)
            for r in recent:
                if r["id"] not in seen_ids:
                    seen_ids.add(r["id"])
                    raw_runs.append(r)
                    if len(raw_runs) >= lim:
                        break
    else:
        raw_runs = []

    items = [_summarize_run_return(r, include_outputs=include_outputs) for r in raw_runs[:lim]]
    running_cnt = sum(1 for x in items if x["status"] in EXECUTING_RUN_STATUSES)
    awaiting_acc_cnt = sum(1 for x in items if x["status"] == "awaiting_acceptance")
    completed_cnt = sum(1 for x in items if x["status"] == "completed")
    failed_cnt = sum(1 for x in items if x["status"] in ("failed", "rejected", "interrupted"))
    cancelled_cnt = sum(1 for x in items if x["status"] == "cancelled")
    waiting_input_cnt = sum(1 for x in items if x["status"] == "awaiting_user")
    settled_cnt = sum(1 for x in items if x["settled"])
    total = len(items)
    return {
        "batchId": bid,
        "roomId": rid or (items[0]["roomId"] if items else ""),
        "total": total,
        "runningCount": running_cnt,
        "settledCount": settled_cnt,
        "completedCount": completed_cnt,
        "awaitingAcceptanceCount": awaiting_acc_cnt,
        "failedCount": failed_cnt,
        "cancelledCount": cancelled_cnt,
        "waitingInputCount": waiting_input_cnt,
        "allSettled": total > 0 and running_cnt == 0,
        "items": items,
    }


def wait_batch_status(
    service: Any,
    *,
    batch_id: str = "",
    run_ids: list[str] | None = None,
    room_id: str = "",
    include_outputs: bool = True,
    wait_sec: float = 0.0,
    wait_mode: str = "any",
    since_settled: int | None = None,
    since_seq: int = 0,
    limit: int = 32,
) -> dict[str, Any]:
    """Event-driven long-poll for out-of-order multi-task returns without polling loops."""
    eff_wait = max(0.0, min(25.0, float(wait_sec or 0.0)))
    mode = "all" if str(wait_mode or "").strip().lower() == "all" else "any"
    bus = getattr(service.board, "stream_bus", None)

    watermark = bus.seq if bus is not None else 0
    if since_seq > 0 and bus is not None and since_seq < watermark:
        watermark = int(since_seq)
    snap = build_batch_status(
        service, batch_id=batch_id, run_ids=run_ids, room_id=room_id, include_outputs=include_outputs, limit=limit
    )
    snap["streamSeq"] = bus.seq if bus is not None else 0
    snap["timedOut"] = False

    if eff_wait <= 0.0 or snap["total"] == 0 or snap["allSettled"]:
        return snap
    if mode == "any" and since_settled is not None and snap["settledCount"] > int(since_settled):
        return snap

    init_sig = [(it["runId"], it["status"], it["updatedAt"]) for it in snap["items"]]
    init_settled = snap["settledCount"]
    watch_rooms = {f"room:{it['roomId']}" for it in snap["items"] if it.get("roomId")}
    if room_id:
        watch_rooms.add(f"room:{room_id}")
    channels = watch_rooms or None

    deadline = time.monotonic() + eff_wait
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            snap["streamSeq"] = bus.seq if bus is not None else 0
            snap["timedOut"] = True
            return snap
        if bus is not None:
            new_seq, _items = bus.wait(watermark, channels=channels, timeout=min(rem, 1.5))
            watermark = max(watermark, int(new_seq))
        else:
            time.sleep(min(rem, 0.25))
        snap = build_batch_status(
            service, batch_id=batch_id, run_ids=run_ids, room_id=room_id, include_outputs=include_outputs, limit=limit
        )
        snap["streamSeq"] = bus.seq if bus is not None else 0
        if snap["allSettled"]:
            snap["timedOut"] = False
            return snap
        if mode == "any":
            if snap["settledCount"] > init_settled:
                snap["timedOut"] = False
                return snap
            if since_settled is None:
                cur_sig = [(it["runId"], it["status"], it["updatedAt"]) for it in snap["items"]]
                if cur_sig != init_sig:
                    snap["timedOut"] = False
                    return snap
