"""HTTP API dispatcher for AllHarness Knowledge Base (/_board/api/kb/*)."""
from __future__ import annotations

import json
from typing import Any

from .kb_curator import manager
from .kb_store import GLOBAL_PROJECT, norm_project_key

_PROJECT_READ_KB_ROUTES = frozenset({
    "/_board/api/kb/brief",
    "/_board/api/kb/search",
    "/_board/api/kb/entry",
    "/_board/api/kb/health",
    "/_board/api/kb/autonomy",
    "/_board/api/kb/graph",
    "/_board/api/kb/wiki/tree",
    "/_board/api/kb/wiki/note",
})
_PROJECT_WRITE_KB_ROUTES = frozenset({
    "/_board/api/kb/propose",
    "/_board/api/kb/feedback",
    "/_board/api/kb/govern",
    "/_board/api/kb/wiki/note/status",
})


_ACTION_LABELS = {
    "admin_save": "保存知识卡",
    "propose": "提交知识",
    "propose_merge": "合并提案",
    "merge_into": "合并知识卡",
    "lint_archive_junk": "清理垃圾",
    "lint_archive_exact_dup": "归档重复",
    "lint_archive_dup_compact_run": "清理重复压缩",
    "lint_normalize_summary": "修复摘要",
    "lint_reclassify_episode": "归类流水",
    "episode_retention": "精简流水",
    "trim_episodes": "精简流水",
    "heal_keep": "自愈核验有效",
    "heal_update": "自愈更新",
    "heal_deprecate": "自愈废弃",
    "heal_fill_gap": "自愈补卡",
    "gap_dismissed": "忽略缺口",
    "gap_filled": "补全缺口",
    "gap_auto_resolved": "自动消除缺口",
    "gap_reopen": "重开缺口",
    "auto_evolve": "实时自进化",
    "auto_corroborate_promote": "多Agent共识晋升",
    "agent_verify": "Agent核验",
    "agent_promote": "Agent采纳",
    "agent_archive": "Agent归档",
    "agent_merge": "Agent合并",
    "agent_link": "Agent建边",
    "agent_unlink": "Agent断边",
    "episode_distill": "流水提炼成卡",
    "move_scope": "跨项目迁移",
    "prune_ghost_projects": "清理幽灵项目",
    "autonomy_mission_ingest": "自治任务沉淀",
    "feedback:useful": "有效反馈",
    "feedback:stale": "过时反馈",
    "feedback:contradicted": "冲突反馈",
}


