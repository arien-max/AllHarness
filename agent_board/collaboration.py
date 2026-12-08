from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import hashlib
import json
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import compaction_core
from .collaboration_event_log import CollaborationEventLog
from .collaboration_live_state import CollaborationLiveState
from .collaboration_worktree import CollaborationWorktreeMixin
from .collaboration_task_summary import build_latest_task_summary, get_latest_task_summary, refresh_latest_task_summary
from .collaboration_memory import (
    MAX_PEER_EXCHANGES_DEFAULT,
    build_ledger_prompt_block,
    distill_memory,
    extract_peer_questions,
    extract_structured_highlights,
    normalize_room_memory,
    render_memory_for_prompt,
    resolve_compressor_info,
    save_compression_prefs,
)
from .collaboration_avatars import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_TOTAL_TOKENS,
    MAX_MAX_OUTPUT_TOKENS,
    MAX_MAX_TOTAL_TOKENS,
    MIN_MAX_OUTPUT_TOKENS,
    MIN_MAX_TOTAL_TOKENS,
    avatar_catalog_public,
    ensure_expert_defaults,
    match_best_avatar,
    normalize_avatar,
)
from .collaboration_context import (
    build_repair_context_block,
    build_run_context_snapshot,
    context_refs_signature,
    execute_write_back_review,
    get_run_context_for_room,
    normalize_context_refs,
    preview_room_context,
    save_run_context,
)
from .collaboration_docs import (  # noqa: F401
    CollaborationDocsMixin,
    MAX_DOC_EXTRACT_CHARS,
    MAX_FILE_ATTACHMENTS,
    MAX_TOTAL_DOC_CHARS,
    MAX_VISION_IMAGES,
    MAX_VISION_IMAGE_BYTES,
    _TEXT_FILE_EXTS,
    _extract_document_text,
    _extract_docx_text,
    _extract_pdf_text,
    _extract_pptx_text,
    _extract_xlsx_text,
)
from .collaboration_exec import CollaborationExecMixin, PauseRun  # noqa: F401
from .collaboration_parallel import (
    DEFAULT_MAX_GLOBAL_WORKERS,
    DEFAULT_MAX_ROOM_RUNS,
    resolve_concurrency_limit,
    submit_batch as parallel_submit_batch,
    wait_batch_status as parallel_wait_batch_status,
)
from .collaboration_store import (
    CollaborationStore,
    Conflict,
    DEFAULT_LANE,
    EXECUTING_RUN_STATUSES,
    LIVE_ROOM_RUN_STATUSES,
    normalize_lane,
)
from . import collaboration_mcp
from . import collaboration_supernova
from . import collaboration_tools
from .collaboration_lease import DEFAULT_TIMEOUT_SEC, LeaseTracker, apply_manual_extension, finalize_pause_run, handle_control_lease, heal_orphan_run, parse_lease_config, sync_lease_fields
from .collaboration_horizon import parse_thought_config
from .collaboration_recovery import evict_failed_step_checkpoints, is_safe_auto_resume, scrub_abandoned_inflight
from .collaboration_compaction import build_worker_memory_blocks, cached_call_output, emit_compact_progress, handle_control_compaction, manual_compact_session, parse_compaction_config, prepare_call_budget_or_compact, sync_compaction_fields
from .git_evidence import collect_git_evidence
from .openai_api import stream_chat_completion
from .session_discovery import _redact_secrets

MAX_CONCURRENT_RUNS_PER_ROOM = DEFAULT_MAX_ROOM_RUNS
MAX_GLOBAL_WORKERS = DEFAULT_MAX_GLOBAL_WORKERS


def text(value, limit, required=False):
    value = str(value or "").strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"文本不能为空且长度不能超过 {limit}" if required else f"文本长度不能超过 {limit}")
    return _redact_secrets(value)


def integer(value, low, high):
    if isinstance(value, bool):
        raise ValueError("数值无效")
    value = int(value)
    if not low <= value <= high:
        raise ValueError(f"数值必须在 {low}–{high} 之间")
    return value


def json_object(value):
    raw = str(value or "").strip()
    raw = re.sub(r"<(?:think|thinking|reasoning)>[\s\S]*?</(?:think|thinking|reasoning)>", "", raw, flags=re.IGNORECASE).strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    else:
        fenced = re.search(r"```(?:json)?\s*\n([\s\S]*?)```", raw, flags=re.IGNORECASE)
        if fenced:
            raw = fenced.group(1).strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        parsed = None
        for idx, ch in enumerate(raw):
            if ch != "{":
                continue
            try:
                candidate, _ = decoder.raw_decode(raw[idx:])
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict):
                parsed = candidate
                break
        if parsed is None:
            raise
    if not isinstance(parsed, dict):
        raise ValueError("模型必须返回 JSON 对象")
    return parsed


CANONICAL_PERMISSIONS = ("default", "read-only", "read-write", "bypass")
MAX_CLARIFICATION_ROUNDS = 4
MAX_REPAIR_ROUNDS = 1
# 咨询输出与任务结果进下游提示词前的预算：完整内容留在群聊与 calls 里，提示词只带摘要。
# 不设上限时，多轮咨询/多专家长输出会撞上 _call 的 60KB 单次上下文闸门，整轮直接失败。
CONSULT_BRIEF_ITEM = 1200
CONSULT_BRIEF_TOTAL = 6000
RESULT_BRIEF_ITEM = 2600
RESULT_BRIEF_TOTAL = 12000


def _brief(value, limit):
    """按字符预算截断，并在正文里显式标注；截断内容不得被下游当成完整证据。"""
    body = str(value or "")
    if limit <= 0:
        return ""
    if len(body) <= limit:
        return body
    marker = "\n…（按上下文预算截断，完整输出见群聊与调用证据；截断不等于已验证）\n"
    if limit <= len(marker):
        return "[已截断]"[:limit]
    head = (limit - len(marker)) // 2
    tail = limit - len(marker) - head
    return body[:head] + marker + body[-tail:]


