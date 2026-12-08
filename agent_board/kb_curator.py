"""Knowledge Base self-governance manager, signal collector, and nightly sleep curator."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import collaboration_memory, kb_quality, openai_api
from .kb_engine import KbEngine, estimate_tokens, redact_text, sanitize_entry_payload
from .kb_store import (
    CATEGORIES,
    GLOBAL_PROJECT,
    KbStore,
    STATUSES,
    load_kb_config,
    norm_project_key,
    save_kb_config,
)

_BACKTEST_KW = re.compile(r"(backtest|回测|eval|walk[-_]?forward|sharpe|purged|dsr|shadow|pool_flow|radar)", re.IGNORECASE)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return time.strftime("%Y-%m-%d")


_title_tokens = kb_quality.canonical_tokens
_jaccard = kb_quality.jaccard


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


class KbCuratorScheduler:
    """Lightweight daemon thread running nightly sleep-time curation."""

    def __init__(self, kb_manager: KbManager) -> None:
        self._mgr = kb_manager
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_run_date = ""
        self._running_now = False
        self._last_error = ""
        self._dirty_projects: dict[str, float] = {}
        self._last_reactive_by_proj: dict[str, float] = {}
        self._last_reactive_at = ""
        self._reactive_count = 0

    def notify_change(self, project_key: str, reason: str = "") -> None:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            self._dirty_projects[proj] = time.time()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="allharness-kb-curator", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def status(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            dirty_list = sorted(self._dirty_projects.keys())
        return {
            "enabled": bool(cfg.get("scheduleEnabled", True)),
            "scheduleTime": str(cfg.get("scheduleTime") or "03:30"),
            "running": self._running_now,
            "lastNightlyDate": self._last_run_date,
            "lastError": self._last_error,
            "threadAlive": bool(self._thread and self._thread.is_alive()),
            "autoEvolveEnabled": bool(cfg.get("autoEvolveEnabled", True)),
            "autonomyMode": str(cfg.get("autonomyMode") or "semi_auto"),
            "lastReactiveAt": self._last_reactive_at,
            "reactiveCount": self._reactive_count,
            "dirtyProjects": dirty_list,
        }

    def _already_ran_nightly_today(self, today: str) -> bool:
        try:
            store, _eng, _cfg = self._mgr._ensure_engine()
            runs = store.list_curate_runs(limit=15)
            for r in runs:
                if str(r.get("trigger") or "") == "nightly" and str(r.get("startedAt") or "").startswith(today):
                    return True
        except Exception:
            pass
        return False

    def _reactive_evolve_project(self, proj: str) -> None:
        """Lightweight 0-Token reactive self-evolution pass after cooldown."""
        from . import kb_evolve
        store, engine, _cfg = self._mgr._ensure_engine()
        repo_root = self._mgr._resolve_project_root(proj)
        if repo_root and proj != GLOBAL_PROJECT:
            try:
                engine.audit_freshness(proj, repo_root)
            except Exception:
                pass
        lr = kb_evolve.lint(store, engine, proj, repo_root)
        needs_fix = any(
            len(lr.get(k) or []) > 0
            for k in ("exactDuplicates", "dupCompactionRuns", "badSummaries", "junk", "legacyEpisodes", "coveredGaps")
        )
        counts = store.count_entries_by_status(proj)
        if counts.get("episode", 0) > max(12, counts.get("curatedActive", 0)):
            needs_fix = True
        if not needs_fix and counts.get("episode", 0) < 3:
            return
        snap_id = store.create_snapshot(proj, f"auto-{uuid.uuid4().hex[:8]}") if needs_fix else ""
        applied = kb_evolve.apply_lint(store, proj, lr, actor="reactive-evolve") if needs_fix else {}
        distilled = kb_evolve.distill_episodes(self._mgr, proj, dry_run=False, actor="reactive-evolve", max_cards=2)
        kb_evolve.rebuild_links(store, proj)
        if any(int(v or 0) > 0 for v in applied.values()) or int(distilled.get("distilled") or 0) > 0:
            store.log_event(
                proj,
                "auto_evolve",
                actor="reactive-evolve",
                harness="scheduler",
                detail={"snapshotId": snap_id, "applied": applied, "distilled": distilled.get("distilled", 0)},
            )
            with self._lock:
                self._last_reactive_at = _now_iso()
                self._reactive_count += 1

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cfg = self._mgr.get_config()
                if cfg.get("scheduleEnabled"):
                    now_hm = time.strftime("%H:%M")
                    today = _today_str()
                    sched_hm = str(cfg.get("scheduleTime") or "03:30")
                    if now_hm >= sched_hm and self._last_run_date != today:
                        if self._already_ran_nightly_today(today):
                            self._last_run_date = today
                            continue
                        self._last_run_date = today
                        self._running_now = True
                        try:
                            self._mgr.curate_all(trigger="nightly", dry_run=False, actor="nightly-curator")
                            self._last_error = ""
                        except Exception as exc:
                            self._last_error = str(exc)[:200]
                        finally:
                            self._running_now = False
                if cfg.get("autoEvolveEnabled", True) and str(cfg.get("autonomyMode") or "semi_auto") != "supervised" and not self._running_now:
                    cooldown = max(30, int(cfg.get("autoEvolveCooldownSec") or 300))
                    now_ts = time.time()
                    ready_proj = ""
                    with self._lock:
                        for pk, dirty_ts in list(self._dirty_projects.items()):
                            last_r = self._last_reactive_by_proj.get(pk, 0.0)
                            if (now_ts - dirty_ts) >= cooldown and (now_ts - last_r) >= cooldown:
                                ready_proj = pk
                                self._dirty_projects.pop(pk, None)
                                self._last_reactive_by_proj[pk] = now_ts
                                break
                    if ready_proj:
                        try:
                            self._reactive_evolve_project(ready_proj)
                        except Exception as exc:
                            self._last_error = str(exc)[:200]
            except Exception as exc:
                self._last_error = str(exc)[:200]
            self._stop_event.wait(30.0)


class KbManager:
    """High-level coordinator for Knowledge Base storage, retrieval, self-governance, and curation."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.state_dir = Path(getattr(board, "dir", "."))
        self._temp_isolated_root = ""
        try:
            resolved_state = self.state_dir.resolve()
            tmp_root = Path(tempfile.gettempdir()).resolve()
            if resolved_state.is_relative_to(tmp_root):
                self._temp_isolated_root = str(resolved_state / "kb")
        except Exception:
            self._temp_isolated_root = ""
        self._lock = threading.RLock()
        self._store: KbStore | None = None
        self._engine: KbEngine | None = None
        self._wiki_store: Any = None
        self._store_root: str = ""
        self.scheduler = KbCuratorScheduler(self)

    def get_config(self) -> dict[str, Any]:
        cfg = load_kb_config(self.state_dir)
        if (
            self._temp_isolated_root
            and not cfg.get("envOverride")
            and not (self.state_dir / "kb_config.json").exists()
        ):
            cfg["storageRoot"] = self._temp_isolated_root
        return cfg

    def _ensure_engine(self) -> tuple[KbStore, KbEngine, dict[str, Any]]:
        cfg = self.get_config()
        target_root = str(Path(cfg["storageRoot"]).expanduser().resolve())
        with self._lock:
            if self._store is None or self._store_root != target_root:
                if self._store is not None:
                    self._store.close()
                self._store = KbStore(target_root)
                self._engine = KbEngine(self._store)
                self._wiki_store = None
                self._store_root = target_root
            return self._store, self._engine, cfg

    def close(self) -> None:
        self.scheduler.stop()
        with self._lock:
            if self._store is not None:
                self._store.close()
                self._store = None
                self._engine = None
                self._wiki_store = None

    def update_config(self, patch: dict[str, Any], *, migrate_existing: bool = False) -> dict[str, Any]:
        eff_patch = dict(patch or {})
        if (
            self._temp_isolated_root
            and "storageRoot" not in eff_patch
            and not (self.state_dir / "kb_config.json").exists()
        ):
            eff_patch["storageRoot"] = self._temp_isolated_root
        cfg = save_kb_config(self.state_dir, eff_patch, migrate_existing=migrate_existing)
        with self._lock:
            if self._store is not None:
                self._store.close()
                self._store = None
                self._engine = None
                self._wiki_store = None
            store, _eng, _ = self._ensure_engine()
            if migrate_existing or cfg.get("migratedFiles"):
                store.rebuild_index_from_markdown()
        return cfg

    def _resolve_project_root(self, project_key: str) -> str:
        key = norm_project_key(project_key)
        if not key or key == GLOBAL_PROJECT:
            return ""
        try:
            from . import project_ai_context

            for p in project_ai_context.list_active_projects(self.board, include_runtime=False, include_paths=True):
                if norm_project_key(str(p.get("key") or "")) == key and p.get("rootPath"):
                    return str(p["rootPath"])
        except Exception:
            pass
        repo_root = getattr(self.board, "repo_root", None)
        if repo_root and norm_project_key(Path(repo_root).name) == key:
            return str(repo_root)
        return ""

    def brief(self, project_key: str, *, max_tokens: int = 300) -> dict[str, Any]:
        _store, engine, cfg = self._ensure_engine()
        return engine.get_brief(project_key, max_tokens=max_tokens, storage_root=cfg["storageRoot"])

    def search(
        self,
        project_key: str,
        query: str = "",
        *,
        category: str = "",
        include_global: bool = True,
        include_candidates: bool = False,
        include_episodes: bool = False,
        expand_graph: bool = True,
        limit: int = 6,
    ) -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        res = engine.search(
            project_key,
            query,
            category=category,
            include_global=include_global,
            include_candidates=include_candidates,
            include_episodes=include_episodes,
            expand_graph=expand_graph,
            limit=limit,
        )
        if str(query or "").strip():
            try:
                proj = norm_project_key(project_key) or GLOBAL_PROJECT
                store.log_query(proj, query, len(res.get("items") or []))
            except Exception:
                pass
        return res

    def get_entries(self, project_key: str, ids: list[str]) -> dict[str, Any]:
        _store, engine, _cfg = self._ensure_engine()
        return engine.get_entries(project_key, ids)

    def propose(
        self,
        project_key: str,
        payload: dict[str, Any],
        *,
        actor: str = "",
        harness: str = "",
        is_operator: bool = False,
        allow_global_candidate: bool = False,
    ) -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        clean = sanitize_entry_payload(payload)
        req_scope = str(clean.get("scope") or "project").lower()
        if not is_operator:
            proj = norm_project_key(project_key)
            if not proj:
                raise ValueError("非管理员必须指定具体项目 key")
            if proj == GLOBAL_PROJECT:
                if not allow_global_candidate:
                    raise ValueError("非管理员必须指定具体项目 key")
                scope = "global"
            else:
                scope = "project"
            status = "candidate"
            pinned = False
        else:
            scope = "global" if req_scope == "global" or project_key == GLOBAL_PROJECT else "project"
            proj = GLOBAL_PROJECT if scope == "global" else (norm_project_key(project_key) or GLOBAL_PROJECT)
            status = str(clean.get("status") or "active")
            if status not in STATUSES:
                status = "active"
            pinned = bool(clean.get("pinned", False))

        cat = str(clean.get("category") or "architecture_rule")
        if cat not in CATEGORIES:
            raise ValueError(f"不支持的知识分类: {cat}")
        title = kb_quality.normalize_single_line(clean.get("title") or "", 120)
        if not title:
            raise ValueError("知识卡标题不能为空")
        new_summary = kb_quality.normalize_single_line(clean.get("summary") or title, 240)
        new_body = str(clean.get("body") or new_summary or title).strip()
        if not is_operator and cat != "episode":
            ok_q, q_reason = kb_quality.validate_card_quality({"title": title, "summary": new_summary, "body": new_body, "category": cat, "tags": clean.get("tags") or []})
            if not ok_q:
                raise ValueError(f"知识卡质量校验未通过: {q_reason}")
        new_fp = kb_quality.content_fingerprint(title, new_summary, new_body)
        new_sim = kb_quality.simhash64(f"{title} {new_summary} {new_body[:600]}")

        from . import kb_evolve
        git_head = str(clean.get("gitHead") or "").strip()
        if not git_head and proj != GLOBAL_PROJECT:
            git_head = kb_evolve._current_git_head(self._resolve_project_root(proj))

        # Deduplicate against all non-archived, non-episode entries in the same project
        existing_list = store.list_entries(
            project_key=proj,
            exclude_categories=("episode",),
            exclude_statuses=("archived",),
            limit=500,
        )
        new_toks = _title_tokens(title)
        for ex in existing_list:
            if ex["status"] == "archived":
                continue
            ex_title = kb_quality.normalize_single_line(ex.get("title") or "", 120)
            ex_fp = kb_quality.content_fingerprint(ex_title, ex.get("summary") or "", ex.get("body") or "")
            same_title = ex_title.lower() == title.lower()
            same_fp = ex_fp == new_fp
            same_cat_near = (ex.get("category") == cat) and (
                _jaccard(new_toks, _title_tokens(ex_title)) >= 0.72
                or (new_sim and kb_quality.hamming_distance(new_sim, kb_quality.simhash64(f"{ex_title} {ex.get('summary') or ''} {str(ex.get('body') or '')[:600]}")) <= 5)
            )
            if same_title or same_fp or same_cat_near:
                merged_ev = list(dict.fromkeys((ex.get("evidence") or []) + (clean.get("evidence") or [])))[:20]
                merged_tags = list(dict.fromkeys((ex.get("tags") or []) + (clean.get("tags") or [])))[:20]
                merged_refs = list(dict.fromkeys((ex.get("fileRefs") or []) + (clean.get("fileRefs") or [])))[:20]
                if ex["pinned"] and not is_operator:
                    store.log_event(proj, "propose_dedup_pinned", entry_id=ex["id"], actor=actor, harness=harness)
                    return {"ok": True, "action": "dedup_pinned", "item": ex}
                old_body = str(ex.get("body") or "").strip()
                has_new_ev = len(merged_ev) > len(ex.get("evidence") or [])
                is_diff_actor = bool(actor) and actor != str(ex.get("sourceActor") or "")
                # Protect published active cards from unapproved non-operator body/summary edits
                if ex["status"] == "active" and not is_operator:
                    if same_fp or not new_body or new_body in old_body or new_body == old_body:
                        if has_new_ev or merged_tags != (ex.get("tags") or []) or merged_refs != (ex.get("fileRefs") or []):
                            updated = store.upsert_entry(
                                {
                                    **ex,
                                    "tags": merged_tags,
                                    "fileRefs": merged_refs,
                                    "evidence": merged_ev,
                                },
                                actor=actor,
                                harness=harness,
                                reason="propose_merge_evidence",
                                allow_pinned_override=False,
                            )
                            return {"ok": True, "action": "merged", "item": updated}
                        return {"ok": True, "action": "merged", "item": ex}
                    # Substantive difference vs published active card: keep as candidate + link possible_dup
                    cand = store.upsert_entry(
                        {
                            "scope": scope,
                            "projectKey": proj,
                            "category": cat,
                            "title": title,
                            "summary": new_summary,
                            "body": new_body,
                            "tags": list(dict.fromkeys(merged_tags + ["possible-dup"]))[:20],
                            "fileRefs": clean.get("fileRefs") or [],
                            "evidence": clean.get("evidence") or [],
                            "status": "candidate",
                            "pinned": False,
                            "confidence": 0.72,
                            "sourceHarness": harness,
                            "sourceActor": actor,
                        },
                        actor=actor,
                        harness=harness,
                        reason="propose_conflict_candidate",
                        allow_pinned_override=False,
                    )
                    store.add_link(proj, cand["id"], ex["id"], "possible_dup", weight=0.9, origin="auto")
                    return {"ok": True, "action": "created", "item": cand}

                if new_body and old_body and new_body != old_body:
                    if new_body in old_body:
                        merged_body = old_body
                    elif old_body in new_body:
                        merged_body = new_body
                    else:
                        merged_body = (old_body + "\n\n---\n" + new_body)[:4000]
                else:
                    merged_body = new_body or old_body
                conf_delta = 0.05 if (has_new_ev or is_diff_actor) else 0.0
                next_conf = min(0.99, float(ex.get("confidence", 0.7)) + conf_delta)
                next_status = ex["status"]
                next_reason = "propose_merge"
                autonomy_mode = str(_cfg.get("autonomyMode") or "semi_auto")
                min_corrob = max(1, int(_cfg.get("autoPromoteMinCorroborations") or 2))
                if ex["status"] == "candidate" and is_diff_actor and autonomy_mode in ("semi_auto", "full_auto"):
                    corrob_actors = {str(ex.get("sourceActor") or "")} - {""}
                    for ev_item in merged_ev:
                        if str(ev_item).startswith("corrob:"):
                            corrob_actors.add(str(ev_item)[7:])
                    if actor:
                        corrob_actors.add(actor)
                        if f"corrob:{actor}" not in merged_ev and len(merged_ev) < 20:
                            merged_ev.append(f"corrob:{actor}")
                    if len(corrob_actors) >= min_corrob:
                        next_status = "active"
                        next_reason = "auto_corroborate_promote"
                updated = store.upsert_entry(
                    {
                        **ex,
                        "status": next_status,
                        "freshness": "fresh" if next_status == "active" else ex.get("freshness", "fresh"),
                        "verifiedAt": _now_iso() if next_status == "active" else ex.get("verifiedAt", ""),
                        "gitHead": git_head or ex.get("gitHead", ""),
                        "summary": new_summary or ex["summary"],
                        "body": merged_body,
                        "tags": merged_tags,
                        "fileRefs": merged_refs,
                        "evidence": merged_ev,
                        "confidence": next_conf,
                    },
                    actor=actor,
                    harness=harness,
                    reason=next_reason,
                    allow_pinned_override=is_operator,
                )
                self.scheduler.notify_change(proj, next_reason)
                return {"ok": True, "action": "merged", "item": updated}

        created = store.upsert_entry(
            {
                "scope": scope,
                "projectKey": proj,
                "category": cat,
                "title": title,
                "summary": new_summary,
                "body": new_body,
                "tags": clean.get("tags") or [],
                "fileRefs": clean.get("fileRefs") or [],
                "evidence": clean.get("evidence") or [],
                "status": status,
                "pinned": pinned,
                "confidence": 0.85 if is_operator else 0.72,
                "sourceHarness": harness,
                "sourceActor": actor,
                "gitHead": git_head,
            },
            actor=actor,
            harness=harness,
            reason="propose",
            allow_pinned_override=is_operator,
        )
        try:
            matched = kb_evolve.link_on_write(store, engine, created)
            if matched:
                created = store.get_entry(created["id"]) or created
        except Exception:
            pass
        self.scheduler.notify_change(proj, "propose")
        from_gap = str(payload.get("fromGap") or "").strip()
        if from_gap:
            try:
                store.resolve_gap(
                    created["projectKey"],
                    from_gap,
                    status="filled",
                    entry_id=created["id"],
                    reason="已补建知识卡",
                    actor=actor,
                    harness=harness or "cockpit",
                )
            except Exception:
                pass
        return {"ok": True, "action": "created", "item": created}

    def feedback(
        self,
        project_key: str,
        entry_id: str,
        vote: str,
        *,
        note: str = "",
        actor: str = "",
        harness: str = "",
    ) -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        entry = store.get_entry(entry_id)
        if not entry:
            raise ValueError(f"知识卡不存在: {entry_id}")
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        if entry["projectKey"] not in (proj, GLOBAL_PROJECT):
            raise PermissionError("无权评价其他项目的知识卡")
        v = str(vote or "").strip().lower()
        if v not in ("useful", "stale", "contradicted"):
            raise ValueError("vote 必须是 useful / stale / contradicted")

        patch = dict(entry)
        clean_note = redact_text(note)[:180] if note else ""
        if clean_note:
            patch["evidence"] = list(dict.fromkeys((entry.get("evidence") or []) + [f"fb:{v}:{clean_note}"]))[:20]

        if v == "useful":
            patch["usefulCount"] = int(entry.get("usefulCount", 0)) + 1
            patch["confidence"] = min(0.99, float(entry.get("confidence", 0.7)) + 0.08)
            if entry["status"] == "candidate" and patch["usefulCount"] >= 2:
                patch["status"] = "active"
                patch["freshness"] = "fresh"
                patch["staleReason"] = ""
                patch["verifiedAt"] = _now_iso()
            elif entry["status"] == "stale" and patch["usefulCount"] > int(entry.get("staleCount", 0)):
                patch["status"] = "active"
                patch["freshness"] = "fresh"
                patch["staleReason"] = ""
                patch["verifiedAt"] = _now_iso()
            elif entry.get("freshness") == "aging":
                patch["freshness"] = "fresh"
                patch["staleReason"] = ""
                patch["verifiedAt"] = _now_iso()
        else:
            patch["staleCount"] = int(entry.get("staleCount", 0)) + 1
            patch["confidence"] = max(0.15, float(entry.get("confidence", 0.7)) - 0.18)
            if not entry["pinned"] and (v == "contradicted" or patch["staleCount"] >= 2):
                patch["status"] = "stale"
                patch["freshness"] = "stale"
                patch["staleReason"] = clean_note or ("被标记存在冲突" if v == "contradicted" else "多次反馈过时")
            elif not entry["pinned"]:
                patch["freshness"] = "aging"
                patch["staleReason"] = clean_note or "收到过时反馈待核验"

        updated = store.upsert_entry(
            patch,
            actor=actor,
            harness=harness,
            reason=f"feedback:{v}",
            allow_pinned_override=True,
        )
        self.scheduler.notify_change(proj, f"feedback:{v}")
        return {"ok": True, "vote": v, "item": updated}

    def save_entry_admin(self, payload: dict[str, Any], *, actor: str = "operator", harness: str = "cockpit") -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        clean = sanitize_entry_payload(payload)
        if clean.get("delete") and clean.get("id"):
            deleted = store.delete_entry(str(clean["id"]), actor=actor, harness=harness)
            return {"ok": deleted, "deleted": deleted, "id": clean["id"]}
        saved = store.upsert_entry(
            clean,
            actor=actor,
            harness=harness,
            reason="admin_save",
            allow_pinned_override=True,
        )
        from_gap = str(payload.get("fromGap") or "").strip()
        if from_gap:
            try:
                store.resolve_gap(
                    saved["projectKey"],
                    from_gap,
                    status="filled",
                    entry_id=saved["id"],
                    reason="已补建知识卡",
                    actor=actor,
                    harness=harness or "cockpit",
                )
            except Exception:
                pass
        return {"ok": True, "item": saved}

    def _resolve_llm_provider(self, cfg: dict[str, Any]) -> dict[str, Any] | None:
        mode = str(cfg.get("llmMode") or "auto")
        if mode == "structural":
            return None
        openai_store = getattr(getattr(self.board, "runner", None), "openai_store", None)
        if openai_store is None:
            return None
        pid = str(cfg.get("providerId") or "").strip() if mode == "provider" else ""
        try:
            if pid:
                p = openai_store.get_provider(pid, include_secret=True)
                if p and p.get("baseUrl") and p.get("model"):
                    return dict(p)
            return collaboration_memory._resolve_compressor_provider_secret(self.board, pid)
        except Exception:
            return None

    def collect_signals(self, project_key: str, repo_root: str = "") -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        git_commits: list[str] = []
        if repo_root and (Path(repo_root) / ".git").exists():
            try:
                proc = subprocess.run(
                    ["git", "-C", repo_root, "log", "-n", "20", "--oneline"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if proc.returncode == 0:
                    git_commits = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()][:20]
            except Exception:
                pass

        tasks_summary: list[dict[str, Any]] = []
        verifications: list[dict[str, Any]] = []
        mcp_fixes: list[dict[str, Any]] = []
        autonomy_notes: list[dict[str, Any]] = []
        storage = getattr(self.board, "storage", None)
        if storage is not None and hasattr(storage, "conn"):
            try:
                with storage._db_lock:
                    rows = storage.conn.execute(
                        "SELECT id, title, status, note, scope_json, updated_at FROM tasks "
                        "WHERE project = ? ORDER BY id DESC LIMIT 15",
                        (proj,),
                    ).fetchall()
                    for r in rows:
                        tasks_summary.append({
                            "id": r["id"],
                            "title": r["title"],
                            "status": r["status"],
                            "note": str(r["note"] or "")[:160],
                            "updatedAt": r["updated_at"],
                        })
                    vrows = storage.conn.execute(
                        "SELECT tv.command, tv.passed, tv.summary, tv.created_at FROM task_verifications tv "
                        "JOIN tasks t ON t.id = tv.task_id WHERE t.project = ? ORDER BY tv.id DESC LIMIT 15",
                        (proj,),
                    ).fetchall()
                    for v in vrows:
                        verifications.append({
                            "command": str(v["command"] or "")[:200],
                            "passed": bool(v["passed"]),
                            "summary": str(v["summary"] or "")[:140],
                        })
                    try:
                        erows = storage.conn.execute(
                            "SELECT id, server_name, error_summary, fix_summary FROM mcp_errors "
                            "WHERE project = ? AND fix_summary != '' ORDER BY id DESC LIMIT 10",
                            (proj,),
                        ).fetchall()
                        for er in erows:
                            mcp_fixes.append({
                                "id": er["id"],
                                "server": str(er["server_name"] or "")[:60],
                                "error": str(er["error_summary"] or "")[:120],
                                "fix": str(er["fix_summary"] or "")[:180],
                            })
                    except Exception:
                        pass
                    try:
                        brows = storage.conn.execute(
                            "SELECT b.entry_type, b.topic, b.body FROM autonomy_blackboard b "
                            "JOIN autonomy_missions m ON m.id = b.mission_id "
                            "WHERE m.project = ? AND b.entry_type IN ('decision', 'finding') ORDER BY b.id DESC LIMIT 10",
                            (proj,),
                        ).fetchall()
                        for br in brows:
                            autonomy_notes.append({
                                "type": str(br["entry_type"] or ""),
                                "topic": str(br["topic"] or "")[:80],
                                "body": str(br["body"] or "")[:200],
                            })
                    except Exception:
                        pass
            except Exception:
                pass

        return {
            "projectKey": proj,
            "gitCommits": git_commits,
            "recentTasks": tasks_summary,
            "verifications": verifications,
            "mcpFixes": mcp_fixes,
            "autonomyNotes": autonomy_notes,
        }

    def _structural_curate(
        self,
        store: KbStore,
        project_key: str,
        signals: dict[str, Any],
        cfg: dict[str, Any],
        *,
        dry_run: bool,
        actor: str,
    ) -> dict[str, int]:
        stats = {"promoted": 0, "added": 0, "updated": 0, "archived": 0, "invalidated": 0}
        entries = store.list_entries(project_key=project_key, exclude_statuses=("archived",), limit=500)

        # 1. Auto-promote high-confidence candidates
        for e in entries:
            if e["status"] == "candidate" and (e["usefulCount"] >= 1 or e["confidence"] >= 0.78):
                if not dry_run:
                    store.upsert_entry({**e, "status": "active"}, actor=actor, harness="curator", reason="auto_promote")
                stats["promoted"] += 1

        # 2. Extract backtest / verification workflows from passing commands
        bt_cmds = [
            v["command"]
            for v in signals.get("verifications") or []
            if v.get("passed") and _BACKTEST_KW.search(v.get("command") or "")
        ]
        if bt_cmds:
            uniq_cmds = list(dict.fromkeys(bt_cmds))[:5]
            eid = f"kb-backtest-{project_key[:22]}"
            ex = store.get_entry(eid)
            if not (ex and ex["pinned"]):
                body = "近期高频通过的回测/评估验证命令（自动沉淀）：\n\n" + "\n".join(f"- `{c}`" for c in uniq_cmds)
                if not dry_run:
                    store.upsert_entry(
                        {
                            "id": eid,
                            "scope": "project",
                            "projectKey": project_key,
                            "category": "backtest_workflow",
                            "title": f"{project_key} 常用回测与评估命令",
                            "summary": f"自动沉淀 {len(uniq_cmds)} 条近期通过的回测/评估命令",
                            "body": body,
                            "tags": ["backtest", "auto"],
                            "status": "active",
                            "confidence": 0.85,
                            "sourceHarness": "gateway",
                            "sourceActor": actor,
                        },
                        actor=actor,
                        harness="curator",
                        reason="extract_backtest",
                    )
                stats["updated" if ex else "added"] += 1

        # 2b. Extract resolved MCP error fixes into pitfall_fix candidates
        for mf in (signals.get("mcpFixes") or [])[:3]:
            fix_txt = str(mf.get("fix") or "").strip()
            err_txt = str(mf.get("error") or "").strip()
            srv_txt = str(mf.get("server") or "mcp").strip()
            if not fix_txt or not err_txt:
                continue
            mf_id = f"kb-mcpfix-{mf.get('id')}"
            if not store.get_entry(mf_id):
                if not dry_run:
                    store.upsert_entry(
                        {
                            "id": mf_id,
                            "scope": "project" if project_key != GLOBAL_PROJECT else "global",
                            "projectKey": project_key,
                            "category": "pitfall_fix",
                            "title": kb_quality.normalize_single_line(f"MCP [{srv_txt}] 排障: {err_txt}", 110),
                            "summary": kb_quality.normalize_single_line(fix_txt, 220),
                            "body": f"**触发 MCP**: `{srv_txt}`\n**报错**: {err_txt}\n**修复**: {fix_txt}",
                            "tags": ["mcp-fix", srv_txt[:24]],
                            "status": "candidate",
                            "confidence": 0.75,
                            "sourceHarness": "gateway",
                            "sourceActor": actor,
                        },
                        actor=actor,
                        harness="curator",
                        reason="extract_mcp_fix",
                    )
                stats["added"] += 1

        # 3. Enforce maxActiveEntries budget (exempt pinned, episode, and wiki mirror entries)
        max_active = int(cfg.get("maxActiveEntries") or 120)
        actives = [
            e for e in store.list_entries(project_key=project_key, status="active", limit=500)
            if not e["pinned"]
            and e.get("category") != "episode"
            and str(e.get("sourceHarness") or "") != "wiki"
            and not str(e.get("id") or "").startswith("kb-wiki-")
        ]
        if len(actives) > max_active:
            actives.sort(key=lambda r: (r["usefulCount"], r["hitCount"], r["confidence"], r["updatedAt"]))
            to_archive = actives[: len(actives) - max_active]
            for e in to_archive:
                if not dry_run:
                    store.upsert_entry({**e, "status": "archived"}, actor=actor, harness="curator", reason="budget_archive")
                stats["archived"] += 1

        # 3b. Enforce episode retention budget (max 120 active episodes per project)
        episodes = [
            e for e in store.list_entries(project_key=project_key, category="episode", status="active", limit=500)
            if not e["pinned"]
        ]
        if len(episodes) > 120:
            episodes.sort(key=lambda r: r.get("updatedAt") or "")
            for e in episodes[: len(episodes) - 120]:
                if not dry_run:
                    store.upsert_entry({**e, "status": "archived"}, actor=actor, harness="curator", reason="episode_retention")
                stats["archived"] += 1

        return stats

    def _llm_curate(
        self,
        store: KbStore,
        project_key: str,
        signals: dict[str, Any],
        provider: dict[str, Any],
        cfg: dict[str, Any],
        *,
        dry_run: bool,
        actor: str,
        trigger: str = "manual",
    ) -> tuple[dict[str, int], str, dict[str, Any]]:
        entries = store.list_entries(project_key=project_key, exclude_statuses=("archived",), limit=250)
        compact_entries = [
            {
                "id": e["id"],
                "category": e["category"],
                "title": e["title"],
                "summary": e["summary"],
                "status": e["status"],
                "pinned": e["pinned"],
                "usefulCount": e["usefulCount"],
                "staleCount": e["staleCount"],
            }
            for e in entries
            if e["status"] != "archived"
        ][:80]
        from . import kb_evolve
        _store_tmp, engine_tmp, _cfg_tmp = self._ensure_engine()
        gaps = store.query_gaps(project_key, days=14, limit=5)
        dup_list = kb_evolve.lint(store, engine_tmp, project_key, "").get("duplicates") or []
        prompt_payload = {
            "projectKey": project_key,
            "existingEntries": compact_entries,
            "signals": signals,
            "gaps": gaps,
            "possibleDuplicates": dup_list[:5],
        }
        budget = int(cfg.get("maxTokensPerRun") or 16000)
        raw_json = json.dumps(prompt_payload, ensure_ascii=False)
        if estimate_tokens(raw_json) > budget:
            prompt_payload["possibleDuplicates"] = dup_list[:3]
            prompt_payload["existingEntries"] = compact_entries[:40]
            if isinstance(signals, dict):
                prompt_payload["signals"] = {
                    k: (v[:10] if isinstance(v, list) else v) for k, v in signals.items()
                }
            raw_json = json.dumps(prompt_payload, ensure_ascii=False)
            if estimate_tokens(raw_json) > budget:
                prompt_payload["existingEntries"] = compact_entries[:20]
                raw_json = json.dumps(prompt_payload, ensure_ascii=False)
        allowed_ids = {str(e.get("id") or "") for e in compact_entries if e.get("id")}

        messages = [
            {
                "role": "system",
                "content": (
                    "You are the AllHarness Sleep-Time Knowledge Base Curator. "
                    "Given existing KB entries, recent dev/backtest signals, query gaps, and possibleDuplicates, output STRICT JSON ONLY:\n"
                    '{"summary":"one sentence","actions":[{"op":"ADD|UPDATE|PROMOTE|INVALIDATE|MERGE","id":"optional","intoId":"for MERGE",'
                    '"category":"user_habit|hotspot|backtest_workflow|architecture_rule|pitfall_fix",'
                    '"title":"...","summary":"...","body":"concise <=400 chars","tags":["..."],"fileRefs":["..."]}]}\n'
                    "Rules: NEVER modify pinned=true entries. Never fabricate secrets. Category must NOT be episode. Max 6 actions."
                ),
            },
            {"role": "user", "content": raw_json},
        ]
        res = openai_api.stream_chat_completion(provider, messages, temperature=0.15, max_tokens=1600, stream=False, timeout_sec=45)
        parsed = _extract_json_object(str(res.get("content") or ""))
        if not parsed:
            raise ValueError("LLM 治理返回非合法 JSON")

        stats = {"promoted": 0, "added": 0, "updated": 0, "archived": 0, "invalidated": 0}
        actions = parsed.get("actions") if isinstance(parsed.get("actions"), list) else []
        for act in actions[:8]:
            if not isinstance(act, dict):
                continue
            op = str(act.get("op") or "").upper()
            eid = str(act.get("id") or "").strip()
            if eid and eid not in allowed_ids:
                continue
            ex = store.get_entry(eid) if eid else None
            if ex and (ex["pinned"] or ex.get("projectKey") != project_key):
                continue
            if op == "PROMOTE" and ex:
                if not dry_run:
                    store.upsert_entry({**ex, "status": "active", "confidence": max(0.8, ex["confidence"])}, actor=actor, harness="llm-curator", reason="llm_promote")
                stats["promoted"] += 1
            elif op == "INVALIDATE" and ex:
                if not dry_run:
                    store.upsert_entry({**ex, "status": "stale"}, actor=actor, harness="llm-curator", reason="llm_invalidate")
                stats["invalidated"] += 1
            elif op == "MERGE" and ex:
                into_id = str(act.get("intoId") or "").strip()
                if into_id and into_id != eid:
                    if not dry_run:
                        try:
                            kb_evolve.merge_entries(store, project_key, eid, into_id, actor=actor)
                        except Exception:
                            continue
                    stats["updated"] += 1
            elif op in ("ADD", "UPDATE"):
                clean = sanitize_entry_payload(act)
                if not clean.get("title"):
                    continue
                req_cat = str(clean.get("category") or "")
                safe_cat = req_cat if (req_cat in CATEGORIES and req_cat != "episode") else (ex["category"] if ex else "architecture_rule")
                if not dry_run:
                    store.upsert_entry(
                        {
                            **(ex or {}),
                            "id": ex["id"] if ex else "",
                            "scope": "project" if project_key != GLOBAL_PROJECT else "global",
                            "projectKey": project_key,
                            "category": safe_cat,
                            "title": clean["title"],
                            "summary": clean.get("summary") or clean["title"],
                            "body": clean.get("body") or clean.get("summary") or clean["title"],
                            "tags": clean.get("tags") or [],
                            "fileRefs": clean.get("fileRefs") or [],
                            "status": ex["status"] if ex else ("candidate" if trigger == "nightly" else "active"),
                            "confidence": ex["confidence"] if ex else 0.8,
                            "sourceHarness": "gateway",
                            "sourceActor": actor,
                        },
                        actor=actor,
                        harness="llm-curator",
                        reason=f"llm_{op.lower()}",
                    )
                stats["updated" if ex else "added"] += 1

        return stats, str(parsed.get("summary") or "LLM curation completed")[:240], dict(res.get("usage") or {})

    def curate_project(
        self,
        project_key: str,
        *,
        trigger: str = "manual",
        dry_run: bool = False,
        actor: str = "curator",
    ) -> dict[str, Any]:
        store, engine, cfg = self._ensure_engine()
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        run_id = f"cur-{uuid.uuid4().hex[:10]}"
        started_at = _now_iso()
        snap_id = "" if dry_run else store.create_snapshot(proj, run_id)
        repo_root = self._resolve_project_root(proj)

        hotspot_res: dict[str, Any] = {}
        drift_res: dict[str, Any] = {}
        wiki_res: dict[str, Any] = {}
        if not dry_run and repo_root and proj != GLOBAL_PROJECT:
            hotspot_res = engine.refresh_git_hotspots(proj, repo_root)
            drift_res = engine.audit_freshness(proj, repo_root)
            try:
                wiki_res = self.wiki_store().audit_wiki_freshness(proj, repo_root)
            except Exception:
                wiki_res = {}

        signals = self.collect_signals(proj, repo_root)
        provider = self._resolve_llm_provider(cfg)
        mode = "structural"
        model_name = "structural-local"
        token_usage: dict[str, Any] = {}
        diff_summary = ""
        error_msg = ""

        if provider is not None:
            st_base = self._structural_curate(store, proj, signals, cfg, dry_run=dry_run, actor=actor)
            try:
                stats, diff_summary, token_usage = self._llm_curate(
                    store, proj, signals, provider, cfg, dry_run=dry_run, actor=actor, trigger=trigger
                )
                mode = "llm"
                model_name = str(provider.get("model") or provider.get("name") or "")
                for k, v in st_base.items():
                    stats[k] = int(stats.get(k, 0)) + int(v or 0)
            except Exception as exc:
                error_msg = f"LLM 降级为结构化治理: {str(exc)[:120]}"
                stats = st_base
        else:
            stats = self._structural_curate(store, proj, signals, cfg, dry_run=dry_run, actor=actor)

        if not diff_summary:
            diff_summary = (
                f"新增 {stats['added']} · 更新 {stats['updated']} · 晋升 {stats['promoted']} · "
                f"标疑 {stats['invalidated']} · 归档 {stats['archived']}"
            )
            if hotspot_res.get("updated"):
                diff_summary += " · 刷新Git热点"
            if drift_res.get("markedStale"):
                diff_summary += f" · 漂移标疑 {drift_res['markedStale']}"
            if wiki_res.get("stale") or wiki_res.get("deprecated"):
                diff_summary += f" · Wiki过时 {wiki_res.get('stale', 0) + wiki_res.get('deprecated', 0)}"

        if not dry_run and cfg.get("mirrorToProjectRepo") and repo_root:
            store.sync_project_mirror(proj, repo_root)

        run_record = {
            "runId": run_id,
            "projectKey": proj,
            "trigger": trigger,
            "mode": mode,
            "model": model_name,
            "status": "dry_run" if dry_run else "completed",
            "stats": stats,
            "diffSummary": diff_summary,
            "snapshotId": snap_id,
            "tokenUsage": token_usage,
            "error": error_msg,
            "startedAt": started_at,
            "finishedAt": _now_iso(),
        }
        if not dry_run:
            store.record_curate_run(run_record)
        heal_res: dict[str, Any] | None = None
        if trigger == "nightly" and not dry_run:
            try:
                from . import kb_evolve
                heal_res = kb_evolve.heal_project(self, proj, trigger="nightly-heal")
            except Exception:
                heal_res = None
        out = {"ok": True, "run": run_record}
        if heal_res is not None:
            out["heal"] = heal_res
        return out

    def curate_all(self, *, trigger: str = "manual", dry_run: bool = False, actor: str = "curator") -> dict[str, Any]:
        keys: list[str] = [GLOBAL_PROJECT]
        try:
            from . import project_ai_context

            for p in project_ai_context.list_active_projects(self.board, include_runtime=False, include_paths=False):
                k = norm_project_key(str(p.get("key") or ""))
                if k and k not in keys:
                    keys.append(k)
        except Exception:
            pass
        if len(keys) == 1 and getattr(self.board, "default_project", ""):
            k = norm_project_key(str(self.board.default_project))
            if k and k not in keys:
                keys.append(k)
        results = [self.curate_project(k, trigger=trigger, dry_run=dry_run, actor=actor)["run"] for k in keys]
        return {"ok": True, "runs": results, "count": len(results)}

    def rollback(self, project_key: str, snapshot_id: str, *, actor: str = "operator") -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        return store.rollback_snapshot(norm_project_key(project_key) or GLOBAL_PROJECT, snapshot_id, actor=actor)

    def rebuild(self, *, project_key: str = "") -> dict[str, Any]:
        store, engine, _cfg = self._ensure_engine()
        res = store.rebuild_index_from_markdown()
        if project_key and project_key != GLOBAL_PROJECT:
            repo_root = self._resolve_project_root(project_key)
            if repo_root:
                res["hotspots"] = engine.refresh_git_hotspots(project_key, repo_root)
        return res

    def overview(self, project_key: str = "", *, category: str = "", status: str = "", query: str = "") -> dict[str, Any]:
        store, engine, cfg = self._ensure_engine()
        proj = norm_project_key(project_key) or str(getattr(self.board, "default_project", "") or GLOBAL_PROJECT)
        projects: list[dict[str, Any]] = [{"key": GLOBAL_PROJECT, "label": "全局用户习惯 (_global)", "path": ""}]
        try:
            from . import project_ai_context

            for p in project_ai_context.list_active_projects(self.board, include_runtime=False, include_paths=True):
                k = norm_project_key(str(p.get("key") or ""))
                if k:
                    projects.append({"key": k, "label": p.get("label") or k, "path": p.get("rootPath") or ""})
        except Exception:
            pass

        if query.strip():
            search_res = engine.search(
                proj,
                query,
                category=category,
                include_global=(proj == GLOBAL_PROJECT),
                include_candidates=True,
                limit=50,
            )
            entries = [store.get_entry(it["id"]) or it for it in search_res["items"]]
            if status:
                entries = [e for e in entries if e["status"] == status]
        else:
            entries = store.list_entries(
                project_key=proj,
                category=category if category in CATEGORIES else "",
                status=status if status in STATUSES else "",
                include_global=False,
                limit=300,
            )

        providers: list[dict[str, Any]] = []
        openai_store = getattr(getattr(self.board, "runner", None), "openai_store", None)
        if openai_store is not None:
            try:
                for p in openai_store.list_providers():
                    providers.append({"id": p.get("id"), "name": p.get("name"), "model": p.get("model")})
            except Exception:
                pass

        return {
            "ok": True,
            "projectKey": proj,
            "projects": projects,
            "config": cfg,
            "scheduler": self.scheduler.status(cfg),
            "brief": engine.get_brief(proj, storage_root=cfg["storageRoot"]),
            "entries": entries,
            "runs": store.list_curate_runs(project_key="" if proj == GLOBAL_PROJECT else proj, limit=20),
            "snapshots": store.list_snapshots(proj, limit=15),
            "providers": providers,
        }


    def wiki_store(self):
        from .kb_wiki import WikiStore
        store, _eng, _cfg = self._ensure_engine()
        with self._lock:
            if self._wiki_store is None or getattr(self._wiki_store, "kb_store", None) is not store:
                self._wiki_store = WikiStore(store)
            return self._wiki_store


def render_prompt_kb_block(
    board: Any,
    project_key: str,
    *,
    objective: str = "",
    max_tokens: int = 240,
) -> str:
    """Render a compact, token-budgeted KB block for Harness / Multi-Agent prompts.

    Returns empty string when the KB has no active entries yet so empty test rooms
    remain unaffected.
    """
    if board is None:
        return ""
    try:
        mgr = manager(board)
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        store, engine, cfg = mgr._ensure_engine()
        # Fast check: if no active entries in project or _global, return ""
        rows = store.list_entries(project_key=proj, status="active", include_global=True, limit=5)
        if not rows:
            return ""
        brief = engine.get_brief(proj, max_tokens=min(max_tokens, 200), storage_root=cfg["storageRoot"])
        parts = [brief.get("markdown") or ""]
        if objective.strip():
            hits = engine.search(proj, objective[:160], include_global=True, limit=3).get("items") or []
            brief_text = parts[0]
            extra_hits = [h for h in hits if h["id"] not in brief_text][:2]
            if extra_hits:
                fmt_hits: list[str] = []
                for h in extra_hits:
                    fr = str(h.get("freshness") or "fresh")
                    warn = ""
                    if fr == "deprecated":
                        warn = f"[⛔已废弃→{h.get('supersededBy') or '见替代'}] "
                    elif fr == "stale" or h.get("status") == "stale":
                        warn = f"[⚠疑似过时: {str(h.get('staleReason') or '代码已变更')[:30]}] "
                    fmt_hits.append(f"{warn}[{h['id']}] {h['title']} — {h['summary'][:60]}")
                parts.append("相关命中: " + "; ".join(fmt_hits))
        block = "\n".join(p for p in parts if p).strip()
        while len(block) > 100 and estimate_tokens(block) > max_tokens:
            block = block[: int(len(block) * 0.85)].rstrip() + "…"
        return block
    except Exception:
        return ""


def archive_compaction_raw_to_kb(
    board: Any,
    room: dict[str, Any] | None,
    *,
    raw_text: str,
    compaction_epoch: int = 0,
    run_id: str = "",
    summary: str = "",
    extra_tags: list[str] | None = None,
    archive_ref: str = "",
    file_refs: list[str] | None = None,
) -> dict[str, Any] | None:
    """Archive pre-compaction raw room transcript/outputs into the room's bound project KB for later retrieval."""
    if board is None or not str(raw_text or "").strip():
        return None
    try:
        mgr = manager(board)
        store, _engine, _cfg = mgr._ensure_engine()
        room_dict = room if isinstance(room, dict) else {}
        room_id = str(room_dict.get("id") or "").strip()
        room_name = str(room_dict.get("name") or room_id[:8] or "群聊").strip()
        proj = norm_project_key(str(room_dict.get("projectId") or "")) or GLOBAL_PROJECT
        scope = "global" if proj == GLOBAL_PROJECT else "project"
        cleaned_raw = redact_text(str(raw_text or "")).strip()
        if not cleaned_raw:
            return None

        # Split into <= 3800-char chunks (up to 16 chunks per compaction epoch) with in-batch dedup.
        chunk_size = 3800
        max_chunks = 16
        chunks: list[str] = []
        seen_fps: set[str] = set()
        pos = 0
        total_len = len(cleaned_raw)
        while pos < total_len and len(chunks) < max_chunks:
            end = min(total_len, pos + chunk_size)
            if end < total_len:
                nl = cleaned_raw.rfind("\n", pos + int(chunk_size * 0.6), end)
                if nl > pos:
                    end = nl
            piece = cleaned_raw[pos:end].strip()
            if piece:
                fp = kb_quality.body_fingerprint(piece)
                if fp not in seen_fps:
                    seen_fps.add(fp)
                    chunks.append(piece)
            pos = end

        truncated = pos < total_len
        dropped_chars = max(0, total_len - pos)
        if not chunks:
            return None

        category = "episode"
        base_tags = ["compact-archive", "collaboration"]
        if room_id:
            base_tags.append(f"room:{room_id[:12]}")
        if compaction_epoch > 0:
            base_tags.append(f"epoch:{compaction_epoch}")
        if room_name:
            base_tags.append(room_name[:28])
        for t in (extra_tags or []):
            ts = str(t or "").strip()[:32]
            if ts and ts not in base_tags:
                base_tags.append(ts)

        ts_label = time.strftime("%m-%d %H:%M")
        epoch_tag = f"E{compaction_epoch}" if compaction_epoch > 0 else "M"
        room_seed = room_id or room_name or "room"
        room_hash = hashlib.sha256(room_seed.encode("utf-8")).hexdigest()[:8]
        safe_room = kb_quality.normalize_single_line(redact_text(room_name), 24)
        topic_hint = kb_quality.normalize_single_line(redact_text(summary), 60)

        entry_ids: list[str] = []
        total_chunks = len(chunks)
        for idx, chunk in enumerate(chunks, 1):
            part_suffix = f" ({idx}/{total_chunks})" if total_chunks > 1 else ""
            title = f"群聊压缩原文[{safe_room}·{epoch_tag}]{part_suffix}"[:118]
            sum_text = kb_quality.extract_chunk_summary(chunk, idx, total_chunks, topic_hint=topic_hint)
            header = (
                f"> 归档来源：群聊 `{safe_room}` (`room:{room_id[:12]}`) · 纪元 `{epoch_tag}` · 时间 `{ts_label}`"
                + (f" · 任务 `{str(run_id)[:8]}`" if run_id else "")
                + (f" · 无损原文档案 `{archive_ref}`" if archive_ref else "")
                + (f" · 截断丢弃 {dropped_chars} 字符" if (truncated and idx == total_chunks) else "")
                + f" · 切片 {idx}/{total_chunks}\n\n"
            )
            body = (header + chunk)[:3980]
            clean_file_refs = [str(r)[:240] for r in (file_refs or []) if str(r or "").strip()][:12]
            if archive_ref and archive_ref not in clean_file_refs:
                clean_file_refs.insert(0, str(archive_ref)[:240])
            idem_id = f"kb-ep-cmp-{room_hash}-{epoch_tag.lower()}-p{idx:02d}"
            saved = store.upsert_entry(
                {
                    "id": idem_id,
                    "scope": scope,
                    "projectKey": proj,
                    "category": category,
                    "title": title,
                    "summary": sum_text,
                    "body": body,
                    "tags": base_tags[:16],
                    "fileRefs": clean_file_refs,
                    "evidence": [x for x in (f"room:{room_id}" if room_id else "", f"collab_run:{run_id}" if run_id else "", f"compact_epoch:{compaction_epoch}") if x],
                    "status": "active",
                    "pinned": False,
                    "confidence": 0.84,
                    "sourceHarness": "collaboration-compact",
                    "sourceActor": "compaction-archive",
                },
                actor="compaction-archive",
                harness="collaboration-compact",
                reason="compaction_raw_archive",
                allow_pinned_override=False,
                refresh_index=False,
            )
            if saved and saved.get("id"):
                entry_ids.append(str(saved["id"]))

        # Archive leftover tail chunks from an earlier larger archive of the same (room, epoch)
        for stale_idx in range(total_chunks + 1, max_chunks + 1):
            old_id = f"kb-ep-cmp-{room_hash}-{epoch_tag.lower()}-p{stale_idx:02d}"
            old_ent = store.get_entry(old_id)
            if old_ent and old_ent.get("status") != "archived" and not old_ent.get("pinned"):
                store.upsert_entry(
                    {**old_ent, "status": "archived"},
                    actor="compaction-archive",
                    harness="collaboration-compact",
                    reason="compaction_shrink_tail",
                    refresh_index=False,
                )
        store.refresh_index(proj)
        return {
            "ok": True,
            "projectKey": proj,
            "entryIds": entry_ids,
            "chunks": len(entry_ids),
            "chars": len(cleaned_raw),
            "truncated": truncated,
            "droppedChars": dropped_chars,
        }
    except Exception:
        return None


def recall_room_kb_context(
    board: Any,
    project_key: str,
    *,
    room_id: str = "",
    query: str = "",
    max_tokens: int = 480,
    limit: int = 4,
) -> str:
    """Retrieve gap-filling evidence from the bound project KB (including archived pre-compaction room records)."""
    if board is None:
        return ""
    try:
        mgr = manager(board)
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        store, engine, _cfg = mgr._ensure_engine()
        q = str(query or "").strip()
        if not q and room_id:
            q = f"room:{room_id[:12]}"
        if not q:
            return ""
        res = engine.search(
            proj,
            q[:220],
            include_global=True,
            include_candidates=False,
            include_episodes=True,
            limit=max(limit, 6),
        )
        items = res.get("items") or []
        if not items and room_id:
            res = engine.search(
                proj,
                f"room:{room_id[:12]}",
                include_global=True,
                include_candidates=False,
                include_episodes=True,
                limit=limit,
            )
            items = res.get("items") or []
        if not items:
            return ""
        room_tag = f"room:{room_id[:12]}" if room_id else ""
        filtered_items = []
        for it in items:
            tags = it.get("tags") or []
            if "compact-archive" in tags and room_tag:
                other_room_tags = [t for t in tags if str(t).startswith("room:")]
                if other_room_tags and room_tag not in other_room_tags:
                    continue
            filtered_items.append(it)
        if not filtered_items:
            return ""
        ranked = sorted(
            filtered_items,
            key=lambda it: (
                1 if it.get("category") != "episode" else 0,
                1 if (room_tag and room_tag in (it.get("tags") or [])) else 0,
                float(it.get("score") or 0.0),
            ),
            reverse=True,
        )[:limit]
        ids = [str(it["id"]) for it in ranked if it.get("id")]
        full_map = {
            str(e["id"]): e
            for e in (engine.get_entries(proj, ids).get("items") or [])
            if isinstance(e, dict) and e.get("id")
        }
        lines: list[str] = []
        used_tok = 0
        for it in ranked:
            eid = str(it.get("id") or "")
            full = full_map.get(eid) or {}
            body = str(full.get("body") or it.get("summary") or "").strip()
            snippet = body[:520] + ("…" if len(body) > 520 else "")
            is_arch = "compact-archive" in (it.get("tags") or [])
            prefix = "[压缩原文归档]" if is_arch else "[知识卡]"
            block = f"- {prefix}[{eid}] {it.get('title', '')}\n  {snippet}"
            tok = estimate_tokens(block)
            if used_tok + tok > max_tokens and lines:
                break
            lines.append(block)
            used_tok += tok
        return "\n".join(lines).strip()
    except Exception:
        return ""


def ingest_collaboration_run(board: Any, run: dict[str, Any]) -> dict[str, Any] | None:
    """Automatically extract a candidate KB card when a collaboration run is accepted or answered."""
    if board is None or not isinstance(run, dict):
        return None
    if run.get("kbIngested"):
        return None
    try:
        mgr = manager(board)
        bound = run.get("project") or {}
        proj = norm_project_key(str(bound.get("key") or "")) or GLOBAL_PROJECT
        objective = str(run.get("objective") or "").strip()
        final = str(run.get("final") or "").strip()
        ledger = run.get("ledger") or {}
        decisions = [str(d).strip() for d in (ledger.get("decisions") or []) if str(d).strip()]
        facts = [str(f).strip() for f in (ledger.get("facts") or []) if str(f).strip()]
        limits = [str(x).strip() for x in ((run.get("review") or {}).get("limitations") or []) if str(x).strip()]
        if not objective or (not decisions and not facts and len(final) < 30):
            return None
        obj_stripped = re.sub(r"[\W_]+", "", objective, flags=re.UNICODE)
        if len(obj_stripped) < 6 or re.match(
            r"^(你好|您好|hi|hello|hey|test|测试|在吗|ok|好的)[\W_]*$",
            objective,
            flags=re.IGNORECASE,
        ):
            return None
        room_name = kb_quality.normalize_single_line(redact_text(str((run.get("room") or {}).get("name") or "")), 32)
        title = kb_quality.normalize_single_line(redact_text(f"协作结论: {objective[:72]}"), 120)
        raw_sum = decisions[0] if decisions else (facts[0] if facts else final.splitlines()[0])
        summary = kb_quality.normalize_single_line(redact_text(raw_sum), 220)
        is_junk, _ = kb_quality.is_junk_entry({"title": title, "summary": summary, "body": final, "category": "architecture_rule"})
        if is_junk:
            return None
        body_parts = [f"来自多 Agent 协作任务 `{run.get('id')}`" + (f"（群聊：{room_name}）" if room_name else "") + "：", "", f"**目标**：{objective[:240]}"]
        if facts:
            body_parts.append("\n**核心事实**：\n" + "\n".join(f"- {f[:180]}" for f in facts[:5]))
        if decisions:
            body_parts.append("\n**核心决策**：\n" + "\n".join(f"- {d[:180]}" for d in decisions[:5]))
        if final:
            body_parts.append(f"\n**结论摘要**：\n{final[:700]}")
        if limits:
            body_parts.append("\n**局限与风险**：\n" + "\n".join(f"- {x[:160]}" for x in limits[:4]))
        category = "architecture_rule"
        tags = ["collaboration", "auto-recorded"]
        if room_name:
            tags.append(room_name[:32])
        return mgr.propose(
            proj,
            {
                "scope": "global" if proj == GLOBAL_PROJECT else "project",
                "category": category,
                "title": title,
                "summary": summary,
                "body": "\n".join(body_parts),
                "tags": tags,
                "evidence": [f"collab_run:{run.get('id')}"],
            },
            actor="collaboration-auto",
            harness="collaboration",
            is_operator=False,
            allow_global_candidate=True,
        )
    except Exception:
        return None


def ingest_note(
    board: Any,
    *,
    project: str = "_global",
    title: str,
    content: str,
    tags: list[str] | None = None,
    category: str = "architecture_rule",
) -> dict[str, Any] | None:
    """Ingest a standalone note (e.g. autonomous research meta-review) as a candidate KB card."""
    if board is None or not str(title or "").strip() or not str(content or "").strip():
        return None
    try:
        mgr = manager(board)
        proj = norm_project_key(project) or GLOBAL_PROJECT
        clean_content = str(content).strip()
        first_line = next((ln.strip() for ln in clean_content.splitlines() if ln.strip()), "")
        summary = (first_line or clean_content)[:200]
        cat = category if category in CATEGORIES and category != "episode" else "architecture_rule"
        return mgr.propose(
            proj,
            {
                "scope": "global" if proj == GLOBAL_PROJECT else "project",
                "category": cat,
                "title": kb_quality.normalize_single_line(redact_text(title), 120),
                "summary": kb_quality.normalize_single_line(redact_text(summary), 200),
                "body": clean_content[:2400],
                "tags": [str(t).strip()[:40] for t in (tags or []) if str(t).strip()][:15],
                "status": "candidate",
            },
            actor="research-debate",
            harness="autonomous-research",
            is_operator=False,
            allow_global_candidate=True,
        )
    except Exception:
        return None


def _norm_scope_list(scope: Any) -> list[str]:
    if isinstance(scope, str):
        try:
            scope = json.loads(scope)
        except Exception:
            scope = [scope]
    if not isinstance(scope, (list, tuple, set)):
        return []
    return [str(s).strip().replace("\\", "/") for s in scope if str(s).strip()]


def build_task_kb_pack(
    board: Any,
    project_key: str,
    *,
    title: str = "",
    scope: Any = None,
    note: str = "",
    max_tokens: int = 360,
) -> dict[str, Any]:
    """Build a compact task-scoped KB pack for claim/handoff and record hit counts."""
    empty = {"markdown": "", "ids": [], "items": []}
    if board is None:
        return empty
    try:
        mgr = manager(board)
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        store, engine, _cfg = mgr._ensure_engine()
        scope_list = _norm_scope_list(scope)
        scope_set = set(scope_list)

        ref_hits: list[dict[str, Any]] = []
        if scope_set:
            for e in store.list_entries(project_key=proj, exclude_categories=("episode",), exclude_statuses=("archived",), limit=500):
                if str(e.get("id") or "").startswith("kb-wiki-"):
                    continue
                erefs = {str(r).strip().replace("\\", "/") for r in (e.get("fileRefs") or []) if str(r).strip()}
                if erefs & scope_set:
                    ref_hits.append(e)
                if len(ref_hits) >= 3:
                    break

        basenames = [Path(s).stem for s in scope_list[:6] if Path(s).stem]
        q_parts = [str(title or "").strip(), " ".join(basenames), str(note or "").strip()[:80]]
        query_str = " ".join(p for p in q_parts if p).strip()[:200]
        search_hits = engine.search(proj, query_str, include_global=True, limit=4).get("items") or [] if query_str else []

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for it in ref_hits + search_hits:
            eid = str(it.get("id") or "")
            if not eid or eid in seen:
                continue
            seen.add(eid)
            merged.append(it)
            if len(merged) >= 5:
                break

        if not merged:
            return empty

        lines: list[str] = []
        kept_ids: list[str] = []
        kept_items: list[dict[str, Any]] = []
        used_tok = 0
        for it in merged:
            fr = str(it.get("freshness") or "fresh")
            warn = "[⛔已废弃] " if fr == "deprecated" else ("[⚠疑似过时] " if (fr == "stale" or it.get("status") == "stale") else "")
            line = f"- {warn}[{it['id']}] {it['title']} — {str(it.get('summary') or '')[:60]}"
            tok = estimate_tokens(line)
            if used_tok + tok > max_tokens and lines:
                break
            lines.append(line)
            used_tok += tok
            kept_ids.append(it["id"])
            kept_items.append({"id": it["id"], "title": it["title"], "summary": it.get("summary") or "", "category": it.get("category") or "", "freshness": fr})

        hit_ids = [it["id"] for it in kept_items if it.get("category") != "episode"]
        if hit_ids:
            store.record_hits(hit_ids)
        return {"markdown": "\n".join(lines), "ids": kept_ids, "items": kept_items}
    except Exception:
        return empty


def ingest_task_event(
    board: Any,
    project_key: str,
    *,
    task_id: Any,
    kind: str,
    actor: str,
    to_agent: str = "",
    note: str = "",
    scope: Any = None,
) -> dict[str, Any] | None:
    """Persist substantive handoff/close notes as episode cards and rebuild graph links."""
    if board is None or kind not in ("handoff", "close"):
        return None
    clean_note = str(note or "").strip()
    min_len = 20 if kind == "handoff" else 40
    if len(re.sub(r"\s+", "", clean_note)) < min_len:
        return None
    if kind == "close" and kb_quality.is_routine_close_noise(clean_note):
        return None
    try:
        mgr = manager(board)
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        store, _eng, _cfg = mgr._ensure_engine()
        scope_list = _norm_scope_list(scope)[:15]
        redacted_note = redact_text(clean_note)
        short_note = kb_quality.normalize_single_line(redacted_note, 40)
        safe_actor = kb_quality.normalize_single_line(redact_text(actor or "agent"), 32)
        safe_to = kb_quality.normalize_single_line(redact_text(to_agent or "?"), 32)
        title = (
            f"交接[#{task_id}] {safe_actor}→{safe_to}: {short_note}"
            if kind == "handoff"
            else f"收工[#{task_id}] {safe_actor}: {short_note}"
        )[:120]
        tags = [t for t in ("task-event", kind, f"task:{task_id}", safe_actor) if t]
        proj_hash = hashlib.sha256(proj.encode("utf-8")).hexdigest()[:8]
        if kind == "close":
            idem_id = f"kb-ep-close-{proj_hash}-{task_id}"[:64]
        else:
            fp = kb_quality.body_fingerprint(redacted_note)[:8]
            idem_id = f"kb-ep-handoff-{proj_hash}-{task_id}-{fp}"[:64]
        entry = store.upsert_entry(
            {
                "id": idem_id,
                "scope": "global" if proj == GLOBAL_PROJECT else "project",
                "projectKey": proj,
                "category": "episode",
                "title": title,
                "summary": kb_quality.normalize_single_line(redacted_note, 220),
                "body": redacted_note[:3000],
                "tags": tags,
                "fileRefs": scope_list,
                "evidence": [f"task:{task_id}"],
                "status": "active",
                "confidence": 0.82,
                "sourceHarness": "board",
                "sourceActor": str(actor or "agent"),
            },
            actor=str(actor or "agent"),
            harness="board",
            reason=f"task_{kind}",
        )
        try:
            from . import kb_evolve
            kb_evolve.link_entry_incremental(store, entry)
        except Exception:
            pass
        return entry
    except Exception:
        return None


def hook_task_handoff(board: Any, task_obj: dict[str, Any], *, task_id: Any, actor: str, to_agent: str, note: str, handoff_note: str) -> tuple[str, dict[str, Any]]:
    """Build task KB pack, append to handoffNote, and record handoff episode."""
    kb_pack = {"markdown": "", "ids": [], "items": []}
    try:
        proj = str(task_obj.get("project") or "")
        t_scope = task_obj.get("scope") or task_obj.get("scope_json")
        kb_pack = build_task_kb_pack(board, proj, title=str(task_obj.get("title") or ""), scope=t_scope, note=note)
        ingest_task_event(board, proj, task_id=task_id, kind="handoff", actor=actor, to_agent=to_agent, note=note, scope=t_scope)
        if kb_pack.get("markdown"):
            handoff_note = (handoff_note + "\n\n### 相关知识卡（接手前先读）\n" + kb_pack["markdown"]).strip()
    except Exception:
        pass
    return handoff_note, kb_pack


def ingest_autonomy_mission(
    board: Any,
    mission: dict[str, Any],
    nodes: list[dict[str, Any]],
    blackboard: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Distill completed Autonomy Mission findings & decisions into a candidate KB card."""
    if board is None or not isinstance(mission, dict):
        return None
    try:
        mgr = manager(board)
        proj = norm_project_key(str(mission.get("project") or "")) or GLOBAL_PROJECT
        title_raw = str(mission.get("title") or mission.get("id") or "").strip()
        if not title_raw:
            return None
        bb_items = [
            b for b in (blackboard or [])
            if isinstance(b, dict) and str(b.get("entryType") or "") in ("decision", "finding")
        ]
        node_lines = [
            f"- `{n.get('key')}` ({n.get('role')}): {kb_quality.normalize_single_line(n.get('outputSummary') or '', 160)}"
            for n in (nodes or [])
            if n.get("status") == "completed" and str(n.get("outputSummary") or "").strip()
        ]
        if not bb_items and not node_lines:
            return None
        summary_src = (
            str(bb_items[0].get("body") or bb_items[0].get("topic") or "")
            if bb_items
            else str(node_lines[0])
        )
        title = kb_quality.normalize_single_line(redact_text(f"自治任务沉淀: {title_raw[:72]}"), 120)
        summary = kb_quality.normalize_single_line(redact_text(summary_src), 220)
        body_parts = [f"来自自治 DAG 任务 `{mission.get('id')}`（目标：{str(mission.get('goal') or '')[:200]}）：", ""]
        if bb_items:
            body_parts.append("**黑板决策与发现**：")
            for b in bb_items[:6]:
                body_parts.append(f"- [{b.get('entryType')}] {b.get('topic') or b.get('nodeKey')}: {redact_text(str(b.get('body') or ''))[:200]}")
            body_parts.append("")
        if node_lines:
            body_parts.append("**节点产出摘要**：")
            body_parts.extend(node_lines[:6])
        return mgr.propose(
            proj,
            {
                "scope": "global" if proj == GLOBAL_PROJECT else "project",
                "category": "architecture_rule",
                "title": title,
                "summary": summary,
                "body": "\n".join(body_parts),
                "tags": ["autonomy-mission", "auto-recorded"],
                "evidence": [f"mission:{mission.get('id')}"],
            },
            actor="autonomy-engine",
            harness="autonomy",
            is_operator=False,
            allow_global_candidate=True,
        )
    except Exception:
        return None


def manager(board: Any) -> KbManager:
    with board.lock:
        value = getattr(board, "kb", None)
        if value is None:
            value = KbManager(board)
            board.kb = value
        return value


def stop_scheduler(board: Any) -> None:
    if board is None:
        return
    kb = getattr(board, "kb", None)
    if kb is not None:
        try:
            kb.close()
        except Exception:
            pass
