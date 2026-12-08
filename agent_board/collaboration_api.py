from __future__ import annotations

from collections import OrderedDict
import json
import threading
import time

from . import extensions
from .collaboration import manager
from .collaboration_store import Conflict

_API_CACHE_LOCK = threading.Lock()
_API_RESP_CACHE: OrderedDict[tuple, tuple[float, bytes]] = OrderedDict()
_API_CACHE_MAX = 48
_SHORT_TTL_SEC = 6.0
_PREWARM_LOCK = threading.Lock()
_PREWARM_INFLIGHT: set[tuple] = set()

_REV_EXACT_ROUTES = frozenset({
    "/_board/api/collaboration",
    "/_board/api/collaboration/room",
    "/_board/api/collaboration/summaries",
    "/_board/api/collaboration/runs",
    "/_board/api/collaboration/memory",
})
_SHORT_TTL_ROUTES = frozenset({
    "/_board/api/collaboration/options",
    "/_board/api/collaboration/mcp/servers",
    "/_board/api/collaboration/skills",
    "/_board/api/collaboration/web-search/config",
})


def _clear_api_cache(board_id: int | None = None) -> None:
    with _API_CACHE_LOCK:
        if board_id is None:
            _API_RESP_CACHE.clear()
            return
        for k in [key for key in _API_RESP_CACHE if key[0] == board_id]:
            _API_RESP_CACHE.pop(k, None)


def _encode_json(data) -> bytes:
    try:
        return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except ValueError:
        return json.dumps(_sanitize_json_numbers(data), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _json_headers(length: int) -> dict[str, str]:
    return {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "Content-Length": str(length),
    }


def _state_sig(service, room_id: str = ""):
    if hasattr(service, "has_active_workers"):
        if service.has_active_workers(room_id):
            return None
    elif getattr(service, "workers", None):
        return None
    if room_id:
        try:
            from . import compaction_core
            prog = compaction_core.get_compaction_progress(room_id)
            if isinstance(prog, dict) and prog.get("status") in ("running", "queued"):
                return None
            live_st = getattr(service, "live_state", None)
            if live_st is not None and live_st.snapshot_room(room_id):
                return None
        except Exception:
            pass
    store = getattr(service, "store", None)
    g_rev = store.global_rev() if (store is not None and hasattr(store, "global_rev")) else 0
    r_rev = store.room_rev(room_id) if (room_id and store is not None and hasattr(store, "room_rev")) else 0
    live_rev = getattr(service, "live_state_rev", None)
    if live_rev is None and store is not None:
        live_rev = getattr(store, "live_state_rev", None)
    return (g_rev, r_rev, live_rev)


def _extract_room_id(route: str, query: dict) -> str:
    if route == "/_board/api/collaboration/room":
        return str(query.get("id", [""])[0] or "")
    if route in ("/_board/api/collaboration", "/_board/api/collaboration/runs", "/_board/api/collaboration/memory"):
        return str(query.get("roomId", [""])[0] or "")
    return ""


def _cache_get(key: tuple, ttl_sec: float | None):
    with _API_CACHE_LOCK:
        hit = _API_RESP_CACHE.get(key)
        if hit is None:
            return None
        ts, payload = hit
        if ttl_sec is not None and (time.monotonic() - ts) > ttl_sec:
            _API_RESP_CACHE.pop(key, None)
            return None
        _API_RESP_CACHE.move_to_end(key)
        return payload


def _cache_put(key: tuple, payload: bytes) -> None:
    with _API_CACHE_LOCK:
        _API_RESP_CACHE[key] = (time.monotonic(), payload)
        _API_RESP_CACHE.move_to_end(key)
        while len(_API_RESP_CACHE) > _API_CACHE_MAX:
            _API_RESP_CACHE.popitem(last=False)


def _schedule_prewarm(board, service, rooms: list[dict], active_room_id: str, limit: int) -> None:
    store = getattr(service, "store", None)
    g_rev = store.global_rev() if (store is not None and hasattr(store, "global_rev")) else 0
    pw_key = (id(board), g_rev)
    with _PREWARM_LOCK:
        if pw_key in _PREWARM_INFLIGHT:
            return
        _PREWARM_INFLIGHT.add(pw_key)

    def _run():
        try:
            sig_opt = _state_sig(service, "")
            if sig_opt is not None:
                opt_key = (id(board), "/_board/api/collaboration/options", (), sig_opt)
                if _cache_get(opt_key, _SHORT_TTL_SEC) is None:
                    _cache_put(opt_key, _encode_json(dict(ok=True, **service.options())))
            for rm in (rooms or [])[:3]:
                rid = str((rm or {}).get("id") or "")
                if not rid or rid == active_room_id:
                    continue
                sig_r = _state_sig(service, rid)
                if sig_r is None:
                    continue
                q_t = (("id", (rid,)), ("limit", (str(limit),)), ("tail", ("1",)))
                r_key = (id(board), "/_board/api/collaboration/room", q_t, sig_r)
                if _cache_get(r_key, None) is None:
                    data = dict(ok=True, **service.detail(rid, after=0, before=0, tail=True, limit=limit))
                    _cache_put(r_key, _encode_json(data))
        except Exception:
            pass
        finally:
            with _PREWARM_LOCK:
                _PREWARM_INFLIGHT.discard(pw_key)

    t = threading.Thread(target=_run, name="collab-api-prewarm", daemon=True)
    t.start()


def _sanitize_json_numbers(obj):
    if isinstance(obj, float):
        return obj if (obj == obj and abs(obj) != float("inf")) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_numbers(v) for v in obj]
    return obj