def _reply(status: int, data: dict[str, Any]):
    encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return (
        status,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
        },
        encoded,
    )


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _q_bool(query: dict[str, list[str]], key: str, default: bool = False) -> bool:
    raw = _q(query, key, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _q_int(query: dict[str, list[str]], key: str, default: int, lo: int, hi: int) -> int:
    try:
        val = int(_q(query, key, str(default)))
        return max(lo, min(hi, val))
    except (TypeError, ValueError):
        return default


def dispatch(method: str, route: str, query: dict[str, list[str]], body: bytes, auth: dict[str, Any], is_local: bool, board: Any):
    role = str(auth.get("role") or "")
    token_project = norm_project_key(str(auth.get("project") or ""))
    is_project = role == "project"
    is_operator = role == "operator" and is_local

    try:
        svc = manager(board)

        if method in ("GET", "HEAD"):
            if not is_project and role not in ("operator", "viewer"):
                return _reply(403, {"ok": False, "error": "需要有效身份认证才能读取知识库"})
            if is_project and route not in _PROJECT_READ_KB_ROUTES:
                return _reply(403, {"ok": False, "error": "项目令牌无权访问该知识库管理接口"})

            req_proj = norm_project_key(_q(query, "project", ""))
            if is_project:
                if req_proj and req_proj != token_project:
                    return _reply(403, {"ok": False, "error": f"项目令牌只能读取 {token_project} 的知识库"})
                proj = token_project
            else:
                proj = req_proj or str(getattr(board, "default_project", "") or GLOBAL_PROJECT)

            if route == "/_board/api/kb/brief":
                max_tok = _q_int(query, "maxTokens", 300, 120, 600)
                return _reply(200, svc.brief(proj, max_tokens=max_tok))

            if route == "/_board/api/kb/search":
                q_str = _q(query, "q", "")
                cat = _q(query, "category", "")
                inc_global = _q_bool(query, "includeGlobal", True)
                inc_cand = _q_bool(query, "includeCandidates", False)
                inc_ep = _q_bool(query, "includeEpisodes", False)
                exp_graph = _q_bool(query, "expandGraph", True)
                limit = _q_int(query, "limit", 6, 1, 30)
                return _reply(
                    200,
                    svc.search(
                        proj,
                        q_str,
                        category=cat,
                        include_global=inc_global,
                        include_candidates=inc_cand,
                        include_episodes=inc_ep,
                        expand_graph=exp_graph,
                        limit=limit,
                    ),
                )

            if route == "/_board/api/kb/entry":
                raw_ids = _q(query, "ids", "") or _q(query, "id", "")
                ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
                res = svc.get_entries(proj, ids)
                if len(ids) == 1:
                    store, _eng, _cfg = svc._ensure_engine()
                    res["links"] = store.list_links(proj, entry_id=ids[0], limit=50)
                    res["events"] = store.list_events(proj, entry_id=ids[0], limit=20)
                return _reply(200, res)

            if route == "/_board/api/kb/health":
                from . import kb_evolve
                store, engine, cfg = svc._ensure_engine()
                repo_root = svc._resolve_project_root(proj)
                has_llm = svc._resolve_llm_provider(cfg) is not None
                return _reply(200, kb_evolve.health(store, engine, proj, repo_root, cfg, svc.scheduler.status(cfg), has_llm=has_llm))

            if route == "/_board/api/kb/autonomy":
                from . import kb_evolve
                store, engine, cfg = svc._ensure_engine()
                repo_root = svc._resolve_project_root(proj)
                hl = kb_evolve.health(store, engine, proj, repo_root, cfg, svc.scheduler.status(cfg), has_llm=svc._resolve_llm_provider(cfg) is not None)
                gov_events = [
                    ev for ev in store.list_events(proj, limit=30)
                    if str(ev.get("action") or "").startswith(("agent_", "auto_", "episode_", "move_scope", "prune_"))
                ][:12]
                return _reply(200, {
                    "ok": True,
                    "projectKey": proj,
                    "autonomyMode": cfg.get("autonomyMode", "semi_auto"),
                    "autoEvolveEnabled": bool(cfg.get("autoEvolveEnabled", True)),
                    "autoEvolveCooldownSec": int(cfg.get("autoEvolveCooldownSec") or 300),
                    "autoPromoteMinCorroborations": int(cfg.get("autoPromoteMinCorroborations") or 2),
                    "scheduler": svc.scheduler.status(cfg),
                    "score": hl["score"],
                    "grade": hl["grade"],
                    "snr": hl["snr"],
                    "inbox": hl["inbox"],
                    "recentGovernanceEvents": gov_events,
                })

            if route == "/_board/api/kb/graph":
                store, _eng, _cfg = svc._ensure_engine()
                snap = store.list_graph_snapshot(proj, node_limit=300, edge_limit=1000)
                return _reply(
                    200,
                    {
                        "ok": True,
                        "projectKey": proj,
                        "nodes": snap["nodes"],
                        "edges": snap["edges"],
                        "truncated": snap["truncated"],
                    },
                )

            if route == "/_board/api/kb/timeline":
                store, _eng, _cfg = svc._ensure_engine()
                limit = _q_int(query, "limit", 30, 1, 100)
                raw_events = store.list_events(proj, limit=limit)
                title_map = store.get_titles_by_ids([ev["entryId"] for ev in raw_events if ev.get("entryId")])
                items: list[dict[str, Any]] = []
                for ev in raw_events:
                    act = str(ev.get("action") or "")
                    act_lbl = _ACTION_LABELS.get(act, act)
                    eid = str(ev.get("entryId") or "")
                    title = title_map.get(eid, "")
                    detail = ev.get("detail") or {}
                    q_txt = str(detail.get("query") or "").strip() if isinstance(detail, dict) else ""
                    if title:
                        text = f"{act_lbl} · {title}"
                    elif q_txt:
                        text = f"{act_lbl} · {q_txt}"
                    elif eid:
                        text = f"{act_lbl} · {eid}"
                    else:
                        text = act_lbl
                    items.append({
                        "ts": ev["createdAt"],
                        "kind": "event",
                        "action": act,
                        "entryId": eid,
                        "title": title,
                        "actor": ev["actor"] or ev["harness"] or "system",
                        "text": text,
                    })
                for r in store.list_curate_runs(project_key="" if proj == GLOBAL_PROJECT else proj, limit=limit):
                    items.append({
                        "ts": r.get("finishedAt") or r.get("startedAt") or "",
                        "kind": "run",
                        "action": r.get("trigger") or "curate",
                        "entryId": "",
                        "title": "",
                        "actor": r.get("mode") or "curator",
                        "text": r.get("diffSummary") or r.get("status") or "",
                    })
                items.sort(key=lambda x: x["ts"], reverse=True)
                return _reply(200, {"ok": True, "projectKey": proj, "items": items[:limit]})

            if route == "/_board/api/kb/job":
                from . import kb_evolve
                jid = _q(query, "id", "").strip()
                job = kb_evolve.get_job(jid)
                if not job:
                    return _reply(404, {"ok": False, "error": "任务不存在"})
                return _reply(200, {"ok": True, "job": job})

            if route == "/_board/api/kb/overview":
                return _reply(
                    200,
                    svc.overview(
                        proj,
                        category=_q(query, "category", ""),
                        status=_q(query, "status", ""),
                        query=_q(query, "q", ""),
                    ),
                )

            if route == "/_board/api/kb/config":
                cfg = svc.get_config()
                return _reply(200, {"ok": True, "config": cfg, "scheduler": svc.scheduler.status(cfg)})

            if route == "/_board/api/kb/runs":
                store, _eng, _cfg = svc._ensure_engine()
                limit = _q_int(query, "limit", 30, 1, 100)
                return _reply(200, {"ok": True, "runs": store.list_curate_runs(project_key="" if proj == GLOBAL_PROJECT else proj, limit=limit)})

            if route == "/_board/api/kb/wiki/tree":
                wiki = svc.wiki_store()
                repo_root = svc._resolve_project_root(proj)
                return _reply(200, wiki.get_tree(proj, repo_root=repo_root))

            if route == "/_board/api/kb/wiki/note":
                nid = _q(query, "id", "").strip()
                if not nid:
                    raise ValueError("缺少笔记 id")
                return _reply(200, svc.wiki_store().get_note(proj, nid))

            if route == "/_board/api/kb/wiki/job":
                from . import kb_wiki
                jid = _q(query, "id", "").strip()
                job = kb_wiki.get_job(jid)
                if not job:
                    return _reply(404, {"ok": False, "error": "任务不存在"})
                return _reply(200, {"ok": True, "job": job})

            return _reply(404, {"ok": False, "error": "unknown kb endpoint"})

        if method != "POST":
            return _reply(405, {"ok": False, "error": "method not allowed"})

        max_body = 262144 if route == "/_board/api/kb/wiki/note/save" else 65536
        if len(body) > max_body:
            return _reply(413, {"ok": False, "error": f"请求不能超过 {max_body // 1024}KB"})
        payload = json.loads(body or b"{}")
        if not isinstance(payload, dict):
            raise ValueError("请求必须为 JSON 对象")

        if is_project:
            if not is_local or route not in _PROJECT_WRITE_KB_ROUTES:
                return _reply(403, {"ok": False, "error": "项目令牌只能提交知识提案或反馈"})
            supplied = norm_project_key(str(payload.get("project") or payload.get("projectKey") or ""))
            if supplied and supplied != token_project:
                return _reply(403, {"ok": False, "error": f"项目令牌只能操作 {token_project}，不能操作 {supplied}"})
            proj = token_project
        elif is_operator:
            proj = norm_project_key(str(payload.get("project") or payload.get("projectKey") or "")) or str(
                getattr(board, "default_project", "") or GLOBAL_PROJECT
            )
        else:
            return _reply(403, {"ok": False, "error": "需要本机 operator 权限或有效项目令牌"})

        actor = str(payload.get("actor") or payload.get("agent") or ("operator" if is_operator else "agent"))[:80]
        harness = str(payload.get("harness") or "")[:40]

        if route == "/_board/api/kb/propose":
            return _reply(200, svc.propose(proj, payload, actor=actor, harness=harness, is_operator=is_operator))

        if route == "/_board/api/kb/feedback":
            eid = str(payload.get("id") or payload.get("entryId") or "").strip()
            vote = str(payload.get("vote") or "").strip()
            note = str(payload.get("note") or "")
            return _reply(200, svc.feedback(proj, eid, vote, note=note, actor=actor, harness=harness))

        if route == "/_board/api/kb/govern":
            from . import kb_evolve
            act = str(payload.get("action") or "inbox").strip()
            return _reply(200, kb_evolve.govern_project(
                svc,
                proj,
                act,
                payload,
                actor=actor,
                harness=harness or ("cockpit" if is_operator else "agent"),
                is_operator=is_operator,
            ))

        if route == "/_board/api/kb/wiki/note/status":
            nid = str(payload.get("id") or "").strip()
            freshness = str(payload.get("freshness") or "").strip().lower()
            if not nid:
                raise ValueError("缺少笔记 id")
            if is_project and freshness != "stale":
                return _reply(403, {"ok": False, "error": "项目令牌仅允许将笔记标疑为 stale，核验/废弃需管理员权限"})
            wiki = svc.wiki_store()
            repo_root = svc._resolve_project_root(proj)
            return _reply(200, wiki.set_note_freshness(
                proj, nid, freshness,
                reason=str(payload.get("reason") or ""),
                superseded_by=str(payload.get("supersededBy") or ""),
                repo_root=repo_root,
                actor=actor,
            ))

        if not is_operator:
            return _reply(403, {"ok": False, "error": "该操作需要本机 operator 权限"})

        if route == "/_board/api/kb/config":
            migrate = bool(payload.get("migrateExisting", False))
            cfg = svc.update_config(payload, migrate_existing=migrate)
            return _reply(200, {"ok": True, "config": cfg, "scheduler": svc.scheduler.status(cfg)})

        if route == "/_board/api/kb/entry/save":
            entry_payload = dict(payload)
            if "projectKey" not in entry_payload and "project" not in entry_payload:
                entry_payload["projectKey"] = proj
            return _reply(200, svc.save_entry_admin(entry_payload, actor=actor, harness=harness or "cockpit"))

        if route == "/_board/api/kb/curate":
            all_projects = bool(payload.get("all", False))
            dry_run = bool(payload.get("dryRun", False))
            if all_projects:
                return _reply(200, svc.curate_all(trigger="manual", dry_run=dry_run, actor=actor))
            return _reply(200, svc.curate_project(proj, trigger="manual", dry_run=dry_run, actor=actor))

        if route == "/_board/api/kb/rollback":
            snap_id = str(payload.get("snapshotId") or "").strip()
            if not snap_id:
                raise ValueError("缺少 snapshotId")
            return _reply(200, svc.rollback(proj, snap_id, actor=actor))

        if route == "/_board/api/kb/rebuild":
            return _reply(200, svc.rebuild(project_key=proj))

        if route == "/_board/api/kb/heal":
            from . import kb_evolve
            job = kb_evolve.start_heal_job(svc, proj, dry_run=bool(payload.get("dryRun", False)))
            return _reply(200, {"ok": True, "job": job})

        if route == "/_board/api/kb/lint":
            import uuid
            from . import kb_evolve
            store, engine, _cfg = svc._ensure_engine()
            repo_root = svc._resolve_project_root(proj)
            lint_res = kb_evolve.lint(store, engine, proj, repo_root)
            applied = None
            if bool(payload.get("apply", False)):
                snap_id = store.create_snapshot(proj, f"lint-{uuid.uuid4().hex[:8]}")
                applied = {"snapshotId": snap_id, **kb_evolve.apply_lint(store, proj, lint_res, actor=actor)}
            return _reply(200, {"ok": True, "lint": lint_res, "applied": applied})

        if route == "/_board/api/kb/merge":
            from . import kb_evolve
            store, _eng, _cfg = svc._ensure_engine()
            src_id = str(payload.get("id") or "").strip()
            into_id = str(payload.get("intoId") or "").strip()
            return _reply(200, kb_evolve.merge_entries(store, proj, src_id, into_id, actor=actor))

        if route == "/_board/api/kb/wiki/note/save":
            wiki = svc.wiki_store()
            if payload.get("delete") and payload.get("id"):
                return _reply(200, wiki.delete_note(proj, str(payload["id"])))
            return _reply(200, wiki.save_note(proj, payload, actor=actor, allow_pinned_override=True))

        if route == "/_board/api/kb/wiki/synthesize":
            from . import kb_wiki
            job = kb_wiki.start_synthesize_job(
                svc,
                proj,
                provider_id=str(payload.get("providerId") or ""),
                mode=str(payload.get("mode") or "auto"),
                include_html=bool(payload.get("includeHtml", True)),
                incremental=bool(payload.get("incremental", True)),
                actor=actor,
            )
            return _reply(200, {"ok": True, "job": job})

        if route == "/_board/api/kb/wiki/freshness":
            _store, engine, _cfg = svc._ensure_engine()
            repo_root = svc._resolve_project_root(proj)
            card_audit = engine.audit_freshness(proj, repo_root)
            wiki_audit = svc.wiki_store().audit_wiki_freshness(proj, repo_root)
            return _reply(200, {"ok": True, "projectKey": proj, "cards": card_audit, "wiki": wiki_audit})

        if route == "/_board/api/kb/gap/resolve":
            store, _eng, _cfg = svc._ensure_engine()
            act = str(payload.get("action") or "dismiss").strip().lower()
            reason = str(payload.get("reason") or "")
            entry_id = str(payload.get("entryId") or "").strip()
            queries: list[str] = []
            if bool(payload.get("all", False)):
                queries = [str(g.get("query") or "") for g in store.query_gaps(proj, days=14, limit=50)]
            elif isinstance(payload.get("queries"), list):
                queries = [str(x or "").strip() for x in payload["queries"]]
            elif payload.get("query"):
                queries = [str(payload["query"]).strip()]
            queries = [q for q in queries if q]
            if not queries and not bool(payload.get("all", False)):
                raise ValueError("缺少缺口 query 参数")
            resolved: list[dict[str, Any]] = []
            for q_item in queries:
                if act == "reopen":
                    ok_reopen = store.reopen_gap(proj, q_item, actor=actor)
                    resolved.append({"query": q_item, "reopened": ok_reopen})
                else:
                    st = "filled" if act == "fill" else "dismissed"
                    resolved.append(store.resolve_gap(
                        proj, q_item, status=st, entry_id=entry_id, reason=reason, actor=actor, harness=harness or "cockpit",
                    ))
            return _reply(200, {"ok": True, "count": len(resolved), "resolved": resolved})

        if route == "/_board/api/kb/gap/draft":
            from . import kb_evolve
            q_str = str(payload.get("query") or "").strip()
            return _reply(200, kb_evolve.draft_card_from_gap(svc, proj, q_str))

        if route == "/_board/api/kb/episodes/trim":
            from . import kb_evolve
            store, _eng, _cfg = svc._ensure_engine()
            return _reply(200, kb_evolve.trim_episodes_for_snr(store, proj, actor=actor))

        return _reply(404, {"ok": False, "error": "unknown kb endpoint"})
    except PermissionError as exc:
        return _reply(403, {"ok": False, "error": str(exc)})
    except (ValueError, TypeError, KeyError) as exc:
        return _reply(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        return _reply(500, {"ok": False, "error": str(exc)})
