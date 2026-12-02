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
    "/_board/api/kb/wiki/tree",
    "/_board/api/kb/wiki/note",
})
_PROJECT_WRITE_KB_ROUTES = frozenset({
    "/_board/api/kb/propose",
    "/_board/api/kb/feedback",
    "/_board/api/kb/wiki/note/status",
})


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
                limit = _q_int(query, "limit", 6, 1, 30)
                return _reply(
                    200,
                    svc.search(
                        proj,
                        q_str,
                        category=cat,
                        include_global=inc_global,
                        include_candidates=inc_cand,
                        limit=limit,
                    ),
                )

            if route == "/_board/api/kb/entry":
                raw_ids = _q(query, "ids", "") or _q(query, "id", "")
                ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
                return _reply(200, svc.get_entries(proj, ids))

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

        return _reply(404, {"ok": False, "error": "unknown kb endpoint"})
    except PermissionError as exc:
        return _reply(403, {"ok": False, "error": str(exc)})
    except (ValueError, TypeError, KeyError) as exc:
        return _reply(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        return _reply(500, {"ok": False, "error": str(exc)})