def _budgeted_briefs(values, item_limit, total_limit):
    """预留每份输出的份额，避免先到的长输出挤掉后续专家的事实。"""
    bodies = [str(value or "") for value in values]
    if not bodies:
        return []
    floor = min(item_limit, total_limit // len(bodies))
    reserved_after = [0] * len(bodies)
    reserved = 0
    for index in range(len(bodies) - 1, -1, -1):
        reserved_after[index] = reserved
        reserved += min(len(bodies[index]), floor)
    remaining = total_limit
    result = []
    for index, body in enumerate(bodies):
        quota = min(len(body), item_limit, max(0, remaining - reserved_after[index]))
        brief = _brief(body, quota)
        result.append(brief)
        remaining -= len(brief)
    return result


def brief_rounds(rounds):
    """压缩历史澄清轮次：保留核心问答与预算内咨询摘要，剔除冗长选项说明与内部元数据防止上下文雪崩。"""
    values = [output for item in rounds for output in (item.get("consultations") or {}).values()]
    briefs = iter(_budgeted_briefs(values, CONSULT_BRIEF_ITEM, CONSULT_BRIEF_TOTAL))
    out = []
    for item in rounds:
        clone = {}
        if item.get("question"):
            clone["question"] = _brief(item.get("question"), 300)
        if item.get("options"):
            compact_opts = []
            for opt in item.get("options") or []:
                if isinstance(opt, dict):
                    compact_opts.append({"id": opt.get("id") or "", "label": _brief(opt.get("label") or "", 60)})
                elif isinstance(opt, str):
                    compact_opts.append(_brief(opt, 60))
            if compact_opts:
                clone["options"] = compact_opts
        if item.get("answer"):
            clone["answer"] = _brief(item.get("answer"), 800)
        if item.get("mentionIds"):
            clone["mentionIds"] = item.get("mentionIds")
        briefed = {}
        for expert_id in (item.get("consultations") or {}):
            briefed[expert_id] = next(briefs)
        if briefed:
            clone["consultations"] = briefed
        out.append(clone)
    return out


def brief_results(results):
    """把各专家任务产出压到下游提示词可承受的预算内，防止多专家输出触发 60KB 上下文上限。"""
    outputs = results or {}
    briefs = _budgeted_briefs(outputs.values(), RESULT_BRIEF_ITEM, RESULT_BRIEF_TOTAL)
    return dict(zip(outputs, briefs))


def _git_context_snippet(bound_project):
    """绑定项目时采集只读 git 状态摘要（严格限长），供执行与审计核对真实仓库状态。"""
    if not bound_project or not bound_project.get("rootPath"):
        return ""
    try:
        ev = collect_git_evidence(repo_root=bound_project["rootPath"], max_commits=5)
        if not ev or not ev.get("available"):
            return ""
        parts = [f"branch={ev.get('branch') or '?'} head={str(ev.get('head') or '')[:12]}"]
        dirty = ev.get("dirtyFiles") or ev.get("changedFiles") or []
        if dirty:
            parts.append("dirty=" + ", ".join(str(x) for x in dirty[:15]))
        commits = ev.get("recentCommits") or []
        if commits:
            parts.append("recent=" + "; ".join(f"{str(c.get('sha') or '')[:7]} {str(c.get('subject') or '')[:40]}" for c in commits[:3]))
        return _brief(" | ".join(parts), 1200)
    except Exception:
        return ""


def _permission_rows(item):
    capabilities = item.get("capabilities") if isinstance(item, dict) else {}
    rows = capabilities.get("permissions") if isinstance(capabilities, dict) else []
    return [x for x in rows if isinstance(x, dict) and x.get("id")] if isinstance(rows, list) else []


def resolve_permission(item, canonical):
    """Map the product-level permission choice to the current harness's real flag."""
    canonical = str(canonical or "read-only").strip() or "read-only"
    if canonical not in CANONICAL_PERMISSIONS:
        raise ValueError("权限模式必须为 default / read-only / read-write / bypass")
    rows = _permission_rows(item)
    if not rows:
        # 测试替身或极老网关注册表没有 capabilities 时，不臆造厂商参数；
        # canonical 只映射到 handoff 约定里的通用档位。
        return {"default": "default", "read-only": "read-only", "read-write": "workspace-write", "bypass": "full-auto"}[canonical]
    by_lower = {str(x["id"]).lower(): str(x["id"]) for x in rows}
    if canonical.lower() in by_lower:
        return by_lower[canonical.lower()]
    if canonical == "default":
        return "default"

    def first(predicate):
        return next((str(x["id"]) for x in rows if predicate(x)), "")

    if canonical == "read-only":
        for pid in ("read-only", "plan", "dry-run"):
            if pid in by_lower:
                return by_lower[pid]
        return first(lambda x: str(x.get("risk") or "") == "safe" and str(x["id"]).lower() not in ("default", "manual")) or "default"
    if canonical == "read-write":
        value = first(lambda x: str(x.get("risk") or "") == "normal")
        if not value:
            raise ValueError("该 CLI/harness 没有可映射的读写权限")
        return value
    value = first(lambda x: str(x.get("risk") or "") == "danger" or "bypass" in str(x["id"]).lower() or "danger" in str(x["id"]).lower() or str(x["id"]).lower() == "yolo")
    if not value:
        value = first(lambda x: str(x.get("risk") or "") == "elevated")
    if not value:
        raise ValueError("该 CLI/harness 没有可映射的 bypass 最高权限")
    return value


def chat_capable(item):
    if not item or item.get("available") is not True:
        return False
    if item.get("supportsChat") is False or item.get("chatEngine") == "none":
        return False
    return True


def harness_public(item):
    return {
        "id": item.get("id"), "label": item.get("label"), "kind": item.get("kind"),
        "available": item.get("available"), "capabilities": item.get("capabilities") or {},
        "supportsChat": item.get("supportsChat"), "chatEngine": item.get("chatEngine"),
        "effectiveModel": item.get("effectiveModel") or "",
        "configuredModel": item.get("configuredModel") or "",
        "detectedModel": item.get("detectedModel") or "",
        "modelSource": item.get("modelSource") or "",
    }


MAX_RESTART_AUTO_RECOVER = 3
MAX_FILE_ATTACHMENTS = 8
MAX_DOC_EXTRACT_CHARS = 12000
MAX_TOTAL_DOC_CHARS = 28000
MAX_VISION_IMAGES = 4
MAX_VISION_IMAGE_BYTES = 4 * 1024 * 1024

class Collaboration(CollaborationWorktreeMixin, CollaborationDocsMixin, CollaborationExecMixin):
    def __init__(self, board):
        self.board = board
        self.store = CollaborationStore(board.storage)
        self.event_log = CollaborationEventLog(self.store)
        self.live_state = CollaborationLiveState(self.store, event_log=self.event_log)
        self.lock = threading.RLock()
        self.workers = {}
        self._worker_rooms = {}
        self.stops = {}
        self.trackers = {}
        self._memory_jobs = {}
        self._run_images = {}
        self._cap_meta_cache = (0.0, None)
        self._proj_info_cache = {}
        self._comp_info_cache = (0.0, 0, None)
        self._shutting_down = False
        self._resume_timers = []
        auto_resume_ids = []
        scan_runs = (
            self.store.runs_by_statuses(("running", "queued", "awaiting_approval", "interrupted"), limit=1000)
            if hasattr(self.store, "runs_by_statuses")
            else self.store.runs(active=True, limit=1000)
        )
        for run in scan_runs:
            status_now = run.get("status")
            if status_now == "interrupted":
                if not (run.get("interruptedByRestart") is True and run.get("errorKind") == "gateway_restart"):
                    continue
            elif status_now not in ("running", "queued", "awaiting_approval"):
                continue
            recover_cnt = int(run.get("restartRecoverCount") or 0)
            can_auto_resume = (
                status_now in ("running", "queued") or run.get("interruptedByRestart") is True
            ) and status_now != "awaiting_approval" and is_safe_auto_resume(run, max_recover=MAX_RESTART_AUTO_RECOVER)
            if can_auto_resume:
                scrub_abandoned_inflight(run, preserve_unknown_inflight=False, clear_warm_chats=True)
                done_cnt = len(run.get("calls") or {})
                run.update(
                    status="queued",
                    pendingApproval=None,
                    error="",
                    errorKind="",
                    interruptedByRestart=False,
                    resumedAfterRestart=True,
                    restartRecoverCount=recover_cnt + 1,
                    turnStartedAt=time.time(),
                )
                self.store.save("run", run)
                self.store.message(
                    run["roomId"],
                    "system",
                    f"网关已重启恢复：已保留 {done_cnt} 步已完成产出，正在从断点自动衔接继续执行。",
                    runId=run["id"],
                    step="resume",
                )
                auto_resume_ids.append(run["id"])
            else:
                cur_infl = run.get("inFlight")
                unknown_infl = (
                    not (isinstance(run.get("room"), dict) and isinstance(run.get("team"), dict))
                    or (isinstance(cur_infl, dict) and not cur_infl.get("backend"))
                )
                scrub_abandoned_inflight(run, preserve_unknown_inflight=unknown_infl, clear_warm_chats=True)
                done_cnt = len(run.get("calls") or {})
                note = (
                    f"网关已重启（已保留 {done_cnt} 步已完成产出）；请检查调用记录后显式继续，未确认调用不会自动重放"
                    if done_cnt > 0
                    else "网关已重启；请检查调用记录后显式继续，未确认调用不会自动重放"
                )
                run.update(status="interrupted", pendingApproval=None, error=note, errorKind="gateway_restart", interruptedByRestart=False)
                self.store.save("run", run)
        for rid in auto_resume_ids:
            self._schedule_restart_resume(rid)
        collaboration_supernova.init_supernova(self)

    def _schedule_restart_resume(self, run_id: str, delay_sec: float = 0.6) -> None:
        if getattr(self, "_shutting_down", False):
            return
        def _kick():
            with self.lock:
                if getattr(self, "_shutting_down", False):
                    return
                cur = self.store.get("run", run_id)
                if not cur or cur.get("status") != "queued" or run_id in self.workers:
                    return
                self._start(cur)
        timer = threading.Timer(delay_sec, _kick)
        timer.daemon = True
        timer.name = "collab-resume-" + str(run_id)[:8]
        self._resume_timers.append(timer)
        timer.start()

    def _harness_items(self):
        return self.board.list_harnesses().get("items", [])

    def _harness_item(self, harness):
        return next((x for x in self._harness_items() if x.get("id") == harness), None)

    def _invalidate_meta_caches(self, cap=False, proj=False):
        if cap:
            self._cap_meta_cache = (0.0, None)
        if proj:
            self._proj_info_cache.clear()

    def _capabilities_meta(self, force=False):
        now_m = time.monotonic()
        cached_at, cached_val = self._cap_meta_cache
        if not force and cached_val is not None and (now_m - cached_at) < 8.0:
            return dict(cached_val)
        try:
            mcp_servers = collaboration_mcp.get_mcp_registry(self.board).list_servers(include_builtin=True, include_secrets=False)
        except Exception:
            mcp_servers = []
        skills_summary = None
        storage = getattr(self.board, "storage", None)
        if storage is not None and hasattr(storage, "conn"):
            try:
                conn, lock = storage._ro_conn() if hasattr(storage, "_ro_conn") else (storage.conn, storage._db_lock)
                with lock:
                    rows = conn.execute(
                        "SELECT COALESCE(NULLIF(client_label,''), NULLIF(harness,''), 'other'), COUNT(*) "
                        "FROM skill_catalog WHERE COALESCE(available, 1) != 0 GROUP BY 1"
                    ).fetchall()
                if rows:
                    by_client = {str(r[0]): int(r[1]) for r in rows}
                    skills_summary = {"totalRegistered": sum(by_client.values()), "byClient": by_client}
            except Exception:
                skills_summary = None
        if skills_summary is None:
            try:
                sk_info = collaboration_tools.list_all_gateway_skills(self.board, limit=1)
                skills_summary = {
                    "totalRegistered": int(sk_info.get("totalRegistered") or 0),
                    "byClient": sk_info.get("byClient") or {},
                }
            except Exception:
                skills_summary = {"totalRegistered": 0, "byClient": {}}
        res = {
            "mcpServers": mcp_servers,
            "gatewaySkillsSummary": skills_summary,
            "toolsetProfiles": list(collaboration_tools.TOOLSET_PROFILES.keys()) + ["custom"],
        }
        self._cap_meta_cache = (now_m, res)
        return dict(res)

    def options(self):
        return {
            "projects": ((self.board.list_projects(page_size=500) or {}).get("items", [])
                         if hasattr(self.board, "list_projects") else []),
            "providers": self.board.runner.openai_store.list_providers(),
            "harnesses": [harness_public(x) for x in self._harness_items() if chat_capable(x)],
            "permissionModes": list(CANONICAL_PERMISSIONS),
            "avatars": avatar_catalog_public(),
            **self._capabilities_meta(),
        }

    @staticmethod
    def _enrich_room_times(room: dict, summary: dict | None) -> dict:
        out = dict(room)
        s = summary or {}
        candidates = [
            float(out.get("createdAt") or 0.0),
            float(s.get("firstAt") or 0.0),
            float(out.get("updatedAt") or 0.0),
        ]
        positive = [t for t in candidates if t > 0.0]
        created_at = float(out.get("createdAt") or 0.0) or (min(positive) if positive else 0.0)
        last_msg_at = float(s.get("lastAt") or s.get("lastAnyAt") or 0.0)
        last_active_at = max(
            last_msg_at,
            float(s.get("runUpdatedAt") or 0.0),
            created_at,
            float(out.get("updatedAt") or 0.0),
        )
        out["createdAt"] = created_at
        out["lastMessageAt"] = last_msg_at
        out["lastActiveAt"] = last_active_at
        from .collaboration_horizon import normalize_legacy_thought_chars
        norm_th = normalize_legacy_thought_chars(out.get("maxThoughtChars"))
        if norm_th is not None:
            out["maxThoughtChars"] = norm_th
        return out

    def catalog(self, lite=False, room_id="", include_archived=False, limit=100, since_rev=0):
        cur_global_rev = self.store.global_rev()
        if lite and since_rev > 0 and int(since_rev) == cur_global_rev:
            return {"unchanged": True, "catalogRev": cur_global_rev, "lite": True}
        experts = [ensure_expert_defaults(x) for x in self.store.list("expert", include_archived=include_archived)]
        # 按创建时间倒序，保证最新创建的专家稳定排在最前面，编辑旧专家不会顶掉新专家
        experts.sort(
            key=lambda x: (
                1 if collaboration_supernova.is_supernova_expert(x) else 0,
                float(x.get("createdAt") or x.get("updatedAt") or 0),
                float(x.get("updatedAt") or 0),
                str(x.get("id") or ""),
            ),
            reverse=True,
        )
        raw_rooms = self.store.list("room", include_archived=include_archived)
        room_summaries = self.store.room_summaries([r.get("id") for r in raw_rooms if r.get("id")])
        rooms = [self._enrich_room_times(r, room_summaries.get(r.get("id") or "")) for r in raw_rooms]
        rooms.sort(
            key=lambda r: (
                float(r.get("lastActiveAt") or 0),
                float(r.get("createdAt") or 0),
                str(r.get("id") or ""),
            ),
            reverse=True,
        )
        if not lite:
            return {
                "experts": experts,
                "rooms": rooms,
                "roomSummaries": room_summaries,
                "activeCompactions": compaction_core.list_active_compaction_progress(),
                "activeLiveRooms": self.live_state.active_rooms_summary(),
                "catalogRev": cur_global_rev,
                **self.options(),
            }
        target_id = str(room_id or "").strip()
        target_room = next((r for r in rooms if r.get("id") == target_id), None) if target_id else None
        if target_room is None and rooms:
            target_room = rooms[0]
            target_id = target_room.get("id") or ""
        projects = []
        pid = (target_room or {}).get("projectId") or ""
        if pid and hasattr(self.board, "storage") and hasattr(self.board.storage, "get_project"):
            proj = self.board.storage.get_project(pid)
            if proj:
                projects = [proj]
        active_room = self.detail(target_id, 0, tail=True, limit=limit) if target_id else None
        return {
            "experts": experts,
            "rooms": rooms,
            "roomSummaries": room_summaries,
            "activeCompactions": compaction_core.list_active_compaction_progress(),
            "activeLiveRooms": self.live_state.active_rooms_summary(),
            "catalogRev": cur_global_rev,
            "projects": projects,
            "providers": [],
            "harnesses": [],
            "permissionModes": list(CANONICAL_PERMISSIONS),
            "activeRoom": active_room,
            "lite": True,
            **self._capabilities_meta(),
        }

    def summaries(self, include_archived=False, since_rev=0):
        cur_global_rev = self.store.global_rev()
        if since_rev > 0 and int(since_rev) == cur_global_rev:
            return {"unchanged": True, "catalogRev": cur_global_rev}
        rooms = self.store.list("room", include_archived=include_archived)
        return {
            "catalogRev": cur_global_rev,
            "roomSummaries": self.store.room_summaries([r.get("id") for r in rooms if r.get("id")]),
        }

    def _bound_project(self, project_id):
        if not project_id:
            return None
        project = self.board.storage.get_project(project_id)
        if not project or project.get("status") == "archived":
            raise ValueError("绑定项目不存在或已归档")
        root = Path(str(project.get("rootPath") or ""))
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("绑定项目文件夹不可用，请重新选择")
        return dict(key=project["key"], label=project.get("label") or project["key"],
                    rootPath=str(root.resolve()))

    def _bound_project_info(self, project_id):
        if not project_id or not hasattr(self.board, "storage") or not hasattr(self.board.storage, "get_project"):
            return None
        now_m = time.monotonic()
        hit = self._proj_info_cache.get(project_id)
        if hit is not None and (now_m - hit[0]) < 5.0:
            return dict(hit[1]) if hit[1] is not None else None
        project = self.board.storage.get_project(project_id)
        if not project:
            self._proj_info_cache[project_id] = (now_m, None)
            return None
        root = Path(str(project.get("rootPath") or ""))
        available = project.get("status") != "archived" and root.is_absolute() and root.is_dir()
        info = dict(
            key=project["key"],
            label=project.get("label") or project["key"],
            rootPath=str(root.resolve()) if available else str(project.get("rootPath") or ""),
            available=available,
        )
        self._proj_info_cache[project_id] = (now_m, info)
        return dict(info)

    def save_expert(self, payload):
        with self.lock:
            ident = str(payload.get("id") or "")
            old = self.store.get("expert", ident) if ident else None
            if collaboration_supernova.is_supernova_expert(ident):
                payload = collaboration_supernova.guard_supernova_save(payload, old)
            if ident and not old:
                raise ValueError("专家不存在")
            if not old and len(self.store.list("expert")) >= 200:
                raise ValueError("专家数量上限 200")
            backend = payload.get("backend", "api")
            if backend not in ("api", "cli", "harness"):
                raise ValueError("未知执行后端")
            role = payload.get("role", "worker")
            if role not in ("lead", "worker", "reviewer"):
                raise ValueError("未知专家角色")
            provider_id = text(payload.get("providerId"), 120)
            harness = text(payload.get("harness"), 80)
            model = text(payload.get("model"), 200)
            requested_permission = payload.get("permissionMode")
            if requested_permission is not None and str(requested_permission or "").strip():
                permission_mode = text(requested_permission, 40)
            elif old and old.get("permissionMode"):
                permission_mode = str(old["permissionMode"])
            else:
                permission_mode = "read-only"
            if permission_mode not in CANONICAL_PERMISSIONS:
                raise ValueError("权限模式必须为 default / read-only / read-write / bypass")
            resolved_permission = ""
            if backend == "api":
                provider = self.board.runner.openai_store.get_provider(provider_id, purpose="chat")
                if not provider and not collaboration_supernova.is_supernova_expert(ident):
                    raise ValueError("请选择已启用聊天用途的 API 模型配置")
            else:
                item = self._harness_item(harness)
                if not item:
                    raise ValueError("请选择已注册的 CLI/harness")
                if not chat_capable(item):
                    raise ValueError("该 CLI/harness 未安装或没有受控对话适配器，不能加入协作团队")
                resolved_permission = resolve_permission(item, permission_mode)
            skills = payload.get("capabilities", [])
            if not isinstance(skills, list) or not 1 <= len(skills) <= 20:
                raise ValueError("能力标签需为 1–20 项")
            attributes = payload.get("attributes", {})
            if not isinstance(attributes, dict) or len(json.dumps(attributes)) > 4000:
                raise ValueError("自定义属性必须为不超过 4000 字符的 JSON 对象")
            if _redact_secrets(json.dumps(attributes)) != json.dumps(attributes):
                raise ValueError("属性不得包含密钥，请在模型设置中配置凭据")
            raw_max_out = payload.get("maxOutputTokens")
            if raw_max_out is None or raw_max_out == "":
                raw_max_out = DEFAULT_MAX_OUTPUT_TOKENS
            max_output_tokens = integer(raw_max_out, MIN_MAX_OUTPUT_TOKENS, MAX_MAX_OUTPUT_TOKENS)
            raw_max_total = payload.get("maxTotalTokens")
            if raw_max_total is None or raw_max_total == "":
                raw_max_total = (old.get("maxTotalTokens") if old else None) or DEFAULT_MAX_TOTAL_TOKENS
            max_total_tokens = integer(raw_max_total, MIN_MAX_TOTAL_TOKENS, MAX_MAX_TOTAL_TOKENS)
            if max_total_tokens < max_output_tokens:
                raise ValueError("专家总 token 限制不能小于单次最大输出 token")
            clean_name = text(payload.get("name"), 60, True)
            clean_caps = [text(s, 80, True) for s in skills]
            clean_prompt = text(payload.get("prompt"), 8000, True)
            raw_avatar = payload.get("avatar")
            if raw_avatar is None and old and isinstance(old.get("avatar"), dict) and old["avatar"].get("mode") == "manual":
                raw_avatar = old["avatar"]
            avatar = normalize_avatar(raw_avatar, {
                "name": clean_name, "role": role, "backend": backend, "harness": harness,
                "capabilities": clean_caps, "prompt": clean_prompt, "attributes": attributes,
            })
            old_mcp = old.get("mcpConfig") if isinstance(old, dict) and isinstance(old.get("mcpConfig"), dict) else None
            old_skills = old.get("skillsConfig") if isinstance(old, dict) and isinstance(old.get("skillsConfig"), dict) else None
            old_tp = old.get("toolPolicy") if isinstance(old, dict) and isinstance(old.get("toolPolicy"), dict) else None
            mcp_cfg = collaboration_tools.normalize_mcp_config(payload.get("mcpConfig"), fallback=old_mcp) if "mcpConfig" in payload else (old_mcp or collaboration_tools.default_mcp_config())
            skills_cfg = collaboration_tools.normalize_skills_config(payload.get("skillsConfig"), fallback=old_skills) if "skillsConfig" in payload else (old_skills or collaboration_tools.default_skills_config())
            # 保留未显式传入 toolPolicy 的历史兼容语义（避免覆盖旧 CLI read-only 审批单测）
            if "toolPolicy" in payload:
                tool_policy = collaboration_tools.normalize_tool_policy(payload.get("toolPolicy"), fallback=old_tp)
            elif old_tp is not None:
                tool_policy = old_tp
            else:
                tool_policy = None
            now = time.time()
            if old:
                created_at = float(old.get("createdAt") or old.get("updatedAt") or now)
            else:
                # 严格递增时间戳，避免 Windows 时钟粒度或批量导入时新建专家次序倒挂
                existing_all = self.store.list("expert", include_archived=True)
                existing_max = max(
                    (float(x.get("createdAt") or x.get("updatedAt") or 0) for x in existing_all),
                    default=0.0,
                )
                created_at = max(now, existing_max + 0.001)
            data = dict(id=ident or uuid.uuid4().hex, name=clean_name,
                        role=role, backend=backend, providerId=provider_id, harness=harness, model=model,
                        permissionMode=permission_mode, resolvedPermission=resolved_permission,
                        capabilities=clean_caps, prompt=clean_prompt, attributes=attributes,
                        avatar=avatar, maxOutputTokens=max_output_tokens, maxTotalTokens=max_total_tokens,
                        mcpConfig=mcp_cfg, skillsConfig=skills_cfg, createdAt=created_at,
                        **({"toolPolicy": tool_policy} if tool_policy is not None else {}),
                        **({"systemDefault": True, "immutable": True, "supernova": True} if collaboration_supernova.is_supernova_expert(ident) else {}),
                        enabled=payload.get("enabled", True) is True)
            if any(x["name"] == data["name"] and x["id"] != data["id"] for x in self.store.list("expert")):
                raise ValueError("专家名称不能重复")
            return self.store.save("expert", data, payload.get("version", 0))

    def sync_local_harnesses(self, payload=None):
        """一键扫描本机已安装且支持受控对话的 CLI/Harness，补齐为可执行专家。"""
        payload = payload if isinstance(payload, dict) else {}
        req_perm = str(payload.get("permissionMode") or "bypass").strip() or "bypass"
        if req_perm not in CANONICAL_PERMISSIONS:
            req_perm = "bypass"
        with self.lock:
            existing = self.store.list("expert")
            active_harnesses = {
                str(x.get("harness") or "")
                for x in existing
                if x.get("backend") in ("cli", "harness") and x.get("enabled", True) is not False
            }
            used_names = {str(x.get("name") or "") for x in existing}
            capable = [item for item in self._harness_items() if chat_capable(item)]
            created, skipped = [], []
            for item in capable:
                hid = str(item.get("id") or "")
                if not hid or hid in active_harnesses:
                    skipped.append(hid)
                    continue
                label = str(item.get("label") or hid).strip()
                base_name = (label[:52] if len(label) <= 52 else label[:50])
                candidate = base_name
                if candidate in used_names:
                    candidate = f"{base_name[:46]} ({hid[:8]})"
                suffix = 2
                while candidate in used_names:
                    candidate = f"{base_name[:46]}-{suffix}"
                    suffix += 1
                used_names.add(candidate)
                try:
                    resolve_permission(item, req_perm)
                    chosen_perm = req_perm
                except ValueError:
                    chosen_perm = "read-only"
                expert = self.save_expert({
                    "name": candidate,
                    "role": "worker",
                    "backend": "harness",
                    "harness": hid,
                    "model": str(item.get("effectiveModel") or ""),
                    "permissionMode": chosen_perm,
                    "mcpConfig": collaboration_tools.default_mcp_config(),
                    "skillsConfig": collaboration_tools.default_skills_config(),
                    "toolPolicy": collaboration_tools.default_tool_policy(auto_approve=(chosen_perm == "bypass")),
                    "capabilities": [hid, "代码与架构分析", "多模型并行比对", "MCP与全量Skills"],
                    "prompt": (
                        f"你是基于本机 {label}（{hid}）的高权限执行专家。可直接调用已挂载 MCP 工具与网关注册的全部 Skills，在绑定工作区深度取证、读写代码、执行测试与多视角比对；"
                        "所有结论必须区分「实测 / 日志 / 代码推断 / 猜测」，附带精确文件路径与行号或命令输出，禁止编造证据。"
                    ),
                    "enabled": True,
                })
                active_harnesses.add(hid)
                created.append(expert)
            return {"created": created, "skipped": skipped, "totalAvailable": len(capable)}

    def save_room(self, payload):
        with self.lock:
            members = payload.get("members")
            if not isinstance(members, list) or not 3 <= len(set(members)) <= 20:
                raise ValueError("群聊需包含 3–20 位不同专家（主理人、执行者、审计者）")
            experts = {x["id"]: x for x in self.store.list("expert") if x["enabled"]}
            if any(x not in experts for x in members):
                raise ValueError("成员不存在或已停用")
            lead = payload.get("leadId")
            reviewer = payload.get("reviewerId")
            if lead not in members or reviewer not in members or lead == reviewer:
                raise ValueError("主理人和审计者必须为不同群成员")
            if experts[lead]["role"] != "lead" or experts[reviewer]["role"] != "reviewer":
                raise ValueError("主理人/审计者角色配置不匹配")
            if not any(experts[m]["role"] == "worker" for m in members):
                raise ValueError("群聊至少需要一位执行专家")
            ident = str(payload.get("id") or "")
            old_room = self.store.get("room", ident) if ident else None
            if ident and not old_room:
                raise ValueError("群聊不存在")
            if not ident and len(self.store.list("room")) >= 200:
                raise ValueError("群聊数量上限 200")
            project_id = text(payload.get("projectId"), 48)
            self._bound_project(project_id)
            old_mcp = old_room.get("mcpConfig") if isinstance(old_room, dict) and isinstance(old_room.get("mcpConfig"), dict) else None
            old_skills = old_room.get("skillsConfig") if isinstance(old_room, dict) and isinstance(old_room.get("skillsConfig"), dict) else None
            old_tp = old_room.get("toolPolicy") if isinstance(old_room, dict) and isinstance(old_room.get("toolPolicy"), dict) else None
            room_mcp = collaboration_tools.normalize_mcp_config(payload.get("mcpConfig"), fallback=old_mcp) if "mcpConfig" in payload else (old_mcp or collaboration_tools.default_mcp_config())
            room_skills = collaboration_tools.normalize_skills_config(payload.get("skillsConfig"), fallback=old_skills) if "skillsConfig" in payload else (old_skills or collaboration_tools.default_skills_config())
            room_tp = collaboration_tools.normalize_tool_policy(payload.get("toolPolicy"), fallback=old_tp) if "toolPolicy" in payload else old_tp
            created_at = float(old_room.get("createdAt") or old_room.get("updatedAt") or time.time()) if isinstance(old_room, dict) else time.time()
            if "maxThoughtChars" in payload or not isinstance(old_room, dict) or "maxThoughtChars" not in old_room:
                thought_cfg = parse_thought_config(payload)
            else:
                thought_cfg = parse_thought_config({"maxThoughtChars": old_room.get("maxThoughtChars")})
            return self.store.save("room", dict(id=ident or uuid.uuid4().hex,
                name=text(payload.get("name"), 80, True), members=list(dict.fromkeys(members)),
                leadId=lead, reviewerId=reviewer, projectId=project_id,
                createdAt=created_at,
                instructions=text(payload.get("instructions"), 4000),
                tokenBudget=integer(payload.get("tokenBudget", 524288), 10000, 2097152),
                timeoutSec=integer(payload.get("timeoutSec", DEFAULT_TIMEOUT_SEC), 60, 3600),
                maxTasks=integer(payload.get("maxTasks", 6), 1, 16),
                maxPeerExchanges=integer(payload.get("maxPeerExchanges", MAX_PEER_EXCHANGES_DEFAULT), 0, 12),
                maxRepairRounds=integer(payload.get("maxRepairRounds", MAX_REPAIR_ROUNDS), 1, 5),
                mcpConfig=room_mcp, skillsConfig=room_skills,
                **({"toolPolicy": room_tp} if room_tp is not None else {}),
                **parse_lease_config(payload), **parse_compaction_config(payload), **thought_cfg,
                enforceQuantGate=bool(payload.get("enforceQuantGate", False)),
                isolateWorktrees=bool(payload.get("isolateWorktrees", (old_room or {}).get("isolateWorktrees", False))),
                longHorizon=bool(payload.get("longHorizon", False)),
                continuousMode=payload.get("continuousMode", True) is not False), payload.get("version", 0))

    def bind_room_project(self, payload):
        with self.lock:
            ident = text(payload.get("roomId") or payload.get("id"), 80, True)
            room = self.store.get("room", ident)
            if not room:
                raise ValueError("群聊不存在")
            project_id = text(payload.get("projectId"), 48)
            self._bound_project(project_id)
            expected_version = payload.get("version")
            if expected_version is None:
                expected_version = room.get("version", 0)
            updated = dict(room, projectId=project_id)
            self._invalidate_meta_caches(proj=True)
            return self.store.save("room", updated, expected_version)

    def duplicate_room(self, payload):
        with self.lock:
            source_id = text(
                payload.get("roomId") or payload.get("id") or payload.get("sourceRoomId"),
                80,
                True,
            )
            source = self.store.get("room", source_id)
            if not source:
                raise ValueError("源群聊不存在")
            if len(self.store.list("room")) >= 200:
                raise ValueError("群聊数量上限 200")
            raw_name = str(payload.get("name") or "").strip()
            if not raw_name:
                base_name = str(source.get("name") or "群聊").strip() or "群聊"
                raw_name = f"{base_name[:72]} (副本)"
            new_name = text(raw_name, 80, True)

            experts = {x["id"]: x for x in self.store.list("expert") if x.get("enabled", True)}
            members = [m for m in dict.fromkeys(source.get("members") or []) if m in experts]
            lead = source.get("leadId")
            reviewer = source.get("reviewerId")
            if lead not in members:
                raise ValueError("原群主理人不存在或已停用，无法直接复制")
            if reviewer not in members or lead == reviewer:
                raise ValueError("原群独立审计者不存在或已停用，无法直接复制")
            if experts[lead]["role"] != "lead" or experts[reviewer]["role"] != "reviewer":
                raise ValueError("原群主理人/审计者角色配置不匹配，无法直接复制")
            if not any(experts[m]["role"] == "worker" for m in members):
                raise ValueError("原群至少需要一位启用中的执行专家，无法直接复制")
            if not 3 <= len(members) <= 20:
                raise ValueError("复制后群成员数量需在 3–20 位之间")

            if "projectId" in payload:
                project_id = text(payload.get("projectId"), 48)
                self._bound_project(project_id)
            else:
                project_id = text(source.get("projectId"), 48)
                if project_id:
                    try:
                        self._bound_project(project_id)
                    except ValueError:
                        project_id = ""

            room_mcp = collaboration_tools.normalize_mcp_config(source.get("mcpConfig"))
            room_skills = collaboration_tools.normalize_skills_config(source.get("skillsConfig"))
            room_tp = (
                collaboration_tools.normalize_tool_policy(source.get("toolPolicy"))
                if isinstance(source.get("toolPolicy"), dict)
                else None
            )
            new_room = dict(
                id=uuid.uuid4().hex,
                name=new_name,
                members=members,
                leadId=lead,
                reviewerId=reviewer,
                projectId=project_id,
                createdAt=time.time(),
                clonedFromRoomId=source_id,
                instructions=text(source.get("instructions"), 4000),
                tokenBudget=integer(source.get("tokenBudget", 524288), 10000, 2097152),
                timeoutSec=integer(source.get("timeoutSec", DEFAULT_TIMEOUT_SEC), 60, 3600),
                maxTasks=integer(source.get("maxTasks", 6), 1, 16),
                maxPeerExchanges=integer(source.get("maxPeerExchanges", MAX_PEER_EXCHANGES_DEFAULT), 0, 12),
                maxRepairRounds=integer(source.get("maxRepairRounds", MAX_REPAIR_ROUNDS), 1, 5),
                mcpConfig=room_mcp,
                skillsConfig=room_skills,
                **({"toolPolicy": room_tp} if room_tp is not None else {}),
                **parse_lease_config(source),
                **parse_compaction_config(source),
                **parse_thought_config(source),
                enforceQuantGate=bool(source.get("enforceQuantGate", False)),
                longHorizon=bool(source.get("longHorizon", False)),
                continuousMode=source.get("continuousMode", True) is not False,
            )
            return self.store.save("room", new_room, 0)

    @staticmethod
    def _slim_latest_run(run):
        if not isinstance(run, dict):
            return run
        slim = {k: v for k in run if k not in ("team", "final", "calls", "results", "toolCalls", "room") for v in (run[k],)}
        if isinstance(slim.get("compactedContext"), dict) and "renderedText" in slim["compactedContext"]:
            slim["compactedContext"] = {kk: vv for kk, vv in slim["compactedContext"].items() if kk != "renderedText"}
        if isinstance(run.get("team"), dict):
            slim["teamBrief"] = {
                str(eid): {
                    kk: ev[kk]
                    for kk in ("id", "name", "role", "backend", "harness", "avatar", "permissionMode", "enabled")
                    if kk in ev
                }
                for eid, ev in run["team"].items()
                if isinstance(ev, dict)
            }
        if isinstance(run.get("room"), dict):
            rr = run["room"]
            slim["room"] = {
                k: rr[k]
                for k in (
                    "id", "name", "projectId", "timeoutSec", "tokenBudget",
                    "maxTasks", "maxPeerExchanges", "maxRepairRounds",
                    "maxAutoExtends", "autoExtendSec", "maxAutoCompactions",
                    "autoCompactThresholdPct", "longHorizon", "maxThoughtChars",
                )
                if k in rr
            }
            from .collaboration_horizon import normalize_legacy_thought_chars
            norm_r_th = normalize_legacy_thought_chars(slim["room"].get("maxThoughtChars"))
            if norm_r_th is not None:
                slim["room"]["maxThoughtChars"] = norm_r_th
        slim["hostOs"] = "windows" if os.name == "nt" else "posix"
        from . import collaboration_horizon
        slim["horizonStatus"] = collaboration_horizon.horizon_snapshot(run)
        calls = run.get("calls")
        if isinstance(calls, dict):
            slim["keptStepsCount"] = len(calls)
            slim["calls"] = {
                ck: {kk: cv[kk] for kk in ("expertId", "permission", "fingerprint", "durationSec") if kk in cv}
                for ck, cv in calls.items()
                if isinstance(cv, dict)
            }
        else:
            slim["keptStepsCount"] = 0
        if isinstance(slim.get("pivotEvents"), list) and len(slim["pivotEvents"]) > 5:
            slim["pivotEvents"] = slim["pivotEvents"][-5:]
        if isinstance(slim.get("handoffEvents"), list) and len(slim["handoffEvents"]) > 5:
            slim["handoffEvents"] = slim["handoffEvents"][-5:]
        if isinstance(slim.get("forkHistory"), list) and len(slim["forkHistory"]) > 5:
            slim["forkHistory"] = slim["forkHistory"][-5:]
        results = run.get("results")
        if isinstance(results, dict):
            slim["results"] = {rk: bool(rv) for rk, rv in results.items()}
        tool_calls = run.get("toolCalls")
        if isinstance(tool_calls, list):
            slim["toolCallsTotal"] = len(tool_calls)
            slim["toolCalls"] = tool_calls[-30:] if len(tool_calls) > 30 else tool_calls
        return slim

    def _cached_compressor_info(self):
        now_m = time.monotonic()
        g_rev = self.store.global_rev()
        ts, rev, val = self._comp_info_cache
        if val is not None and rev == g_rev and (now_m - ts) < 6.0:
            return dict(val)
        comp = resolve_compressor_info(self.board, store=self.store)
        self._comp_info_cache = (now_m, g_rev, comp)
        return dict(comp) if isinstance(comp, dict) else comp

    def detail(self, room_id, after=0, before=0, tail=False, limit=100, include_archived=False, since_rev=0, around=0):
        cur_room_rev = self.store.room_rev(room_id)
        live_lanes_peek = self.live_state.snapshot_room(room_id)
        comp_prog = compaction_core.get_compaction_progress(room_id)
        around_seq = max(0, int(around or 0))
        if around_seq == 0 and since_rev > 0 and after >= 0 and before == 0 and not tail and int(since_rev) == cur_room_rev:
            with self.store._rev_lock:
                rm_hit = self.store._run_meta_cache.get(str(room_id or ""))
            maybe_orphan = rm_hit is None or (
                (rm_hit[1].get("runStatus") in ("queued", "running") or int(rm_hit[1].get("activeRunCount") or 0) > 0)
                and not self.has_active_workers(room_id)
            )
            if not maybe_orphan and not self.has_active_workers(room_id) and not live_lanes_peek and comp_prog.get("status") != "running":
                return {
                    "unchanged": True,
                    "roomRev": cur_room_rev,
                    "catalogRev": self.store.global_rev(),
                }
        room = self.store.get("room", room_id, read_only=True)
        if not room:
            raise ValueError("群聊不存在")
        room_summary = self.store.room_summaries([room_id]).get(room_id)
        room = self._enrich_room_times(room, room_summary)
        runs_page = self.store.runs_slim_page(
            room_id=room_id, limit=20, offset=0, include_archived=include_archived, full_first=True
        )
        first_full = runs_page["firstFull"]
        if first_full and first_full.get("status") in ("queued", "running") and first_full["id"] not in self.workers:
            healed = heal_orphan_run(self, first_full["id"], grace_sec=2.0)
            if healed:
                first_full = healed
                cur_room_rev = self.store.room_rev(room_id)
        hist_keys = (
            "id", "lane", "batchId", "batchIndex", "batchTotal", "createdAt", "updatedAt", "status", "phase", "error", "errorKind",
            "objective", "archived", "archivedAt", "evidenceLevel", "repairRound",
            "reviewMode", "contextAttachments", "writeBacks", "compactionEpoch",
            "autoCompactCount", "manualCompactCount", "needsManualCompact",
            "contextClearedSeq", "contextClearedAt",
        )
        runs = []
        if first_full is not None:
            slim_first = self._slim_latest_run(first_full)
            slim_first["toolCalls"] = self.live_state.get_run_tool_calls(first_full["id"], first_full.get("toolCalls"))
            runs.append(slim_first)
        runs.extend({k: (normalize_lane(r) if k == "lane" else r.get(k)) for k in hist_keys} for r in runs_page["items"])
        memory = normalize_room_memory(self.store.get("room_memory", room_id, read_only=True), room_id)
        cleared_seq = int(memory.get("contextClearedUpToSeq") or 0)
        if around_seq > 0:
            win = self.store.messages_around(
                room_id, around_seq, before_count=12, after_count=max(24, int(limit or 60) - 12)
            )
            msgs = win["messages"]
            has_more = bool(win["hasMoreOlder"])
            has_newer = bool(win["hasMoreNewer"])
        else:
            msgs = self.store.messages(room_id, after=after, limit=limit, before=before, tail=tail)
            if tail and after == 0 and before == 0 and cleared_seq > 0:
                msgs = [m for m in msgs if int(m.get("seq") or 0) >= cleared_seq]
                has_more = (
                    self.store.has_older_messages(room_id, msgs[0]["seq"])
                    if msgs
                    else self.store.has_older_messages(room_id, cleared_seq + 1)
                )
                has_newer = False
            elif before > 0 or (tail and after == 0):
                has_more = self.store.has_older_messages(room_id, msgs[0]["seq"]) if msgs else False
                has_newer = False
            else:
                has_more = len(msgs) >= min(200, max(1, int(limit)))
                has_newer = False
        compressor = self._cached_compressor_info()
        ctx_stats = self.store.room_context_stats(room_id)
        latest_run = runs[0] if runs else None
        token_budget = max(4096, int(room.get("tokenBudget") or 524288))
        run_tokens = int((latest_run or {}).get("reservedTokens") or 0)
        raw_est_tokens = int(ctx_stats.get("estTokens") or 0)
        comp_ctx = (first_full or {}).get("compactedContext") if isinstance((first_full or {}).get("compactedContext"), dict) else {}
        run_cleared = bool(
            cleared_seq > 0
            and first_full
            and (
                int(first_full.get("contextClearedSeq") or 0) >= cleared_seq
                or (
                    first_full.get("status") not in EXECUTING_RUN_STATUSES
                    and float(first_full.get("updatedAt") or 0) <= float(memory.get("contextClearedAt") or 0) + 1.0
                )
            )
        )
        if run_cleared:
            run_tokens = 0
        compacted_seq = max(int(comp_ctx.get("compactedUpToSeq") or 0), int(memory.get("compactedUpToSeq") or 0), cleared_seq)
        carryover_tok = int(memory.get("workingTokens") or 0) if run_cleared else (int(comp_ctx.get("carryoverTokens") or 0) or int(memory.get("workingTokens") or 0))
        if compacted_seq > 0:
            delta_stats = self.store.room_context_stats(room_id, after_seq=compacted_seq)
            window_est = carryover_tok + int(delta_stats.get("estTokens") or 0)
            ctx_stats["estTokens"] = window_est
            active_tokens = max(window_est, run_tokens)
        else:
            active_tokens = max(raw_est_tokens, run_tokens)
        latest_arch_id = str(((comp_ctx.get("archiveDoc") or {}).get("archiveId") if isinstance(comp_ctx.get("archiveDoc"), dict) else "") or memory.get("latestArchiveId") or "")
        ctx_stats.update(
            rawEstTokens=raw_est_tokens,
            compactedUpToSeq=compacted_seq,
            contextClearedUpToSeq=cleared_seq,
            latestArchiveId=latest_arch_id,
            runTokens=run_tokens,
            activeTokens=active_tokens,
            tokenBudget=token_budget,
            usagePct=min(100.0, round((active_tokens / float(token_budget)) * 100.0, 1)),
            kbProjectKey=str(room.get("projectId") or "_global"),
            compactionEpoch=int((latest_run or {}).get("compactionEpoch") or (1 if compacted_seq > 0 else 0)),
        )
        room_summary = self.store.room_summaries([room_id]).get(room_id)
        raw_live_runs = self.store.runs_in_room_by_statuses(room_id, LIVE_ROOM_RUN_STATUSES, limit=64)
        healed_any = False
        for ar in raw_live_runs:
            ar_id = str(ar.get("id") or "")
            if ar_id and ar.get("status") in ("queued", "running") and ar_id not in self.workers:
                if heal_orphan_run(self, ar_id, grace_sec=2.0):
                    healed_any = True
        if healed_any:
            raw_live_runs = self.store.runs_in_room_by_statuses(room_id, LIVE_ROOM_RUN_STATUSES, limit=64)
            cur_room_rev = self.store.room_rev(room_id)
        raw_pending_accept = self.store.runs_in_room_by_statuses(room_id, ("awaiting_acceptance",), limit=64)
        active_runs_list = []
        for r in [*raw_live_runs, *raw_pending_accept[:16]]:
            slim_r = self._slim_latest_run(r)
            if isinstance(slim_r, dict):
                slim_r["lane"] = normalize_lane(r)
            active_runs_list.append(slim_r)
        pending_acceptance_list = [
            {
                "id": str(r.get("id") or ""),
                "lane": normalize_lane(r),
                "batchId": str(r.get("batchId") or ""),
                "batchIndex": r.get("batchIndex"),
                "objective": str(r.get("objective") or ""),
                "status": str(r.get("status") or ""),
                "phase": str(r.get("phase") or ""),
                "createdAt": r.get("createdAt"),
                "updatedAt": r.get("updatedAt"),
                "activeSeconds": r.get("activeSeconds"),
                "evidenceLevel": str(r.get("evidenceLevel") or ""),
                "reviewVerdict": str((r.get("review") or {}).get("verdict") or "") if isinstance(r.get("review"), dict) else "",
            }
            for r in raw_pending_accept
        ]
        active_run_ids = {str(r.get("id") or "") for r in raw_live_runs if r.get("id")}
        with self.lock:
            for w_rid, w_room in self._worker_rooms.items():
                if w_room == str(room_id):
                    active_run_ids.add(w_rid)
        active_step_keys: dict[str, set[str]] = {}
        for r in raw_live_runs:
            rid_r = str(r.get("id") or "")
            if rid_r and isinstance(r.get("inFlightMap"), dict):
                s_keys = {str(k) for k in r["inFlightMap"].keys() if k}
                if isinstance(r.get("inFlight"), dict) and r["inFlight"].get("key"):
                    s_keys.add(str(r["inFlight"]["key"]))
                if s_keys:
                    active_step_keys[rid_r] = s_keys
        live_lanes = self.live_state.snapshot_room(
            room_id, active_run_ids=active_run_ids, active_step_keys=active_step_keys
        )
        q_index = self.store.room_question_index(room_id)
        latest_task_summary = build_latest_task_summary(
            self.board,
            self.store,
            room,
            first_full,
            question_index=q_index,
            live_lanes=live_lanes,
            memory=memory,
            active_runs=raw_live_runs,
            compressor=compressor,
            schedule_llm=True,
        )
        return dict(
            room=room,
            boundProject=self._bound_project_info(room.get("projectId")),
            messages=msgs,
            hasMore=has_more,
            hasNewer=has_newer,
            aroundSeq=around_seq,
            questionIndex=q_index,
            latestTaskSummary=latest_task_summary,
            runs=runs,
            activeRuns=active_runs_list,
            pendingAcceptanceRuns=pending_acceptance_list,
            concurrencyLimits={"roomMax": self._max_room_runs(), "globalMax": self._max_global_workers()},
            liveLanes=live_lanes,
            runsHasMore=runs_page["hasMore"],
            memory=memory,
            compressor=compressor,
            contextStats=ctx_stats,
            roomSummary=room_summary,
            roomRev=cur_room_rev,
            catalogRev=self.store.global_rev(),
            compactionProgress=comp_prog,
            engine="langgraph-v2",
            latestEventSeq=self.event_log.latest_seq(room_id),
            graphTrace=(
                first_full.get("graphTrace")
                if isinstance(first_full, dict) and first_full.get("graphTrace")
                else (self.event_log.project_graph_trace(first_full["id"]) if first_full else [])
            ),
            checkpointCount=int((first_full or {}).get("checkpointCount") or 0),
        )

    def events(self, room_id="", *, run_id="", after_seq=0, limit=200, light=False):
        rid = text(room_id, 80, False) if room_id else ""
        r_id = text(run_id, 80, False) if run_id else ""
        page = self.event_log.list_events_page(rid, run_id=r_id, after_seq=after_seq, limit=limit, light=light)
        latest = self.event_log.latest_seq(rid, run_id=r_id)
        trace = self.event_log.project_graph_trace(r_id) if r_id else []
        lifecycle = (
            "terminal" if (r_id and self.event_log.is_run_terminal(r_id))
            else ("suspended" if (r_id and self.event_log.is_run_suspended(r_id)) else "active")
        )
        return {
            "events": page["items"],
            "nextCursor": page["nextCursor"],
            "hasMore": page["hasMore"],
            "latestSeq": latest,
            "graphTrace": trace,
            "lifecycleState": lifecycle,
            "degraded": not bool(self.event_log.last_write_ok),
        }

    def get_memory(self, room_id):
        room_id = text(room_id, 80, True)
        if not self.store.get("room", room_id):
            raise ValueError("群聊不存在")
        memory = normalize_room_memory(self.store.get("room_memory", room_id), room_id)
        compressor = resolve_compressor_info(self.board, store=self.store)
        snaps = [
            s for s in self.store.list("memory_snapshot", limit=40)
            if s.get("roomId") == room_id
        ][:10]
        last_seq = int(memory.get("distilledUpToSeq") or 0)
        done_ids = set(memory.get("distilledRunIds") or [])
        pending_runs = len([
            r for r in self.store.runs(room_id=room_id, limit=40)
            if r.get("status") in ("awaiting_acceptance", "completed", "rejected") and r.get("id") not in done_ids
        ])
        pending_msgs = len(self.store.messages(room_id, after=last_seq, limit=200))
        return dict(memory=memory, compressor=compressor, snapshots=snaps,
                    pendingRuns=pending_runs, pendingMessages=pending_msgs)

    def compress_memory(self, payload):
        room_id = text(payload.get("roomId"), 80, True)
        if not self.store.get("room", room_id):
            raise ValueError("群聊不存在")
        prefs = payload.get("compressionConfig") if isinstance(payload.get("compressionConfig"), dict) else None
        if prefs:
            save_compression_prefs(self.store, prefs)

        def _run_distill(cancel_event=None):
            emit_compact_progress(self.board, room_id, "", "collect", 12, "正在扫描群聊历史对话与增量研究记录…")
            memory = distill_memory(self.board, self.store, room_id, prefs=prefs, force=True, emit_progress=True, cancel_event=cancel_event)
            compressor = resolve_compressor_info(self.board, store=self.store, prefs=prefs)
            if memory.get("updatedAt"):
                fid = memory.get("fidelity") or {}
                self.store.message(
                    room_id,
                    "system",
                    f"记忆压缩引擎（{memory.get('compressionModel') or 'structural'}）已提炼群聊核心记忆："
                    f"{len(memory.get('coreFacts') or [])} 条事实 · {len(memory.get('decisions') or [])} 条决策"
                    + (f" · 保真度 {fid.get('score')}分({fid.get('status')})" if fid else ""),
                    step="memory",
                )
            return dict(memory=memory, compressor=compressor)

        if payload.get("background") is True:
            return compaction_core.launch_background_job(
                self.board,
                room_id,
                kind="memory",
                label="已进入后台长效记忆提炼队列，前端可继续操作…",
                worker_fn=lambda cancel_ev, _jid: _run_distill(cancel_event=cancel_ev),
            )
        return _run_distill()

    def compact_session(self, payload):
        if payload.get("background") is True:
            room_id = text(payload.get("roomId"), 80, True)
            if not self.store.get("room", room_id):
                raise ValueError("群聊不存在")
            run_id = str(payload.get("runId") or "").strip()
            p_copy = dict(payload)
            return compaction_core.launch_background_job(
                self.board,
                room_id,
                run_id=run_id,
                kind="manual",
                label="已进入后台 ATC v3+ 无损压缩队列，前端可继续操作…",
                worker_fn=lambda cancel_ev, _jid: manual_compact_session(self, p_copy, cancel_event=cancel_ev),
            )
        return manual_compact_session(self, payload)

    def cancel_compaction(self, payload):
        room_id = text(payload.get("roomId"), 80, True)
        return compaction_core.cancel_background_job(self.board, room_id)

    def clear_context(self, payload):
        from .collaboration_context_reset import clear_room_context
        return clear_room_context(self, payload)

    def get_task_summary(self, room_id):
        room_id = text(room_id, 80, True)
        return get_latest_task_summary(self.board, self.store, room_id)

    def refresh_task_summary(self, payload):
        room_id = text(payload.get("roomId"), 80, True)
        return refresh_latest_task_summary(self.board, self.store, room_id, force=True)

    def update_memory(self, payload):
        with self.lock:
            room_id = text(payload.get("roomId"), 80, True)
            if not self.store.get("room", room_id):
                raise ValueError("群聊不存在")
            if payload.get("reset") is True:
                empty = normalize_room_memory(None, room_id)
                saved = self.store.save("room_memory", empty)
                return dict(memory=saved, compressor=resolve_compressor_info(self.board, store=self.store))
            cur = normalize_room_memory(self.store.get("room_memory", room_id), room_id)
            if "pinnedNotes" in payload:
                cur["pinnedNotes"] = text(payload.get("pinnedNotes"), 1500)
            for field_name in ("constraints", "coreFacts", "decisions", "openQuestions", "risks", "researchProcess", "formulasAndSpecs", "documentPointers"):
                if field_name in payload and isinstance(payload[field_name], list):
                    cur[field_name] = [text(x, 360) for x in payload[field_name] if str(x or "").strip()]
            if "summary" in payload:
                cur["summary"] = text(payload.get("summary"), 1600)
            cur["updatedAt"] = time.time()
            saved = self.store.save("room_memory", normalize_room_memory(cur, room_id))
            return dict(memory=saved, compressor=resolve_compressor_info(self.board, store=self.store))

    def _ingest_kb_safe(self, run):
        if not isinstance(run, dict) or run.get("kbIngested"):
            return None
        try:
            from . import kb_curator
            entry = kb_curator.ingest_collaboration_run(self.board, run)
            if entry:
                with self.lock:
                    stored = self.store.get("run", run["id"])
                    if stored and not stored.get("kbIngested"):
                        stored["kbIngested"] = True
                        self.store.save("run", stored)
                run["kbIngested"] = True
            return entry
        except Exception:
            return None

    def _schedule_memory_distill(self, room_id, prefs=None, run=None):
        with self.lock:
            existing = self._memory_jobs.get(room_id)
            if existing and existing.is_alive():
                return
            def _run_distill():
                try:
                    distill_memory(self.board, self.store, room_id, prefs=prefs, force=False)
                except Exception:
                    pass
                if run is not None:
                    self._ingest_kb_safe(run)
                    try:
                        from . import collaboration_hermes
                        collaboration_hermes.crystallize_procedural_skill(self.board, self.store, run)
                        if run.get("status") in ("completed", "failed"):
                            collaboration_hermes.update_skill_feedback(
                                self.store, run, succeeded=(run.get("status") == "completed")
                            )
                    except Exception:
                        pass
                with self.lock:
                    self._memory_jobs.pop(room_id, None)
            th = threading.Thread(target=_run_distill, daemon=True, name="collab-mem-" + str(room_id)[:8])
            self._memory_jobs[room_id] = th
            th.start()

    def list_runs(self, room_id, offset=0, limit=20, include_archived=False):
        room_id = text(room_id, 80, True)
        if not self.store.get("room", room_id, read_only=True):
            raise ValueError("群聊不存在")
        page = self.store.runs_slim_page(room_id=room_id, limit=limit, offset=offset, include_archived=include_archived, full_first=False)
        page["items"] = [
            {k: (normalize_lane(r) if k == "lane" else r.get(k)) for k in ("id", "roomId", "lane", "createdAt", "updatedAt", "status", "phase", "error", "objective", "archived", "archivedAt", "evidenceLevel", "repairRound")}
            for r in page["items"]
        ]
        page.pop("firstFull", None)
        return page

    def run_detail(self, run_id):
        run = self.store.get("run", text(run_id, 80, True))
        if not run:
            raise ValueError("任务不存在")
        run = dict(run)
        run["toolCalls"] = self.live_state.get_run_tool_calls(run["id"], run.get("toolCalls"))
        return run

    def get_run_context(self, run_id, room_id=""):
        return get_run_context_for_room(self.board, self.store, text(run_id, 80, True), room_id=text(room_id, 80, False))

    def write_back_review(self, payload):
        return execute_write_back_review(self.board, self.store, self.lock, payload)

    def preview_context(self, payload):
        return preview_room_context(self.board, self.store, payload)

    def archive(self, payload):
        with self.lock:
            kind = str(payload.get("kind") or "").strip()
            if kind not in ("room", "expert", "run"):
                raise ValueError("归档类型必须为 room / expert / run")
            ident = text(payload.get("id"), 80, True)
            collaboration_supernova.guard_supernova_archive(kind, ident)
            archived = payload.get("archived", True) is not False
            obj = self.store.get(kind, ident)
            if not obj:
                raise ValueError("对象不存在")
            if kind == "run" and archived and obj.get("status") in ("queued", "running", "awaiting_approval", "awaiting_user"):
                raise Conflict("执行中或等待处理的任务不能归档，请先取消或结清")
            if kind == "room" and archived:
                active_runs = self.store.runs_in_room_by_statuses(ident, ("queued", "running"), limit=1)
                if active_runs:
                    raise Conflict("该群聊尚有执行中的任务，请先停止后再删除")
            return self.store.archive(kind, ident, archived=archived)

    def submit(self, payload):
        with self.lock:
            room = self.store.get("room", str(payload.get("roomId") or ""))
            if not room:
                raise ValueError("群聊不存在")
            request_id = text(payload.get("requestId"), 80, True)
            raw_lane_val = str(payload.get("lane") or payload.get("topicId") or "").strip()
            concurrent_req = bool(payload.get("concurrent") or payload.get("parallel") or raw_lane_val.lower() == "auto")
            explicit_lane = bool(raw_lane_val and raw_lane_val.lower() not in ("auto", DEFAULT_LANE))
            force_parallel = bool(payload.get("forceParallelLane"))
            batch_id = normalize_lane(payload.get("batchId")) if payload.get("batchId") else ""
            batch_index = int(payload["batchIndex"]) if payload.get("batchIndex") is not None else None
            batch_total = int(payload["batchTotal"]) if payload.get("batchTotal") is not None else None
            lane = normalize_lane(payload) if explicit_lane else DEFAULT_LANE
            norm_files = self._normalize_file_attachments(payload.get("fileAttachments"))
            norm_refs = normalize_context_refs(payload.get("contextRefs"), storage=self.board.storage)
            raw_text = str(payload.get("text") or "").strip()
            if not raw_text and norm_files:
                names_preview = "、".join(x["name"] for x in norm_files[:3])
                raw_text = f"请结合所附文件/图片（{names_preview}）进行分析处理"
            prompt = text(raw_text, 12000, True)
            raw_mode = str(payload.get("reviewMode") or "").strip().lower()
            review_mode = raw_mode if raw_mode in ("review", "discussion", "normal") else ("review" if norm_refs else "normal")
            files_sig = ",".join(f"{x['id']}:{x.get('sha256','')}" for x in norm_files)
            context_sig = context_refs_signature(norm_refs, review_mode) + (f"|files:{files_sig}" if files_sig else "")
            if isinstance(payload.get("compressionConfig"), dict):
                save_compression_prefs(self.store, payload["compressionConfig"])
            if "mentionIds" in payload:
                raw_mentions = payload["mentionIds"]
                if not isinstance(raw_mentions, list):
                    raise ValueError("mentionIds 必须为专家 ID 数组")
                if any(not isinstance(x, str) or not x.strip() for x in raw_mentions):
                    raise ValueError("mentionIds 只能包含非空专家 ID")
                mention_ids = [x.strip() for x in raw_mentions] or [room["leadId"]]
            else:
                mention_ids = [str(payload.get("mentionId") or room["leadId"])]
            if len(set(mention_ids)) != len(mention_ids):
                raise ValueError("不能重复 @ 同一位专家")
            mention = mention_ids[0] if len(mention_ids) == 1 else room["leadId"]
            ident = hashlib.sha256((room["id"] + ":" + request_id).encode()).hexdigest()[:32]
            prior = self.store.get("run", ident)
            if prior:
                prior_mentions = prior.get("mentionIds") or [prior.get("mentionId") or room["leadId"]]
                prior_lane = normalize_lane(prior)
                lane_ok = (prior_lane == lane) if explicit_lane else (
                    prior_lane == DEFAULT_LANE or ((concurrent_req or force_parallel) and prior_lane == f"p-{ident[:8]}")
                )
                if prior["objective"] != prompt or prior_mentions != mention_ids or str(prior.get("contextSignature") or "") != context_sig or not lane_ok:
                    raise Conflict("此请求编号已用于其他任务或引用上下文配置，请重新发送")
                return prior
            if force_parallel and not explicit_lane:
                lane = f"p-{ident[:8]}"
            experts = {x["id"]: x for x in self.store.list("expert")}
            if any(not experts.get(x, {}).get("enabled") for x in room["members"]):
                raise ValueError("群成员已停用，请更新群配置")
            if experts[room["leadId"]]["role"] != "lead" or experts[room["reviewerId"]]["role"] != "reviewer":
                raise ValueError("群成员角色已变化，请更新群配置")
            allowed_non_workers = {room["leadId"], room["reviewerId"]}
            worker_mentions = [x for x in mention_ids if x not in allowed_non_workers]
            if len(worker_mentions) > room["maxTasks"]:
                raise ValueError("@ 的执行专家数量不能超过群聊任务上限")
            if any(x not in room["members"] or (x not in allowed_non_workers and experts[x]["role"] != "worker") for x in mention_ids):
                raise ValueError("任务只能派给本群成员（主理人、执行专家或独立审计）")
            current = self.store.active_run_in_lane(room["id"], lane)
            if current:
                answered = any(x.get("requestId") == request_id for x in (current.get("clarification") or {}).get("rounds", []))
                if current.get("status") == "awaiting_user" or answered:
                    return self._clarification_reply(current, request_id, prompt, mention_ids, extra_context_refs=norm_refs, extra_file_attachments=norm_files)
                if current.get("status") == "awaiting_acceptance" and payload.get("autoAcceptPrevious") is True:
                    acc_note = "用户在长效群聊中继续下一轮任务，自动结清上一轮交付并沉淀记忆"
                    to_accept = [current]
                    if not explicit_lane and not concurrent_req:
                        for extra_acc in self.store.runs_in_room_by_statuses(room["id"], ("awaiting_acceptance",), limit=64):
                            if extra_acc["id"] != current["id"]:
                                to_accept.append(extra_acc)
                    for acc_item in to_accept:
                        acc_item.update(
                            status="completed",
                            acceptance=dict(note=acc_note, at=time.time(), actor="operator", auto=True),
                        )
                        self.store.save("run", acc_item)
                    msg_acc = (
                        f"已自动结清 {len(to_accept)} 项待验收交付并触发记忆提炼，继续当前群聊下一轮任务。"
                        if len(to_accept) > 1
                        else "已自动结清上一轮交付并触发记忆提炼，继续当前群聊下一轮任务。"
                    )
                    self.store.message(room["id"], "system", msg_acc, runId=current["id"], lane=lane, step="auto-accept")
                    try:
                        distill_memory(self.board, self.store, room["id"], force=False)
                    except Exception:
                        pass
                    for acc_item in to_accept:
                        self._ingest_kb_safe(acc_item)
                elif concurrent_req and not explicit_lane:
                    lane = f"p-{ident[:8]}"
                else:
                    lane_note = f"（泳道 {lane}）" if lane != DEFAULT_LANE else ""
                    raise Conflict(f"本群已有未结清任务{lane_note}，请继续、验收或取消后再派单")
            running_in_room = self.store.runs_in_room_by_statuses(room["id"], EXECUTING_RUN_STATUSES, limit=64)
            room_limit = self._max_room_runs()
            if len(running_in_room) >= room_limit:
                raise Conflict(f"本群并发执行任务已达上限（{room_limit} 个），请等待部分完成或取消后再派单")
            global_limit = self._max_global_workers()
            if len(self.workers) >= global_limit:
                raise Conflict(f"网关全局并发任务上限为 {global_limit}，请稍候再派单")
            team = {x: dict(experts[x]) for x in room["members"]}
            for expert in team.values():
                if expert["backend"] == "api":
                    provider = self.board.runner.openai_store.get_provider(expert["providerId"], purpose="chat")
                    if not provider:
                        raise ValueError("群成员的 API 配置已不可用")
                    if not expert.get("providerId") and provider.get("id"):
                        expert["providerId"] = str(provider["id"])
                    expert["model"] = expert["model"] or str(provider.get("model") or "")
                    expert["providerBaseUrl"] = str(provider.get("baseUrl") or "")
                else:
                    item = self._harness_item(expert.get("harness"))
                    if not chat_capable(item):
                        raise ValueError("群成员的 CLI/harness 已不可用或未安装，请更新专家配置")
                    expert["resolvedPermission"] = resolve_permission(item, expert.get("permissionMode") or "read-only")
            project = self._bound_project(room.get("projectId"))
            cur_mem = normalize_room_memory(self.store.get("room_memory", room["id"]), room["id"])
            ctx_snap = build_run_context_snapshot(
                self.board, self.store, room, team, norm_refs,
                objective=prompt, review_mode=review_mode, context_version=1,
            ) if norm_refs else {}
            raw_lh = payload.get("longHorizon") if "longHorizon" in payload else None
            eff_lh = bool(raw_lh) if isinstance(raw_lh, bool) else None
            run = dict(id=ident, roomId=room["id"], lane=lane, room=room, team=team, mentionId=mention, mentionIds=mention_ids,
                       project=project,
                       **({"batchId": batch_id} if batch_id else {}),
                       **({"batchIndex": batch_index} if batch_index is not None else {}),
                       **({"batchTotal": batch_total} if batch_total is not None else {}),
                       objective=prompt, status="queued", phase="clarify", tasks=[], results={}, calls={}, toolCalls=[],
                       clarification={"rounds": []}, repairRound=0,
                       ledger={"intent": "", "facts": [], "assumptions": [], "decisions": [], "openQuestions": [], "dimensions": []},
                       peerExchanges=[], memorySnapshotVersion=cur_mem.get("version", 0),
                       contextRefs=norm_refs, contextAttachments=ctx_snap.get("attachments") or [],
                       contextCoverage=ctx_snap.get("coverage") or {}, contextEstimate=ctx_snap.get("estimate") or {},
                       contextSignature=context_sig, contextVersion=1, reviewMode=review_mode, writeBacks={},
                       fileAttachments=norm_files, webResearch=bool(payload.get("webResearch", False)),
                       longHorizon=eff_lh,
                       approvals=[], reservedTokens=0, createdAt=time.time(), turnStartedAt=time.time(), activeSeconds=0,
                       pendingApproval=None, inFlight=None, error="", errorKind="", evidenceLevel="exploration")
            if ctx_snap:
                save_run_context(self.store, ident, room["id"], ctx_snap)
            run = self.store.save("run", run)
            self.store.message(room["id"], "user", prompt, runId=ident, lane=lane, mentionId=mention, mentionIds=mention_ids,
                               **({"batchId": batch_id} if batch_id else {}),
                               contextRefs=norm_refs, contextAttachments=ctx_snap.get("attachments") or [],
                               contextCoverage=ctx_snap.get("coverage") or {}, reviewMode=review_mode,
                               fileAttachments=norm_files,
                               step="clarify" if mention_ids == [room["leadId"]] else "dispatch")
            self._start(run)
            collaboration_supernova.on_user_message(self, room, run, prompt)
            return run

    def _clarification_reply(self, run, request_id, prompt, mention_ids, extra_context_refs=None, extra_file_attachments=None):
        rounds = run.setdefault("clarification", {}).setdefault("rounds", [])
        for item in rounds:
            if item.get("requestId") == request_id:
                if item.get("answer") != prompt or item.get("mentionIds", [run["room"]["leadId"]]) != mention_ids:
                    raise Conflict("此请求编号已用于其他澄清回复，请刷新后重试")
                return run
        target = next((x for x in reversed(rounds) if not x.get("answer")), None)
        if not target:
            raise Conflict("当前没有等待回复的澄清问题，请刷新")
        extra_refs = list(extra_context_refs or [])
        msg_attachments = []
        msg_coverage = {}
        if extra_refs:
            merged = list(run.get("contextRefs") or [])
            seen = {r.get("key") for r in merged}
            for r in extra_refs:
                if r.get("key") not in seen:
                    merged.append(r)
                    seen.add(r.get("key"))
            next_v = int(run.get("contextVersion") or 1) + 1
            snap = build_run_context_snapshot(
                self.board, self.store, run["room"], run["team"], merged,
                objective=run.get("objective") or prompt, review_mode=run.get("reviewMode") or "review", context_version=next_v,
            )
            save_run_context(self.store, run["id"], run["roomId"], snap)
            run.update(contextRefs=merged, contextAttachments=snap.get("attachments") or [],
                       contextCoverage=snap.get("coverage") or {}, contextEstimate=snap.get("estimate") or {},
                       contextVersion=next_v)
            msg_attachments = snap.get("attachments") or []
            msg_coverage = snap.get("coverage") or {}
        extra_files = list(extra_file_attachments or [])
        if extra_files:
            merged_files = list(run.get("fileAttachments") or [])
            seen_f = {f.get("id") for f in merged_files}
            for f_item in extra_files:
                if f_item.get("id") not in seen_f and len(merged_files) < MAX_FILE_ATTACHMENTS:
                    merged_files.append(f_item)
                    seen_f.add(f_item.get("id"))
            run["fileAttachments"] = merged_files
        prev_worker = self.workers.get(run["id"])
        if prev_worker is not None and prev_worker.is_alive():
            raise Conflict("上一轮澄清仍在收尾，请稍候 1 秒后重试")
        target.update(answer=prompt, mentionIds=mention_ids, requestId=request_id, answeredAt=time.time())
        self.store.message(run["roomId"], "user", prompt, runId=run["id"], lane=normalize_lane(run), mentionId=run["room"]["leadId"],
                           mentionIds=mention_ids, contextRefs=extra_refs, contextAttachments=msg_attachments,
                           contextCoverage=msg_coverage, fileAttachments=extra_files, step="clarify-reply", requestId=request_id)
        consulted = [run["team"][x]["name"] for x in mention_ids if x != run["room"]["leadId"]]
        if consulted:
            self.store.message(run["roomId"], "system", "澄清补充将先由 " + "、".join(consulted)
                               + " 分别核查，再交群主判断；独立审计仍在执行后进行。", runId=run["id"], step="consult")
        run.update(status="queued", error="", errorKind="", turnStartedAt=time.time())
        run = self.store.save("run", run)
        self._start(run)
        collaboration_supernova.on_user_message(self, run.get("room"), run, prompt)
        return run

    def resend(self, payload):
        room_id = str(payload.get("roomId") or "")
        room = self.store.get("room", room_id)
        if not room:
            raise ValueError("群聊不存在")
        message_seq = integer(payload.get("messageSeq"), 1, 10**12)
        target_msg = self.store.get_message(room_id, message_seq)
        if not target_msg or target_msg.get("sender") != "user":
            raise ValueError("只能回退并重发用户消息")
        if "text" in payload and payload["text"] is not None:
            new_prompt = text(payload.get("text"), 12000, True)
        else:
            new_prompt = text(target_msg.get("text"), 12000, True)
        if "mentionIds" in payload and payload["mentionIds"] is not None:
            raw_mentions = payload["mentionIds"]
            if not isinstance(raw_mentions, list):
                raise ValueError("mentionIds 必须为专家 ID 数组")
            if any(not isinstance(x, str) or not x.strip() for x in raw_mentions):
                raise ValueError("mentionIds 只能包含非空专家 ID")
            new_mentions = [x.strip() for x in raw_mentions] or [room["leadId"]]
        else:
            new_mentions = target_msg.get("mentionIds") or ([target_msg["mentionId"]] if target_msg.get("mentionId") else [room["leadId"]])
        if len(set(new_mentions)) != len(new_mentions):
            raise ValueError("不能重复 @ 同一位专家")
        new_request_id = text(payload.get("requestId"), 80) or uuid.uuid4().hex
        pre_run = self.store.get("run", str(target_msg.get("runId") or "")) if target_msg.get("runId") else None
        resend_lane = normalize_lane(payload if ("lane" in payload or "topicId" in payload) else (pre_run or target_msg))

        threads = []
        with self.lock:
            for r in self.store.runs(room_id=room_id, active=True, limit=20):
                stop_evt = self.stops.get(r["id"])
                if stop_evt:
                    stop_evt.set()
                worker = self.workers.get(r["id"])
                if worker and worker.is_alive():
                    threads.append(worker)
        deadline = time.monotonic() + 1.6
        for worker in threads:
            rem = max(0.05, deadline - time.monotonic())
            worker.join(timeout=min(0.8, rem))

        with self.lock:
            if any(r["id"] in self.workers for r in self.store.runs(room_id=room_id, active=True, limit=20)):
                raise Conflict("原任务正在中止，请稍候片刻再试")
            target_msg = self.store.get_message(room_id, message_seq)
            if not target_msg or target_msg.get("sender") != "user":
                raise ValueError("只能回退并重发用户消息")
            room = self.store.get("room", room_id)
            if not room:
                raise ValueError("群聊不存在")
            target_run = self.store.get("run", str(target_msg.get("runId") or "")) if target_msg.get("runId") else None

            def _cancel_archive(r_obj):
                r_obj.update(status="cancelled", archived=True, archivedAt=time.time(), pendingApproval=None, inFlight=None)
                self.store.save("run", r_obj)

            if target_msg.get("step") == "clarify-reply" and target_run:
                rounds = list((target_run.get("clarification") or {}).get("rounds") or [])
                req_id = str(target_msg.get("requestId") or "")
                round_idx = -1
                for idx in range(len(rounds) - 1, -1, -1):
                    item = rounds[idx]
                    if req_id and item.get("requestId") == req_id:
                        round_idx = idx
                        break
                    if not req_id and item.get("answer") == target_msg.get("text"):
                        round_idx = idx
                        break
                if round_idx >= 0:
                    round_no = round_idx + 1
                    rounds = rounds[:round_no]
                    rounds[round_idx] = dict(rounds[round_idx], answer="", requestId="", answeredAt=None, consultations={}, mentionIds=[])
                    kept_calls = {}
                    for ck, cv in (target_run.get("calls") or {}).items():
                        parts = ck.split(":")
                        if parts[0] == "clarify" and len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) <= round_no:
                            kept_calls[ck] = cv
                        elif parts[0] == "clarify-consult" and len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) < round_no:
                            kept_calls[ck] = cv
                    target_run.update(
                        clarification={"rounds": rounds},
                        calls=kept_calls,
                        tasks=[],
                        results={},
                        review=None,
                        final="",
                        error="",
                        phase="clarify",
                        repairRound=0,
                        repairNotices=[],
                        peerExchanges=[],
                        pendingApproval=None,
                        inFlight=None,
                        status="awaiting_user",
                        archived=False,
                    )
                    target_run.pop("archivedAt", None)
                    for r in self.store.runs(room_id=room_id, limit=200):
                        if r["id"] == target_run["id"]:
                            continue
                        if r.get("createdAt", 0) >= target_run.get("createdAt", 0) or r.get("status") in (
                            "queued", "running", "awaiting_approval", "awaiting_user", "interrupted", "awaiting_acceptance"
                        ):
                            _cancel_archive(r)
                            self.live_state.clear_run(room_id, r["id"])
                    self.store.delete_messages_from(room_id, message_seq)
                    target_run = self.store.save("run", target_run)
                    if isinstance(payload.get("compressionConfig"), dict):
                        save_compression_prefs(self.store, payload["compressionConfig"])
                    return self._clarification_reply(target_run, new_request_id, new_prompt, new_mentions)

            cutoff = target_run.get("createdAt", 0) if target_run else target_msg.get("createdAt", 0)
            if target_run:
                _cancel_archive(target_run)
            for r in self.store.runs(room_id=room_id, limit=200):
                if target_run and r["id"] == target_run["id"]:
                    continue
                if r.get("createdAt", 0) >= cutoff - 0.001 or r.get("status") in (
                    "queued", "running", "awaiting_approval", "awaiting_user", "interrupted", "awaiting_acceptance"
                ):
                    _cancel_archive(r)
                    self.live_state.clear_run(room_id, r["id"])
            resend_refs = payload.get("contextRefs") if "contextRefs" in payload else target_msg.get("contextRefs")
            resend_mode = payload.get("reviewMode") if "reviewMode" in payload else target_msg.get("reviewMode")
            resend_files = payload.get("fileAttachments") if "fileAttachments" in payload else target_msg.get("fileAttachments")
            self.store.delete_messages_from(room_id, message_seq)
            return self.submit({
                "roomId": room_id, "lane": resend_lane, "requestId": new_request_id, "text": new_prompt,
                "mentionIds": new_mentions, "contextRefs": resend_refs, "reviewMode": resend_mode,
                "fileAttachments": resend_files, "compressionConfig": payload.get("compressionConfig"),
            })

    def _max_room_runs(self) -> int:
        return resolve_concurrency_limit(
            ("ALLHARNESS_COLLAB_MAX_ROOM_RUNS", "FLOWOPS_COLLAB_MAX_ROOM_RUNS"),
            MAX_CONCURRENT_RUNS_PER_ROOM,
            DEFAULT_MAX_ROOM_RUNS,
            1,
            32,
        )

    def _max_global_workers(self) -> int:
        return resolve_concurrency_limit(
            ("ALLHARNESS_COLLAB_MAX_WORKERS", "FLOWOPS_COLLAB_MAX_WORKERS"),
            MAX_GLOBAL_WORKERS,
            DEFAULT_MAX_GLOBAL_WORKERS,
            4,
            64,
        )

    def has_active_workers(self, room_id: str = "") -> bool:
        rid = str(room_id or "").strip()
        with self.lock:
            if not rid:
                return any(th is not None and th.is_alive() for th in self.workers.values())
            return any(
                rm == rid and self.workers.get(r_id) is not None and self.workers[r_id].is_alive()
                for r_id, rm in self._worker_rooms.items()
            )

    def submit_batch(self, payload):
        return parallel_submit_batch(self, payload)

    def batch_status(self, **kwargs):
        return parallel_wait_batch_status(self, **kwargs)

    def _resolve_batch_targets(self, payload: dict, statuses) -> list[dict]:
        rids = [str(x).strip() for x in (payload.get("runIds") or ()) if str(x or "").strip()]
        bid = str(payload.get("batchId") or "").strip()
        room_id = str(payload.get("roomId") or "").strip()
        if rids:
            cands = self.store.runs_by_ids(rids, room_id=room_id)
        elif bid:
            cands = self.store.runs_by_batch(bid, room_id=room_id, limit=64)
        elif room_id:
            cands = self.store.runs_in_room_by_statuses(room_id, statuses, limit=64)
        else:
            raise ValueError("批量操作必须提供 roomId、batchId 或 runIds")
        allowed = set(statuses)
        return [r for r in cands if r.get("status") in allowed]

    def set_room_long_horizon(self, payload):
        room_id = text((payload or {}).get("roomId"), 80, True)
        with self.lock:
            room = self.store.get("room", room_id)
            if not room:
                raise ValueError("群聊不存在")
            room["longHorizon"] = bool((payload or {}).get("longHorizon"))
            room["updatedAt"] = time.time()
            return self.store.save("room", room)

    def fork_step(self, payload):
        from . import collaboration_hermes
        return collaboration_hermes.fork_step_with_expert(self, payload)

    def list_procedural_skills(self, limit=100):
        from . import collaboration_hermes
        return collaboration_hermes.list_procedural_skills(self.store, limit=limit)

    def delete_procedural_skill(self, payload):
        from . import collaboration_hermes
        return collaboration_hermes.delete_procedural_skill(self.store, str((payload or {}).get("id") or ""))

    def control(self, payload):
        action = str(payload.get("action") or "")
        if action == "accept_all":
            note = text(payload.get("note"), 2000, True)
            accepted: list[dict] = []
            rooms_touched: set[str] = set()
            with self.lock:
                targets = self._resolve_batch_targets(payload, ("awaiting_acceptance",))
                if not targets:
                    raise Conflict("当前没有等待人工验收的并发任务")
                for item in targets:
                    item.update(status="completed", acceptance=dict(note=note, at=time.time(), actor="operator", batch=True))
                    saved_item = self.store.save("run", item)
                    accepted.append(saved_item)
                    rooms_touched.add(str(saved_item.get("roomId") or ""))
                for rid_t in sorted(rooms_touched):
                    r_runs = [x for x in accepted if str(x.get("roomId") or "") == rid_t]
                    if rid_t and r_runs:
                        self.store.message(
                            rid_t, "operator",
                            f"批量人工验收（{len(r_runs)} 项）：{note}",
                            runId=r_runs[0]["id"], step="accept-all",
                        )
            for saved_item in accepted:
                self._ingest_kb_safe(saved_item)
            for rid_t in sorted(rooms_touched):
                if rid_t:
                    self._schedule_memory_distill(rid_t)
            return {
                "action": "accept_all",
                "status": "completed",
                "acceptedCount": len(accepted),
                "runIds": [x["id"] for x in accepted],
                "runs": [self._slim_latest_run(x) for x in accepted],
            }
        if action == "cancel_all":
            cancelled_ctx: list[tuple[str, str, dict]] = []
            with self.lock:
                targets = self._resolve_batch_targets(
                    payload, ("queued", "running", "awaiting_approval", "awaiting_user", "interrupted")
                )
                for item in targets:
                    stop = self.stops.get(item["id"])
                    if stop:
                        stop.set()
                    item.update(status="cancelled", pendingApproval=None)
                    saved_c = self.store.save("run", item)
                    cancelled_ctx.append((str(saved_c.get("roomId") or ""), saved_c["id"], saved_c))
                by_room: dict[str, list[str]] = {}
                for c_rid, c_run_id, _ in cancelled_ctx:
                    by_room.setdefault(c_rid, []).append(c_run_id)
                for c_rid, c_ids in by_room.items():
                    if c_rid and c_ids:
                        self.store.message(
                            c_rid, "system",
                            f"人工批量取消 {len(c_ids)} 个任务；在途调用可能已产生费用，不自动重放。",
                            runId=c_ids[0], step="cancel-all",
                        )
            for c_rid, c_run_id, _ in cancelled_ctx:
                self.live_state.flush(room_id=c_rid, run_id=c_run_id, timeout=1.5)
                self.live_state.clear_run(c_rid, c_run_id)
                try:
                    self._publish_collab_delta(c_rid, c_run_id, step="cancel", kind="run_settled", status="cancelled")
                except Exception:
                    pass
            return {
                "action": "cancel_all",
                "status": "cancelled",
                "cancelledCount": len(cancelled_ctx),
                "runIds": [x[1] for x in cancelled_ctx],
                "runs": [self._slim_latest_run(x[2]) for x in cancelled_ctx],
            }

        cancel_ctx = None
        with self.lock:
            run = self.store.get("run", str(payload.get("runId") or ""))
            if not run:
                raise ValueError("任务不存在")
            action = payload.get("action")
            if action == "cancel":
                if run["status"] in ("completed", "cancelled"):
                    return run
                stop = self.stops.get(run["id"])
                if stop:
                    stop.set()
                run.update(status="cancelled", pendingApproval=None)
                self.store.message(run["roomId"], "system", "人工取消任务；在途调用可能已产生费用，不自动重放。", runId=run["id"])
                cancel_ctx = (run["roomId"], run["id"], self.store.save("run", run))
        if cancel_ctx is not None:
            c_room_id, c_run_id, saved_cancel = cancel_ctx
            self.live_state.flush(room_id=c_room_id, run_id=c_run_id, timeout=1.5)
            self.live_state.clear_run(c_room_id, c_run_id)
            try:
                self._publish_collab_delta(c_room_id, c_run_id, step="cancel", kind="run_settled", status="cancelled")
            except Exception:
                pass
            return saved_cancel
        with self.lock:
            run = self.store.get("run", str(payload.get("runId") or ""))
            if not run:
                raise ValueError("任务不存在")
            action = payload.get("action")
            if action == "accept":
                if run["status"] != "awaiting_acceptance":
                    raise Conflict("仅审计通过且等待人工验收的任务可结清")
                note = text(payload.get("note"), 2000, True)
                run.update(status="completed", acceptance=dict(note=note, at=time.time(), actor="operator"), resumeFromCheckpoint=False)
                self.store.message(run["roomId"], "operator", "人工验收：" + note, runId=run["id"])
                saved = self.store.save("run", run)
                self.event_log.append(run["roomId"], run["id"], "run.completed", step="accept", status="completed")
                self._ingest_kb_safe(saved)
                self._schedule_memory_distill(run["roomId"], run=saved)
                return saved
            run, action, already_extended, immediate = handle_control_lease(self, run, action, payload, Conflict)
            if immediate is not None:
                return immediate
            run, action, compacted, immediate_compact = handle_control_compaction(self, run, action, payload, Conflict)
            if immediate_compact is not None:
                return immediate_compact
            if action not in ("resume", "approve"):
                raise ValueError("未知控制动作")
            if run["id"] in self.workers:
                raise Conflict("任务仍在执行，请稍后")
            if any(r["id"] != run["id"] for r in self.store.runs(room_id=run["roomId"], active=True, lane=normalize_lane(run))):
                raise Conflict("本群已有其他未结清任务，不能同时恢复旧任务")
            if action == "approve":
                pending = run.get("pendingApproval")
                if run["status"] != "awaiting_approval" or not pending or payload.get("approvalId") != pending["id"]:
                    raise Conflict("审批已失效，请刷新")
                run["approvals"].append(pending["id"])
                if payload.get("approveBatch") is True:
                    run["approvals"].extend(x["id"] for x in (run.get("batchPrecheckApprovals") or []) if isinstance(x, dict) and x.get("id") and x.get("ready") and x["id"] not in run["approvals"])
            elif run["status"] not in ("interrupted", "failed", "rejected"):
                raise Conflict("当前状态不能继续")
            if action == "resume" and run.get("needsManualCompact") and not compacted:
                raise Conflict("自动压缩次数已用完（已达上限），请点击「智能压缩并继续」手动压缩后再继续")
            if action == "resume" and not already_extended:
                ext_req = payload.get("extendTimeoutSec")
                room_timeout = float((run.get("room") or {}).get("timeoutSec") or 900)
                active_sec = float(run.get("activeSeconds") or 0)
                rem_budget = room_timeout - active_sec
                if ext_req is not None or active_sec >= room_timeout or (active_sec > 0 and rem_budget < min(120.0, room_timeout * 0.2)):
                    try:
                        apply_manual_extension(run, self.store, extend_sec=ext_req)
                    except ValueError:
                        if ext_req is not None or active_sec >= room_timeout:
                            raise
            was_rejected = (run["status"] == "rejected")
            if run["status"] in ("failed", "interrupted"):
                evict_failed_step_checkpoints(run)
            elif was_rejected:
                next_rr = int(run.get("repairRound") or 0) + 1
                run["repairRound"] = next_rr
                run["maxRepairRoundsOverride"] = max(int(run.get("maxRepairRoundsOverride") or 0), next_rr)
                run["phase"] = "repair"
                run["resumeFromCheckpoint"] = False
                calls_map = run.get("calls")
                if isinstance(calls_map, dict):
                    for stale_k in [k for k in calls_map if k == f"review:{next_rr}" or k.startswith((f"review:{next_rr}:", f"repair:{next_rr}:"))]:
                        calls_map.pop(stale_k, None)
            if action == "resume":
                resume_hint = text(payload.get("resumeHint"), 1000, False)
                if resume_hint:
                    run["pendingResumeHint"] = resume_hint
                    kept_n = len(run.get("calls") or {})
                    self.store.message(
                        run["roomId"], "system",
                        f"{'从审计驳回处定向补齐' if was_rejected else '从断点恢复'}（已保留 {kept_n} 步产出）· 补充提示：{resume_hint}",
                        runId=run["id"], step="resume",
                    )
                else:
                    run["pendingResumeHint"] = ""
                    if was_rejected:
                        kept_n = len(run.get("calls") or {})
                        self.store.message(
                            run["roomId"], "system",
                            f"从审计驳回处启动第 {run['repairRound']} 轮定向补齐（无损保留已完成 {kept_n} 步产出）",
                            runId=run["id"], step="resume",
                        )
            chat_obj = getattr(self.board, "chat", None)
            close_fn = (lambda cid: chat_obj.close(cid, actor="collaboration")) if chat_obj and hasattr(chat_obj, "close") else None
            scrub_abandoned_inflight(run, preserve_unknown_inflight=False, clear_warm_chats=True, close_chat_fn=close_fn)
            run["restartRecoverCount"] = 0
            run["interruptedByRestart"] = False
            run.update(status="queued", error="", errorRaw="", errorKind="", errorMeta=None, taskErrors={}, pendingApproval=None, turnStartedAt=time.time())
            run = self.store.save("run", run)
            self._start(run)
            return run

    def _start(self, run):
        if getattr(self, "_shutting_down", False):
            return
        with self.lock:
            existing = self.workers.get(run["id"])
            if existing is not None and existing.is_alive():
                raise Conflict("任务仍在执行或收尾中，请稍后重试")
            global_limit = self._max_global_workers()
            if len(self.workers) >= global_limit:
                run.update(status="interrupted", error=f"网关并发任务上限为 {global_limit}，请稍后继续")
                self.store.save("run", run)
                return
            if run.get("status") == "queued":
                run["status"] = "running"
            run["workerEpoch"] = int(run.get("workerEpoch") or 0) + 1
            run = self.store.save("run", run)
            stop = threading.Event()
            self.stops[run["id"]] = stop
            worker = threading.Thread(target=self._worker, args=(run["id"], stop), daemon=True, name="collaboration-" + run["id"][:8])
            self.workers[run["id"]] = worker
            self._worker_rooms[run["id"]] = str(run.get("roomId") or "")
            worker.start()

    def shutdown(self, timeout: float = 2.5) -> None:
        """优雅停机：先置位停止信号并等待在途 worker 收口，避免底层 chat 先被强杀导致误标 failed。"""
        collaboration_supernova.shutdown_supernova(self)
        with self.lock:
            self._shutting_down = True
            for tm in list(getattr(self, "_resume_timers", ())):
                try:
                    tm.cancel()
                except Exception:
                    pass
            for tr in list(self.trackers.values()):
                try:
                    tr.cancel()
                except Exception:
                    pass
            for stop in list(self.stops.values()):
                try:
                    stop.set()
                except Exception:
                    pass
            active_items = [(rid, w) for rid, w in self.workers.items() if w is not None and w.is_alive()]

        deadline = time.monotonic() + max(0.2, float(timeout or 2.5))
        for _rid, worker in active_items:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                worker.join(timeout=rem)
            except Exception:
                pass

        with self.lock:
            for rid, worker in list(self.workers.items()):
                if worker is None or not worker.is_alive():
                    continue
                cur = self.store.get("run", rid)
                if cur and cur.get("status") in ("queued", "running"):
                    cur.update(
                        status="interrupted",
                        errorKind="gateway_restart",
                        interruptedByRestart=True,
                        pendingApproval=None,
                        error="网关正在重启，启动完成后将自动从断点恢复（或点击继续）",
                    )
                    self.store.save("run", cur)
        live_st = getattr(self, "live_state", None)
        if live_st is not None:
            try:
                live_st.flush(timeout=1.0)
            except Exception:
                pass
        try:
            from . import collaboration_graph
            collaboration_graph.close_checkpoint_pool()
        except Exception:
            pass

    def _check(self, run, stop, started):
        tr = self.trackers.get(run.get("id"))
        if tr is not None:
            if tr.check(run) == "pause":
                raise PauseRun()
            return
        if run["activeSeconds"] + time.monotonic() - started >= run["room"]["timeoutSec"]:
            run["errorKind"] = "context_timeout" if run.get("contextAttachments") else "timeout"
            raise ValueError("任务总执行时间预算耗尽；可点击「续租并继续」追加时间预算后恢复")
        if stop.is_set():
            raise PauseRun()

    def _save(self, run):
        with self.lock:
            current = self.store.get("run", run["id"])
            if current and current["status"] == "cancelled":
                raise PauseRun()
            if current and run.get("workerEpoch") and int(current.get("workerEpoch") or 0) > int(run.get("workerEpoch") or 0):
                raise PauseRun()
            sync_lease_fields(current, run)
            sync_compaction_fields(current, run)
            return self.store.save("run", run)

def manager(board):
    with board.lock:
        value = getattr(board, "collaboration", None)
        if value is None:
            value = Collaboration(board)
            board.collaboration = value
        return value


def shutdown_manager(board, timeout: float = 2.5) -> None:
    value = getattr(board, "collaboration", None)
    if value is not None and hasattr(value, "shutdown"):
        value.shutdown(timeout=timeout)