def _research_mgr(board):
    from .research_engine import research_manager
    return research_manager(board)


def _wait_mgr(board):
    from .collaboration_wait import wait_manager
    return wait_manager(board)


def dispatch(method, route, query, body, auth, is_local, board):
    def reply(status, data):
        encoded = _encode_json(data)
        return status, _json_headers(len(encoded)), encoded

    if not is_local or auth.get("role") != "operator":
        return reply(403, {"ok": False, "error": "专家配置和群聊执行仅允许本机 operator"})
    if route.startswith("/_board/api/collaboration/research/") and not extensions.is_enabled("research"):
        return reply(*extensions.disabled_response("research"))
    try:
        service = manager(board)
        if method in ("GET", "HEAD"):
            q_map = query if isinstance(query, dict) else {}
            is_rev_exact = route in _REV_EXACT_ROUTES
            is_short_ttl = route in _SHORT_TTL_ROUTES
            bypass_cache = False
            if route == "/_board/api/collaboration/skills" and str(q_map.get("refresh", [""])[0]).lower() in ("1", "true", "yes"):
                bypass_cache = True
            if (is_rev_exact or is_short_ttl) and not bypass_cache:
                rid_for_sig = _extract_room_id(route, q_map)
                sig = _state_sig(service, rid_for_sig)
                if sig is not None:
                    q_tuple = tuple(sorted((str(k), tuple(str(x) for x in (v if isinstance(v, (list, tuple)) else [v]))) for k, v in q_map.items()))
                    c_key = (id(board), route, q_tuple, sig)
                    cached_bytes = _cache_get(c_key, _SHORT_TTL_SEC if is_short_ttl else None)
                    if cached_bytes is not None:
                        return 200, _json_headers(len(cached_bytes)), cached_bytes
                else:
                    c_key = None
            else:
                c_key = None

            def cached_reply(data):
                encoded = _encode_json(data)
                if c_key is not None:
                    _cache_put(c_key, encoded)
                return 200, _json_headers(len(encoded)), encoded

            include_archived = str(query.get("includeArchived", [""])[0]).lower() in ("1", "true", "yes")
            if route == "/_board/api/collaboration":
                lite = str(query.get("lite", [""])[0]).lower() in ("1", "true", "yes")
                room_id = str(query.get("roomId", [""])[0] or "")
                limit = max(1, min(200, int(query.get("limit", [100])[0]))) if lite else 100
                since_rev = max(0, int(query.get("sinceRev", [0])[0] or 0))
                res = dict(ok=True, **service.catalog(lite=lite, room_id=room_id, include_archived=include_archived, limit=limit, since_rev=since_rev))
                resp = cached_reply(res)
                if lite and since_rev == 0 and not res.get("unchanged"):
                    _schedule_prewarm(board, service, res.get("rooms") or [], room_id, limit)
                return resp
            if route == "/_board/api/collaboration/summaries":
                since_rev = max(0, int(query.get("sinceRev", [0])[0] or 0))
                return cached_reply(dict(ok=True, **service.summaries(include_archived=include_archived, since_rev=since_rev)))
            if route == "/_board/api/collaboration/options":
                return cached_reply(dict(ok=True, **service.options()))
            if route == "/_board/api/collaboration/room":
                after = max(0, int(query.get("after", [0])[0]))
                before = max(0, int(query.get("before", [0])[0]))
                around = max(0, int(query.get("around", [0])[0] or 0))
                tail = str(query.get("tail", [""])[0]).lower() in ("1", "true", "yes")
                limit = max(1, min(200, int(query.get("limit", [100])[0])))
                since_rev = max(0, int(query.get("sinceRev", [0])[0] or 0))
                return cached_reply(dict(ok=True, **service.detail(
                    query.get("id", [""])[0], after=after, before=before, tail=tail, limit=limit,
                    include_archived=include_archived, since_rev=since_rev, around=around)))
            if route == "/_board/api/collaboration/events":
                rid = str(query.get("roomId", [""])[0] or "").strip()
                r_id = str(query.get("runId", [""])[0] or "").strip()
                if not rid and not r_id:
                    return reply(400, {"ok": False, "error": "缺少 roomId 或 runId 参数"})
                def _q_int(k, d, lo, hi):
                    try:
                        return max(lo, min(hi, int((query.get(k) or [d])[0] or d)))
                    except (TypeError, ValueError):
                        return d
                after_seq = _q_int("afterSeq", 0, 0, 10**12)
                lim = _q_int("limit", 200, 1, 500)
                light = str((query.get("fields") or [""])[0] or "").strip().lower() == "light"
                return reply(200, {"ok": True, **service.events(rid, run_id=r_id, after_seq=after_seq, limit=lim, light=light)})
            if route == "/_board/api/collaboration/runs":
                room_id = str(query.get("roomId", [""])[0] or "")
                offset = max(0, int(query.get("offset", [0])[0]))
                limit = max(1, min(100, int(query.get("limit", [20])[0])))
                return cached_reply(dict(ok=True, **service.list_runs(room_id, offset=offset, limit=limit, include_archived=include_archived)))
            if route == "/_board/api/collaboration/telemetry":
                from . import collaboration_eval
                room_id = str(query.get("roomId", [""])[0] or "")
                lim = max(1, min(200, int(query.get("limit", [50])[0] or 50)))
                runs_list = service.store.runs(room_id=room_id, limit=lim, include_archived=include_archived)
                return reply(200, {"ok": True, "telemetry": collaboration_eval.summarize_runs_telemetry(runs_list)})
            if route == "/_board/api/collaboration/runs/batch":
                bid = str(query.get("batchId", [""])[0] or "")
                rid = str(query.get("roomId", [""])[0] or "")
                raw_rids = [x.strip() for v in (query.get("runIds") or []) for x in str(v).split(",") if x.strip()]
                inc_out = str(query.get("includeOutputs", ["1"])[0]).lower() not in ("0", "false", "no")
                wait_sec = max(0.0, min(25.0, float((query.get("waitSec") or ["0"])[0] or 0.0)))
                wait_mode = str(query.get("waitMode", ["any"])[0] or "any")
                raw_ss = (query.get("sinceSettled") or [""])[0]
                since_settled = int(raw_ss) if str(raw_ss).strip() != "" else None
                since_seq = max(0, int((query.get("sinceSeq") or ["0"])[0] or 0))
                lim = max(1, min(64, int((query.get("limit") or ["32"])[0] or 32)))
                return reply(200, {"ok": True, "batch": service.batch_status(
                    batch_id=bid, run_ids=raw_rids or None, room_id=rid,
                    include_outputs=inc_out, wait_sec=wait_sec, wait_mode=wait_mode,
                    since_settled=since_settled, since_seq=since_seq, limit=lim,
                )})
            if route == "/_board/api/collaboration/run":
                return reply(200, dict(ok=True, run=service.run_detail(query.get("id", [""])[0])))
            if route == "/_board/api/collaboration/run-context":
                return reply(200, dict(ok=True, context=service.get_run_context(
                    query.get("runId", [""])[0] or query.get("id", [""])[0],
                    room_id=str(query.get("roomId", [""])[0] or ""),
                )))
            if route == "/_board/api/collaboration/memory":
                return cached_reply(dict(ok=True, **service.get_memory(query.get("roomId", [""])[0])))
            if route == "/_board/api/collaboration/task-summary":
                rid = str(query.get("roomId", [""])[0] or query.get("id", [""])[0] or "")
                return reply(200, {"ok": True, "summary": service.get_task_summary(rid)})
            if route == "/_board/api/collaboration/compact/status":
                from . import compaction_core
                rid = str(query.get("roomId", [""])[0] or "")
                all_flag = str(query.get("all", [""])[0]).lower() in ("1", "true", "yes")
                resp = {"ok": True, "progress": compaction_core.get_compaction_progress(rid)}
                if all_flag or not rid:
                    resp["activeJobs"] = compaction_core.list_active_compaction_progress()
                return reply(200, resp)
            if route == "/_board/api/collaboration/compact/archive":
                from . import collaboration_compaction
                rid = str(query.get("roomId", [""])[0] or "")
                aid = str(query.get("archiveId", [""])[0] or query.get("id", [""])[0] or "")
                s_ln = max(1, int(query.get("startLine", [1])[0] or 1))
                e_ln = max(s_ln, int(query.get("endLine", [s_ln + 399])[0] or (s_ln + 399)))
                q_str = str(query.get("q", [""])[0] or "").strip()[:120]
                return reply(200, {"ok": True, "archive": collaboration_compaction.read_lossless_compaction_archive(board, rid, aid, start_line=s_ln, end_line=e_ln, query=q_str)})
            if route == "/_board/api/collaboration/mcp/servers":
                return cached_reply(dict(ok=True, **service.list_mcp_servers()))
            if route == "/_board/api/collaboration/mcp/discover":
                rid = str(query.get("roomId", [""])[0] or "")
                return reply(200, dict(ok=True, **service.discover_mcp_servers(room_id=rid)))
            if route == "/_board/api/collaboration/skills":
                q_str = str(query.get("q", [""])[0] or "")
                h_str = str(query.get("harness", [""])[0] or "")
                o_str = str(query.get("origin", [""])[0] or "")
                sh_only = str(query.get("sharedOnly", [""])[0]).lower() in ("1", "true", "yes")
                ref = str(query.get("refresh", [""])[0]).lower() in ("1", "true", "yes")
                lim = max(1, min(500, int(query.get("limit", [200])[0])))
                return cached_reply(dict(ok=True, **service.list_gateway_skills(q=q_str, harness=h_str, origin=o_str, shared_only=sh_only, refresh=ref, limit=lim)))
            if route == "/_board/api/collaboration/skill":
                sid = str(query.get("id", [""])[0] or query.get("name", [""])[0] or "")
                return reply(200, {"ok": True, "skill": service.get_gateway_skill_detail(sid)})
            if route == "/_board/api/collaboration/procedural-skills":
                lim = max(1, min(200, int(query.get("limit", [100])[0])))
                return reply(200, {"ok": True, "skills": service.list_procedural_skills(limit=lim)})
            if route == "/_board/api/collaboration/web-search/config":
                from . import research_web
                return cached_reply({"ok": True, "webSearch": research_web.get_web_search_public_config(getattr(board, "dir", None), getattr(board, "repo_root", "."))})
            if route == "/_board/api/collaboration/research/sessions":
                rm = _research_mgr(board)
                rid = str(query.get("roomId", [""])[0] or "")
                limit = max(1, min(100, int(query.get("limit", [50])[0])))
                return reply(200, {"ok": True, "sessions": rm.list_sessions(room_id=rid, limit=limit)})
            if route == "/_board/api/collaboration/research/session":
                rm = _research_mgr(board)
                sid = str(query.get("id", [""])[0] or query.get("sessionId", [""])[0] or "")
                return reply(200, {"ok": True, "research": rm.get_session_detail(sid)})
            if route == "/_board/api/collaboration/research/trial-ledger":
                from . import research_trial_ledger
                pk = str(query.get("projectKey", [""])[0] or "")
                dk = str(query.get("datasetKey", [""])[0] or "")
                lim = max(1, min(100, int((query.get("limit") or ["20"])[0] or 20)))
                return reply(200, research_trial_ledger.get_trial_ledger_summary(
                    board.storage, project_key=pk, dataset_key=dk, limit=lim
                ))
            if route == "/_board/api/collaboration/research/artifact":
                rm = _research_mgr(board)
                uri = str(query.get("uri", [""])[0] or query.get("id", [""])[0] or "")
                section = str(query.get("section", [""])[0] or "")
                start_line = max(1, int(query.get("startLine", [1])[0]))
                end_line = max(start_line, int(query.get("endLine", [200])[0]))
                return reply(200, {"ok": True, "artifactSlice": rm.blackboard.read_slice(uri, section=section, start_line=start_line, end_line=end_line)})
            if route == "/_board/api/collaboration/research/job":
                rm = _research_mgr(board)
                jid = str(query.get("id", [""])[0] or "")
                sid = str(query.get("sessionId", [""])[0] or "")
                job = rm.store.get_job(jid) if jid else rm.store.active_job_for_session(sid)
                if job and sid and job.get("sessionId") != sid:
                    return reply(404, {"ok": False, "error": "作业不属于当前研究课题"})
                return reply(200, {"ok": True, "job": job, "jobs": rm.store.list_jobs(sid, limit=10) if sid else []})
            if route == "/_board/api/collaboration/research/report":
                rm = _research_mgr(board)
                sid = str(query.get("sessionId", [""])[0] or query.get("id", [""])[0] or "")
                return reply(200, {"ok": True, "report": rm.export_markdown_report(sid)})
            if route.startswith("/_board/api/collaboration/supernova/"):
                from . import collaboration_supernova
                return reply(200, {"ok": True, **collaboration_supernova.dispatch_supernova_api(method, route, q_map, {}, service)})
            if route == "/_board/api/collaboration/waits":
                rid = str(query.get("roomId", [""])[0] or "")
                inc = str(query.get("includeFinished", [""])[0]).lower() in ("1", "true", "yes")
                lim = max(1, min(100, int(query.get("limit", [30])[0] or 30)))
                return reply(200, {"ok": True, "items": _wait_mgr(board).list_triggers(room_id=rid, include_finished=inc, limit=lim)})
        if method != "POST":
            return reply(405, {"ok": False, "error": "method not allowed"})
        if len(body) > 131072:
            return reply(413, {"ok": False, "error": "请求不能超过 128KB"})
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("请求必须为 JSON 对象")

        def _handle_step(p):
            rm = _research_mgr(board)
            sid = str(p.get("sessionId") or "")
            pid = str(p.get("providerId") or "")
            if p.get("sync") is True:
                return rm.step_epoch(sid, provider_id=pid)
            return rm.start_job(sid, mode="step", provider_id=pid)

        def _handle_mcp_adapt(p):
            from . import collaboration_mcp, mcp_auto_adapt
            reg = collaboration_mcp.get_mcp_registry(board)
            raw_input = str(p.get("rawInput") or "").strip()
            overrides = {k: p[k] for k in ("name", "transport", "url", "command", "args", "cwd", "headers", "env", "description", "autoAttach", "allowWrite", "timeoutSec") if k in p}
            candidates = mcp_auto_adapt.parse_mcp_input(raw_input, overrides=overrides)
            do_probe = p.get("probe", True) is not False
            timeout_sec = float(p.get("timeoutSec") or 20.0)
            results = [mcp_auto_adapt.auto_adapt_and_probe(c, reg, probe=do_probe, timeout_sec=timeout_sec) for c in candidates[:10]]
            return {"probeOk": any(bool(r.get("ok")) for r in results), "candidates": results}

        def _handle_room_mcp(p):
            from . import collaboration_tools
            rid = str(p.get("roomId") or p.get("id") or "").strip()
            if not rid:
                raise ValueError("缺少 roomId")
            with service.lock:
                room = service.store.get("room", rid)
                if not room:
                    raise ValueError("群聊不存在")
                old_mcp = room.get("mcpConfig") if isinstance(room.get("mcpConfig"), dict) else None
                next_mcp = collaboration_tools.normalize_mcp_config(p.get("mcpConfig"), fallback=old_mcp)
                expected_version = p.get("version")
                if expected_version is None:
                    expected_version = room.get("version", 0)
                updated = dict(room, mcpConfig=next_mcp)
                return service.store.save("room", updated, expected_version)

        def _handle_web_search_config(p):
            from . import research_web
            return research_web.save_web_search_config(getattr(board, "dir", None), p, getattr(board, "repo_root", "."))

        def _handle_web_search_test(p):
            from . import research_web
            q = str(p.get("query") or "").strip()
            if not q:
                raise ValueError("请输入测试检索关键词")
            sources = p.get("sources") or "auto"
            max_res = max(1, min(15, int(p.get("maxResults") or 6)))
            return research_web.federated_search(
                q,
                sources=sources,
                max_results=max_res,
                timeout_sec=12.0,
                repo_root=getattr(board, "repo_root", "."),
                board_dir=getattr(board, "dir", None),
            )

        def _integrate_lane(b, svc, p):
            from . import collaboration_worktree
            return collaboration_worktree.integrate_collab_lane(
                b, svc.store, str(p.get("runId") or ""), str(p.get("taskId") or "")
            )

        operations = {
            "/_board/api/collaboration/expert": ("expert", service.save_expert),
            "/_board/api/collaboration/experts/sync-harnesses": ("sync", service.sync_local_harnesses),
            "/_board/api/collaboration/expert/generate-prompt": ("generated", service.generate_expert_prompt),
            "/_board/api/collaboration/room": ("room", service.save_room),
            "/_board/api/collaboration/room/long-horizon": ("room", service.set_room_long_horizon),
            "/_board/api/collaboration/room/duplicate": ("room", service.duplicate_room),
            "/_board/api/collaboration/presets/quant-team": ("room", service.create_quant_team_preset),
            "/_board/api/collaboration/room/project": ("room", service.bind_room_project),
            "/_board/api/collaboration/room/generate-instructions": ("generated", service.generate_room_instructions),
            "/_board/api/collaboration/send": ("run", service.submit),
            "/_board/api/collaboration/send-batch": ("batch", service.submit_batch),
            "/_board/api/collaboration/resend": ("run", service.resend),
            "/_board/api/collaboration/control": ("run", service.control),
            "/_board/api/collaboration/fork-step": ("run", service.fork_step),
            "/_board/api/collaboration/procedural-skills/delete": ("result", service.delete_procedural_skill),
            "/_board/api/collaboration/archive": ("item", service.archive),
            "/_board/api/collaboration/memory/compress": ("result", service.compress_memory),
            "/_board/api/collaboration/memory/update": ("result", service.update_memory),
            "/_board/api/collaboration/compact": ("result", service.compact_session),
            "/_board/api/collaboration/compact/cancel": ("result", service.cancel_compaction),
            "/_board/api/collaboration/context/clear": ("result", service.clear_context),
            "/_board/api/collaboration/task-summary/refresh": ("summary", service.refresh_task_summary),
            "/_board/api/collaboration/context/preview": ("preview", service.preview_context),
            "/_board/api/collaboration/review/write-back": ("writeBack", service.write_back_review),
            "/_board/api/collaboration/mcp/server": ("result", service.save_mcp_server),
            "/_board/api/collaboration/mcp/server/delete": ("result", service.delete_mcp_server),
            "/_board/api/collaboration/mcp/server/test": ("probe", service.test_mcp_server),
            "/_board/api/collaboration/mcp/import": ("result", service.import_mcp_servers),
            "/_board/api/collaboration/mcp/adapt": ("adapt", _handle_mcp_adapt),
            "/_board/api/collaboration/room/mcp": ("room", _handle_room_mcp),
            "/_board/api/collaboration/web-search/config": ("webSearch", _handle_web_search_config),
            "/_board/api/collaboration/web-search/test": ("webSearch", _handle_web_search_test),
            "/_board/api/collaboration/permissions/maximize": ("result", service.maximize_permissions),
            "/_board/api/collaboration/research/session": ("research", lambda p: _research_mgr(board).create_session(p)),
            "/_board/api/collaboration/research/step": ("step", _handle_step),
            "/_board/api/collaboration/research/run": ("step", lambda p: _research_mgr(board).start_job(
                str(p.get("sessionId") or ""), mode="auto", provider_id=str(p.get("providerId") or ""),
                max_epochs=int(p["maxEpochs"]) if p.get("maxEpochs") is not None else None,
            )),
            "/_board/api/collaboration/research/job/cancel": ("cancel", lambda p: _research_mgr(board).cancel_job(
                str(p.get("sessionId") or ""), str(p.get("jobId") or ""),
            )),
            "/_board/api/collaboration/research/steer": ("steer", lambda p: _research_mgr(board).steer(p)),
            "/_board/api/collaboration/research/node/retry": ("retry", lambda p: _research_mgr(board).retry_node(
                str(p.get("sessionId") or ""), str(p.get("nodeId") or ""), provider_id=str(p.get("providerId") or ""),
            )),
            "/_board/api/collaboration/research/node/oos-run": ("oos", lambda p: _research_mgr(board).run_oos_validation(
                str(p.get("sessionId") or ""), str(p.get("nodeId") or ""), unlock_token=str(p.get("unlockToken") or ""),
            )),
            "/_board/api/collaboration/research/export-experiment": ("exported", lambda p: _research_mgr(board).export_experiment_package(
                str(p.get("sessionId") or ""), str(p.get("nodeId") or ""),
            )),
            "/_board/api/collaboration/integrate-lane": ("integrated", lambda p: _integrate_lane(board, service, p)),
            "/_board/api/collaboration/research/web-search": ("webSearch", lambda p: _research_mgr(board).sandbox.dispatch_tool(
                str(p.get("sessionId") or ""), "web_fetch" if p.get("url") else "web_search", p,
            )),
            "/_board/api/collaboration/research/quant/fetch": ("quantData", lambda p: _research_mgr(board).sandbox.dispatch_tool(
                str(p.get("sessionId") or ""), "fetch_market_data", p,
            )),
            "/_board/api/collaboration/research/quant/backtest": ("quantBacktest", lambda p: _research_mgr(board).sandbox.dispatch_tool(
                str(p.get("sessionId") or ""), "run_deterministic_backtest", p,
            )),
            "/_board/api/collaboration/research/sandbox/run": ("sandbox", lambda p: _research_mgr(board).sandbox.run_python_experiment(
                session_id=str(p.get("sessionId") or ""),
                node_id=str(p.get("nodeId") or ""),
                code=str(p.get("code") or ""),
                expert_id=str(p.get("expertId") or ""),
                params=p.get("params") if isinstance(p.get("params"), dict) else {},
                timeout_sec=int(p.get("timeoutSec") or 45),
                oos_unlock_token=str(p.get("oosUnlockToken") or ""),
                require_cost_model=bool(p.get("requireCostModel", False)),
            )),
            "/_board/api/collaboration/research/tool": ("toolResult", lambda p: _research_mgr(board).sandbox.dispatch_tool(
                str(p.get("sessionId") or ""), str(p.get("tool") or ""), p.get("args") if isinstance(p.get("args"), dict) else {}
            )),
            "/_board/api/collaboration/wait/create": ("trigger", lambda p: _wait_mgr(board).create_trigger(p)),
            "/_board/api/collaboration/wait/cancel": ("trigger", lambda p: _wait_mgr(board).cancel_trigger(str(p.get("id") or p.get("triggerId") or ""))),
            "/_board/api/collaboration/wait/fire-now": ("trigger", lambda p: _wait_mgr(board).fire_now(str(p.get("id") or p.get("triggerId") or ""))),
        }
        operation = operations.get(route)
        if operation:
            key, fn = operation
            result = fn(payload)
            _clear_api_cache(id(board))
            return reply(200, {"ok": True, key: result})
        if route.startswith("/_board/api/collaboration/supernova/"):
            from . import collaboration_supernova
            result = collaboration_supernova.dispatch_supernova_api(method, route, query, payload, service)
            _clear_api_cache(id(board))
            return reply(200, {"ok": True, **result})
        return reply(404, {"ok": False, "error": "unknown collaboration endpoint"})
    except Conflict as exc:
        return reply(409, {"ok": False, "error": str(exc)})
    except (ValueError, TypeError, KeyError) as exc:
        return reply(400, {"ok": False, "error": str(exc)})
    except RuntimeError as exc:
        return reply(502, {"ok": False, "error": str(exc)})
