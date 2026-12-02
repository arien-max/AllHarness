"""Knowledge Base self-governance manager, signal collector, and nightly sleep curator."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import collaboration_memory, openai_api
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


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return time.strftime("%Y-%m-%d")


def _title_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", str(text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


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
        return {
            "enabled": bool(cfg.get("scheduleEnabled", True)),
            "scheduleTime": str(cfg.get("scheduleTime") or "03:30"),
            "running": self._running_now,
            "lastNightlyDate": self._last_run_date,
            "lastError": self._last_error,
            "threadAlive": bool(self._thread and self._thread.is_alive()),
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
            except Exception as exc:
                self._last_error = str(exc)[:200]
            self._stop_event.wait(30.0)


class KbManager:
    """High-level coordinator for Knowledge Base storage, retrieval, self-governance, and curation."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.state_dir = Path(getattr(board, "dir", "."))
        self._lock = threading.RLock()
        self._store: KbStore | None = None
        self._engine: KbEngine | None = None
        self._store_root: str = ""
        self.scheduler = KbCuratorScheduler(self)

    def get_config(self) -> dict[str, Any]:
        return load_kb_config(self.state_dir)

    def _ensure_engine(self) -> tuple[KbStore, KbEngine, dict[str, Any]]:
        cfg = self.get_config()
        target_root = str(Path(cfg["storageRoot"]).expanduser().resolve())
        with self._lock:
            if self._store is None or self._store_root != target_root:
                if self._store is not None:
                    self._store.close()
                self._store = KbStore(target_root)
                self._engine = KbEngine(self._store)
                self._store_root = target_root
            return self._store, self._engine, cfg

    def close(self) -> None:
        self.scheduler.stop()
        with self._lock:
            if self._store is not None:
                self._store.close()
                self._store = None
                self._engine = None

    def update_config(self, patch: dict[str, Any], *, migrate_existing: bool = False) -> dict[str, Any]:
        cfg = save_kb_config(self.state_dir, patch, migrate_existing=migrate_existing)
        with self._lock:
            if self._store is not None:
                self._store.close()
                self._store = None
                self._engine = None
            store, _eng, _ = self._ensure_engine()
            if migrate_existing or cfg.get("migratedFiles"):
                store.rebuild_index_from_markdown()
        return cfg

    def _resolve_project_root(self, project_key: str) -> str:
        key = norm_project_key(project_key)
        if not key or key == GLOBAL_PROJECT:
            return ""
        hub = getattr(self.board, "hub", None)
        if hub is not None:
            try:
                for p in hub.list_projects():
                    if norm_project_key(str(p.get("key") or "")) == key and p.get("path"):
                        return str(p["path"])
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
        limit: int = 6,
    ) -> dict[str, Any]:
        _store, engine, _cfg = self._ensure_engine()
        return engine.search(
            project_key,
            query,
            category=category,
            include_global=include_global,
            include_candidates=include_candidates,
            limit=limit,
        )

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
    ) -> dict[str, Any]:
        store, _engine, _cfg = self._ensure_engine()
        clean = sanitize_entry_payload(payload)
        req_scope = str(clean.get("scope") or "project").lower()
        if not is_operator:
            proj = norm_project_key(project_key)
            if not proj or proj == GLOBAL_PROJECT:
                raise ValueError("非管理员必须指定具体项目 key")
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
        title = str(clean.get("title") or "").strip()
        if not title:
            raise ValueError("知识卡标题不能为空")

        # Deduplicate against existing entries in same project + category
        existing_list = store.list_entries(project_key=proj, category=cat, limit=200)
        new_toks = _title_tokens(title)
        for ex in existing_list:
            if ex["status"] == "archived":
                continue
            if ex["title"].strip().lower() == title.lower() or _jaccard(new_toks, _title_tokens(ex["title"])) >= 0.72:
                merged_ev = list(dict.fromkeys((ex.get("evidence") or []) + (clean.get("evidence") or [])))[:20]
                merged_tags = list(dict.fromkeys((ex.get("tags") or []) + (clean.get("tags") or [])))[:20]
                merged_refs = list(dict.fromkeys((ex.get("fileRefs") or []) + (clean.get("fileRefs") or [])))[:20]
                if ex["pinned"] and not is_operator:
                    store.log_event(proj, "propose_dedup_pinned", entry_id=ex["id"], actor=actor, harness=harness)
                    return {"ok": True, "action": "dedup_pinned", "item": ex}
                old_body = str(ex.get("body") or "").strip()
                new_body = str(clean.get("body") or "").strip()
                if new_body and old_body and new_body != old_body:
                    if new_body in old_body:
                        merged_body = old_body
                    elif old_body in new_body:
                        merged_body = new_body
                    else:
                        merged_body = (old_body + "\n\n---\n" + new_body)[:4000]
                else:
                    merged_body = new_body or old_body
                updated = store.upsert_entry(
                    {
                        **ex,
                        "summary": clean.get("summary") or ex["summary"],
                        "body": merged_body,
                        "tags": merged_tags,
                        "fileRefs": merged_refs,
                        "evidence": merged_ev,
                        "confidence": min(0.99, float(ex.get("confidence", 0.7)) + 0.05),
                    },
                    actor=actor,
                    harness=harness,
                    reason="propose_merge",
                    allow_pinned_override=is_operator,
                )
                return {"ok": True, "action": "merged", "item": updated}

        created = store.upsert_entry(
            {
                "scope": scope,
                "projectKey": proj,
                "category": cat,
                "title": title,
                "summary": clean.get("summary") or title,
                "body": clean.get("body") or clean.get("summary") or title,
                "tags": clean.get("tags") or [],
                "fileRefs": clean.get("fileRefs") or [],
                "evidence": clean.get("evidence") or [],
                "status": status,
                "pinned": pinned,
                "confidence": 0.85 if is_operator else 0.72,
                "sourceHarness": harness,
                "sourceActor": actor,
            },
            actor=actor,
            harness=harness,
            reason="propose",
            allow_pinned_override=is_operator,
        )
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
        store, _engine, _cfg = self._ensure_engine()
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
            elif entry["status"] == "stale" and patch["usefulCount"] > int(entry.get("staleCount", 0)):
                patch["status"] = "active"
        else:
            patch["staleCount"] = int(entry.get("staleCount", 0)) + 1
            patch["confidence"] = max(0.15, float(entry.get("confidence", 0.7)) - 0.18)
            if not entry["pinned"] and patch["staleCount"] >= 2:
                patch["status"] = "stale"

        updated = store.upsert_entry(
            patch,
            actor=actor,
            harness=harness,
            reason=f"feedback:{v}",
            allow_pinned_override=True,
        )
        return {"ok": True, "vote": v, "item": updated}

    def save_entry_admin(self, payload: dict[str, Any], *, actor: str = "operator", harness: str = "cockpit") -> dict[str, Any]:
        store, _engine, _cfg = self._ensure_engine()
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
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                )
                if proc.returncode == 0:
                    git_commits = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()][:20]
            except Exception:
                pass

        tasks_summary: list[dict[str, Any]] = []
        verifications: list[dict[str, Any]] = []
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
            except Exception:
                pass

        return {
            "projectKey": proj,
            "gitCommits": git_commits,
            "recentTasks": tasks_summary,
            "verifications": verifications,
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
        entries = store.list_entries(project_key=project_key, limit=400)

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

        # 3. Enforce maxActiveEntries budget (exempt pinned and wiki mirror entries)
        max_active = int(cfg.get("maxActiveEntries") or 120)
        actives = [
            e for e in store.list_entries(project_key=project_key, status="active", limit=500)
            if not e["pinned"]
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
    ) -> tuple[dict[str, int], str, dict[str, Any]]:
        entries = store.list_entries(project_key=project_key, limit=250)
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
        prompt_payload = {
            "projectKey": project_key,
            "existingEntries": compact_entries,
            "signals": signals,
        }
        raw_json = json.dumps(prompt_payload, ensure_ascii=False)
        budget = int(cfg.get("maxTokensPerRun") or 16000)
        if estimate_tokens(raw_json) > budget:
            raw_json = raw_json[: budget * 2]

        messages = [
            {
                "role": "system",
                "content": (
                    "You are the AllHarness Sleep-Time Knowledge Base Curator. "
                    "Given existing KB entries and recent dev/backtest signals, output STRICT JSON ONLY:\n"
                    '{"summary":"one sentence","actions":[{"op":"ADD|UPDATE|PROMOTE|INVALIDATE","id":"optional",'
                    '"category":"user_habit|hotspot|backtest_workflow|architecture_rule|pitfall_fix",'
                    '"title":"...","summary":"...","body":"concise <=400 chars","tags":["..."],"fileRefs":["..."]}]}\n'
                    "Rules: NEVER modify pinned=true entries. Never fabricate secrets. Max 6 actions."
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
            ex = store.get_entry(eid) if eid else None
            if ex and ex["pinned"]:
                continue
            if op == "PROMOTE" and ex:
                if not dry_run:
                    store.upsert_entry({**ex, "status": "active", "confidence": max(0.8, ex["confidence"])}, actor=actor, harness="llm-curator", reason="llm_promote")
                stats["promoted"] += 1
            elif op == "INVALIDATE" and ex:
                if not dry_run:
                    store.upsert_entry({**ex, "status": "stale"}, actor=actor, harness="llm-curator", reason="llm_invalidate")
                stats["invalidated"] += 1
            elif op in ("ADD", "UPDATE"):
                clean = sanitize_entry_payload(act)
                if not clean.get("title"):
                    continue
                if not dry_run:
                    store.upsert_entry(
                        {
                            **(ex or {}),
                            "id": ex["id"] if ex else "",
                            "scope": "project" if project_key != GLOBAL_PROJECT else "global",
                            "projectKey": project_key,
                            "category": clean.get("category") or (ex["category"] if ex else "architecture_rule"),
                            "title": clean["title"],
                            "summary": clean.get("summary") or clean["title"],
                            "body": clean.get("body") or clean.get("summary") or clean["title"],
                            "tags": clean.get("tags") or [],
                            "fileRefs": clean.get("fileRefs") or [],
                            "status": "active",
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
            try:
                stats, diff_summary, token_usage = self._llm_curate(
                    store, proj, signals, provider, cfg, dry_run=dry_run, actor=actor
                )
                mode = "llm"
                model_name = str(provider.get("model") or provider.get("name") or "")
            except Exception as exc:
                error_msg = f"LLM 降级为结构化治理: {str(exc)[:120]}"
                stats = self._structural_curate(store, proj, signals, cfg, dry_run=dry_run, actor=actor)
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
        return {"ok": True, "run": run_record}

    def curate_all(self, *, trigger: str = "manual", dry_run: bool = False, actor: str = "curator") -> dict[str, Any]:
        keys: list[str] = [GLOBAL_PROJECT]
        hub = getattr(self.board, "hub", None)
        if hub is not None:
            try:
                for p in hub.list_projects():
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
        store, _engine, _cfg = self._ensure_engine()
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
        hub = getattr(self.board, "hub", None)
        if hub is not None:
            try:
                for p in hub.list_projects():
                    k = norm_project_key(str(p.get("key") or ""))
                    if k:
                        projects.append({"key": k, "label": p.get("label") or k, "path": p.get("path") or ""})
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
        return WikiStore(store)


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
        room_name = str((run.get("room") or {}).get("name") or "").strip()
        title = f"协作结论: {objective[:72]}"
        summary = (decisions[0] if decisions else (facts[0] if facts else final.splitlines()[0]))[:220]
        body_parts = [f"来自多 Agent 协作任务 `{run.get('id')}`" + (f"（群聊：{room_name}）" if room_name else "") + "：", "", f"**目标**：{objective[:240]}"]
        if facts:
            body_parts.append("\n**核心事实**：\n" + "\n".join(f"- {f[:180]}" for f in facts[:5]))
        if decisions:
            body_parts.append("\n**核心决策**：\n" + "\n".join(f"- {d[:180]}" for d in decisions[:5]))
        if final:
            body_parts.append(f"\n**结论摘要**：\n{final[:700]}")
        if limits:
            body_parts.append("\n**局限与风险**：\n" + "\n".join(f"- {x[:160]}" for x in limits[:4]))
        category = "architecture_rule" if (decisions or len(final) >= 80) else "project_fact"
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
            is_operator=(proj == GLOBAL_PROJECT),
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
