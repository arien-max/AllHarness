"""LangGraph StateGraph + SqliteSaver orchestration kernel for Multi-Agent Collaboration."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, TypedDict
import warnings

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import END, START, StateGraph

from . import collaboration_tools
from .collaboration_compaction import build_worker_memory_blocks
from .collaboration_context import build_repair_context_block
from .collaboration_guard import (
    build_clarify_routing_rules,
    build_isolated_room_instructions,
    build_recency_goal_reminder,
    build_review_focus_block,
    build_scope_anchor_block,
    classify_error_meta,
    classify_task_intent,
    is_fast_track_eligible,
    is_repair_stagnant,
    should_run_quant_pre_gate,
    should_run_web_research,
)
from .collaboration_lease import LeaseTracker, finalize_pause_run
from .collaboration_memory import build_ledger_prompt_block, extract_structured_highlights
from .collaboration_parallel import get_cached_projects_prompt, run_parallel_consults, run_parallel_repairs
from .collaboration_store import _clean_preview_text
from .session_discovery import _redact_secrets

logger = logging.getLogger(__name__)
GRAPH_ENGINE_NAME = "langgraph-v2"


class CollabGraphState(TypedDict, total=False):
    """Serializable LangGraph state persisted by SqliteSaver at every node boundary."""

    run_id: str
    room_id: str
    phase: str
    route_action: str
    next_step: str
    repair_round: int
    max_repairs: int
    prev_review_findings: list[str]
    review_verdict: str
    is_review_mode: bool
    reviewer_mentioned: bool
    done: bool
    terminal_status: str
    worker_epoch: int
    base: str
    ctx_full: str
    ctx_digest: str
    ctx_ver: int
    team_roster_brief: str
    bound_project: dict[str, Any] | None
    quant_gate: dict[str, Any] | None
    node_history: list[dict[str, Any]]


def _checkpoint_db_path(service: Any) -> Path:
    storage = getattr(getattr(service, "store", None), "storage", None)
    for attr in ("db_path", "path"):
        raw = getattr(storage, attr, None)
        if raw:
            p = Path(str(raw))
            if p.parent.exists():
                return p.parent / "collab_checkpoints.db"
    board_dir = getattr(getattr(service, "board", None), "dir", None)
    if board_dir:
        p = Path(str(board_dir))
        p.mkdir(parents=True, exist_ok=True)
        return p / "collab_checkpoints.db"
    repo_root = Path(str(getattr(getattr(service, "board", None), "repo_root", ".") or "."))
    target = repo_root / "var" / "board"
    target.mkdir(parents=True, exist_ok=True)
    return target / "collab_checkpoints.db"


def _count_checkpoints(conn: sqlite3.Connection, thread_id: str) -> int:
    try:
        row = conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (str(thread_id),)).fetchone()
        return int(row[0] or 0) if row else 0
    except sqlite3.Error:
        return 0


def _prune_old_checkpoints(
    conn: sqlite3.Connection,
    keep_threads: int = 120,
    protected_threads: set[str] | None = None,
) -> None:
    try:
        rows = conn.execute(
            "SELECT thread_id, MAX(checkpoint_id) AS last_cp FROM checkpoints GROUP BY thread_id ORDER BY last_cp DESC"
        ).fetchall()
        if len(rows) <= keep_threads + 20:
            return
        protected = protected_threads or set()
        stale = [str(r[0]) for r in rows[keep_threads:] if r[0] and str(r[0]) not in protected]
        if not stale:
            return
        placeholders = ",".join("?" for _ in stale)
        with conn:
            for tbl in ("checkpoints", "writes"):
                try:
                    conn.execute(f"DELETE FROM {tbl} WHERE thread_id IN ({placeholders})", tuple(stale))
                except sqlite3.Error:
                    pass
    except sqlite3.Error:
        pass


_CP_POOL_LOCK = threading.Lock()
_CP_POOL: dict[str, dict[str, Any]] = {}


def close_checkpoint_pool(db_path: Path | str | None = None) -> None:
    """关闭共享 Checkpointer SQLite 连接池（网关停机与测试清理时释放文件句柄）。"""
    with _CP_POOL_LOCK:
        keys = [str(Path(str(db_path)).resolve())] if db_path else list(_CP_POOL.keys())
        for k in keys:
            entry = _CP_POOL.pop(k, None)
            if not entry:
                continue
            lk = entry.get("lock")
            conn = entry.get("conn")
            try:
                if lk is not None:
                    with lk:
                        if conn is not None:
                            try:
                                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                            except Exception:
                                pass
                            conn.close()
                elif conn is not None:
                    conn.close()
            except Exception:
                pass


@contextmanager
def _open_sqlite_saver(db_path: Path, protected_threads: set[str] | None = None):
    import tempfile

    resolved = Path(db_path).resolve()
    key = str(resolved)
    in_temp = False
    try:
        tmp_root = Path(tempfile.gettempdir()).resolve()
        in_temp = str(resolved).lower().startswith(str(tmp_root).lower())
    except Exception:
        in_temp = False
    with _CP_POOL_LOCK:
        entry = _CP_POOL.get(key)
        if entry is None:
            conn = sqlite3.connect(str(db_path), check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            entry = {
                "conn": conn,
                "lock": threading.RLock(),
                "uses": 0,
                "last_prune": 0.0,
            }
            if not in_temp:
                _CP_POOL[key] = entry
    try:
        with entry["lock"]:
            conn = entry["conn"]
            entry["uses"] = int(entry.get("uses") or 0) + 1
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                yield SqliteSaver(conn), conn
            now_t = time.monotonic()
            if entry["uses"] % 20 == 0 or (now_t - float(entry.get("last_prune") or 0.0)) >= 300.0:
                _prune_old_checkpoints(conn, protected_threads=protected_threads)
                try:
                    conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except Exception:
                    pass
                entry["last_prune"] = now_t
    finally:
        if in_temp:
            try:
                entry["conn"].execute("PRAGMA wal_checkpoint(PASSIVE)")
            except Exception:
                pass
            try:
                entry["conn"].close()
            except Exception:
                pass


def _emit_event(service: Any, room_id: str, run_id: str, kind: str, **kwargs: Any) -> None:
    ev_log = getattr(service, "event_log", None)
    if ev_log is not None:
        try:
            ev_log.append(room_id, run_id, kind, **kwargs)
        except Exception as exc:
            logger.warning("collab event emit failed (%s/%s): %s", run_id, kind, exc)


def run_collaboration_graph(service: Any, run_id: str, stop: Any) -> None:
    """Execute one collaboration run through a 7-node LangGraph StateGraph with SqliteSaver."""
    from . import collaboration as _collab_mod
    from . import collaboration_exec as _exec_mod

    _brief = _collab_mod._brief
    _git_context_snippet = _collab_mod._git_context_snippet
    brief_results = _collab_mod.brief_results
    brief_rounds = _collab_mod.brief_rounds
    json_object = _collab_mod.json_object
    _LeaseTracker = getattr(_collab_mod, "LeaseTracker", LeaseTracker)
    PauseRun = _exec_mod.PauseRun
    MAX_CLARIFICATION_ROUNDS = _exec_mod.MAX_CLARIFICATION_ROUNDS
    MAX_REPAIR_ROUNDS = _exec_mod.MAX_REPAIR_ROUNDS
    CONSULT_BRIEF_ITEM = _exec_mod.CONSULT_BRIEF_ITEM
    RESULT_BRIEF_ITEM = _exec_mod.RESULT_BRIEF_ITEM

    started = time.monotonic()
    current_thread = threading.current_thread()
    run: dict[str, Any] | None = None
    room_id = ""
    tracker: Any = None
    rt: dict[str, Any] = {
        "run": None,
        "room": {},
        "base": "",
        "ctx_full": "",
        "ctx_digest": "",
        "ctx_ver": 1,
        "run_ctx": None,
        "team_roster_brief": "",
        "bound_project": None,
        "quant_gate": None,
    }

    def _hydrate_rt(state: CollabGraphState) -> None:
        r = rt["run"]
        if not rt["base"]:
            snap_base = str((r.get("baseSnapshot") or {}).get("base") or "") if isinstance(r, dict) else ""
            rt["base"] = str(state.get("base") or snap_base or "")
        if not rt["ctx_full"] and state.get("ctx_full"):
            rt["ctx_full"] = str(state.get("ctx_full") or "")
        if not rt["ctx_digest"] and state.get("ctx_digest"):
            rt["ctx_digest"] = str(state.get("ctx_digest") or "")
        if state.get("ctx_ver"):
            rt["ctx_ver"] = int(state.get("ctx_ver") or 1)
        if not rt["team_roster_brief"] and state.get("team_roster_brief"):
            rt["team_roster_brief"] = str(state.get("team_roster_brief") or "")
        if rt["bound_project"] is None and state.get("bound_project") is not None:
            rt["bound_project"] = state.get("bound_project")
        if rt["quant_gate"] is None and state.get("quant_gate") is not None:
            rt["quant_gate"] = state.get("quant_gate")
        if rt["run_ctx"] is None and r and (r.get("contextAttachments") or r.get("contextRefs")):
            rt["run_ctx"] = service.store.get("run_context", run_id)
            if not rt["ctx_full"] and rt["run_ctx"]:
                rt["ctx_full"] = str(rt["run_ctx"].get("bundleText") or "")
                rt["ctx_digest"] = str(rt["run_ctx"].get("digestText") or "")
                rt["ctx_ver"] = int(rt["run_ctx"].get("contextVersion") or r.get("contextVersion") or 1)
        if r and r.get("fileAttachments") and not service._run_images.get(run_id):
            try:
                _ft, img_parts = service._build_file_attachments_context(r.get("fileAttachments") or [])
                if img_parts:
                    service._run_images[run_id] = img_parts
            except Exception:
                pass

    def _run_node(state: CollabGraphState, node_name: str, fn) -> CollabGraphState:
        entered_at = time.time()
        _emit_event(service, room_id, run_id, "node.entered", step=node_name, status="running")
        hist = list(state.get("node_history") or [])
        if node_name != "prepare_context":
            _hydrate_rt(state)
        try:
            patch = fn(state) or {}
        except PauseRun:
            _emit_event(service, room_id, run_id, "node.paused", step=node_name, status="paused")
            raise
        except Exception as exc:
            finished_at = time.time()
            hist.append(
                {
                    "node": node_name,
                    "status": "failed",
                    "enteredAt": entered_at,
                    "finishedAt": finished_at,
                    "durationSec": round(max(0.0, finished_at - entered_at), 3),
                }
            )
            if rt["run"] is not None:
                rt["run"]["graphTrace"] = hist
                rt["run"]["engine"] = GRAPH_ENGINE_NAME
            _emit_event(
                service, room_id, run_id, "node.failed", step=node_name, status="failed", payload={"error": str(exc)[:240]}
            )
            raise
        finished_at = time.time()
        hist.append(
            {
                "node": node_name,
                "status": "completed",
                "enteredAt": entered_at,
                "finishedAt": finished_at,
                "durationSec": round(max(0.0, finished_at - entered_at), 3),
            }
        )
        if rt["run"] is not None:
            rt["run"]["graphTrace"] = hist
            rt["run"]["engine"] = GRAPH_ENGINE_NAME
            service._save(rt["run"])
        _emit_event(
            service,
            room_id,
            run_id,
            "node.completed",
            step=node_name,
            status="completed",
            payload={"durationSec": hist[-1]["durationSec"]},
        )
        out = dict(patch)
        out["node_history"] = hist
        return out  # type: ignore[return-value]

    def _enter_phase(r: dict[str, Any], phase_name: str, *, label: str = "", detail_text: str = "") -> None:
        now_ts = time.time()
        prev_phase = str(r.get("phase") or "")
        prev_status = str(r.get("status") or "")
        if prev_status == "queued":
            r["status"] = "running"
        r["phase"] = phase_name
        if label:
            r["phaseLabel"] = label
        r["phaseUpdatedAt"] = now_ts
        stages = r.setdefault("stageTimeline", [])
        cur_rep = int(r.get("repairRound") or 0)
        if not stages or stages[-1].get("phase") != phase_name or int(stages[-1].get("repairRound") or 0) != cur_rep:
            if stages and not stages[-1].get("endedAt"):
                stages[-1]["endedAt"] = now_ts
                stages[-1]["durationSec"] = round(max(0.0, now_ts - float(stages[-1].get("startedAt") or now_ts)), 2)
            stages.append({
                "phase": phase_name,
                "label": label or phase_name,
                "detail": detail_text[:160],
                "repairRound": cur_rep,
                "startedAt": now_ts,
            })
        elif detail_text:
            stages[-1]["detail"] = detail_text[:160]
        if phase_name == "acceptance" and stages and not stages[-1].get("endedAt"):
            stages[-1]["endedAt"] = now_ts
            stages[-1]["durationSec"] = round(max(0.0, now_ts - float(stages[-1].get("startedAt") or now_ts)), 2)
        if prev_phase != phase_name or prev_status != r.get("status") or detail_text:
            service._save(r)
            service._publish_collab_delta(
                r["roomId"],
                r["id"],
                step=phase_name,
                kind="phase",
                status=str(r.get("status") or "running"),
                extra={
                    "phase": phase_name,
                    "phaseLabel": label or str(r.get("phaseLabel") or phase_name),
                    "phaseDetail": detail_text[:160],
                    "runStatus": str(r.get("status") or "running"),
                    "repairRound": cur_rep,
                    "tasksTotal": len(r.get("tasks") or []),
                    "tasksDone": len(r.get("results") or {}),
                    "fastTrack": bool(r.get("fastTrack")),
                },
            )

    # ── Node 1: prepare_context ──────────────────────────────────────────────
    def _prepare_context(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        r["engine"] = GRAPH_ENGINE_NAME
        init_ph = str(r.get("phase") or "clarify")
        _enter_phase(r, init_ph, label="需求路由" if init_ph == "clarify" else "", detail_text="准备项目上下文与记忆召回")
        room = r["room"]
        bound_project = r.get("project")
        if bound_project is None and room.get("projectId"):
            bound_project = service._bound_project(room["projectId"])
            r["project"] = bound_project
            service._save(r)
        rt["bound_project"] = bound_project

        cur_epoch = int(r.get("compactionEpoch") or 0)
        file_atts = r.get("fileAttachments") or []
        file_ctx_text, image_parts = service._build_file_attachments_context(file_atts)
        if image_parts:
            service._run_images[run_id] = image_parts
        else:
            service._run_images.pop(run_id, None)

        snap_key = f"{cur_epoch}:{len(file_atts)}"
        base_snap = r.get("baseSnapshot")
        obj_text = str(r.get("objective") or "")
        intent = classify_task_intent(obj_text)
        if isinstance(base_snap, dict) and base_snap.get("key") == snap_key and base_snap.get("base"):
            base = str(base_snap["base"])
        else:
            is_quant_eval = intent == "strategy_eval"
            iso_instr = build_isolated_room_instructions(room["instructions"], intent)
            base = (
                build_scope_anchor_block(obj_text, is_quant_eval=is_quant_eval, intent=intent)
                + "\n用户任务：\n" + obj_text + "\n群约束：\n" + iso_instr
            )
            if bound_project:
                base += (
                    ("绑定项目：" if base.endswith("\n") else "\n绑定项目：")
                    + str(bound_project.get("label") or bound_project.get("key"))
                    + "（根目录 " + str(bound_project.get("rootPath") or "") + "）。结论与代码引用围绕该项目，路径写相对项目根目录。"
                )
                git_ctx = _git_context_snippet(bound_project)
                if git_ctx:
                    base += "\n只读仓库现状摘要：" + git_ctx
            else:
                base += "\n本群未绑定项目，默认分区讨论模式：各专家按主题分区输出完整结论，结论写入群聊供其它专家读取核验。"
            proj_prompt = get_cached_projects_prompt(
                service.board,
                obj_text,
                bound_project_key=(bound_project or {}).get("key") or "",
                max_chars=2400,
            )
            if proj_prompt:
                base += "\n\n" + proj_prompt
            if file_ctx_text:
                base += "\n\n" + file_ctx_text
            if r.get("webResearch"):
                allow_web, _skip_note = should_run_web_research(obj_text, intent, has_bound_project=bool(bound_project))
                if allow_web:
                    base += "\n\n本轮已开放按需联网工具 web_search(query=...)，仅当本地项目与知识库缺少外部公开事实时再按需调用。"
            base += build_worker_memory_blocks(service.store, room["id"], r)
            try:
                from . import kb_curator

                kb_proj = (bound_project or {}).get("key") or "_global"
                kb_block = kb_curator.render_prompt_kb_block(service.board, kb_proj, objective=obj_text, max_tokens=280)
                if kb_block:
                    base += "\n项目与用户知识库（低Token自动注入；如需详情可调 kb search/get）：\n" + kb_block
                room_tok_budget = int(room.get("tokenBudget") or 524288)
                kb_recall_budget = min(480, max(0, (room_tok_budget - 16384) // 64))
                kb_recall = (
                    kb_curator.recall_room_kb_context(
                        service.board, kb_proj, room_id=room["id"], query=obj_text, max_tokens=kb_recall_budget, limit=4,
                    )
                    if kb_recall_budget >= 120
                    else ""
                )
                if kb_recall:
                    base += "\n知识库引擎补缺召回（含本群历史压缩归档原文与关联知识卡，可供核查细节证据）：\n" + kb_recall
            except Exception:
                pass
            r["baseSnapshot"] = {"key": snap_key, "base": base}
            service._save(r)

        rt["base"] = base
        rt["team_roster_brief"] = "、".join(
            f"@{x['name']}({x['role']}:{','.join(x.get('capabilities') or [])})"
            for x in r["team"].values()
            if x.get("enabled", True) is not False
        )
        run_ctx = service.store.get("run_context", run_id) if (r.get("contextAttachments") or r.get("contextRefs")) else None
        rt["run_ctx"] = run_ctx
        rt["ctx_full"] = str((run_ctx or {}).get("bundleText") or "")
        rt["ctx_digest"] = str((run_ctx or {}).get("digestText") or "")
        rt["ctx_ver"] = int((run_ctx or {}).get("contextVersion") or r.get("contextVersion") or 1)
        mentions = r.get("mentionIds") or [r.get("mentionId") or room["leadId"]]
        reviewer_mentioned = room["reviewerId"] in mentions
        is_review_mode = r.get("reviewMode") == "review" and bool(rt["ctx_full"])
        return {
            "phase": str(r.get("phase") or "prepare"),
            "is_review_mode": is_review_mode,
            "reviewer_mentioned": reviewer_mentioned,
            "repair_round": int(r.get("repairRound") or 0),
            "max_repairs": max(int(room.get("maxRepairRounds") or MAX_REPAIR_ROUNDS), int(r.get("maxRepairRoundsOverride") or 0)),
            "ctx_ver": rt["ctx_ver"],
            "team_roster_brief": rt["team_roster_brief"],
            "bound_project": bound_project,
        }

    # ── Node 2: route_or_clarify ─────────────────────────────────────────────
    def _route_or_clarify(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        room = r["room"]
        base = rt["base"]
        ctx_full = rt["ctx_full"]
        ctx_digest = rt["ctx_digest"]
        mentions = r.get("mentionIds") or [r.get("mentionId") or room["leadId"]]
        reviewer_mentioned = bool(state.get("reviewer_mentioned"))
        is_review_mode = bool(state.get("is_review_mode"))
        bound_project = rt["bound_project"]

        if r["tasks"]:
            target_ph = "execute" if r.get("phase") not in ("repair", "synthesize") else r["phase"]
            _enter_phase(r, target_ph, label="专家执行" if target_ph == "execute" else "")
            return {"route_action": "execute", "phase": r["phase"]}

        worker_mentions = [x for x in mentions if x not in (room["leadId"], room["reviewerId"])]
        if worker_mentions:
            r["tasks"] = [
                dict(
                    id="direct" if len(worker_mentions) == 1 else "mention-" + str(i),
                    expertId=expert_id,
                    dependsOn=[],
                    instruction=r["objective"],
                    acceptance="回答用户任务并提供可核验证据与局限",
                )
                for i, expert_id in enumerate(worker_mentions, 1)
            ]
            _enter_phase(r, "execute", label="专家执行", detail_text=f"直派 {len(worker_mentions)} 位指定专家执行")
            return {"route_action": "execute", "phase": "execute"}

        if reviewer_mentioned and room["leadId"] not in mentions:
            _enter_phase(r, "review", label="独立审计", detail_text="独立审计专家直接核查")
            ledger_snap = build_ledger_prompt_block(r.get("ledger"))
            review_reply = service._call(
                r,
                room["reviewerId"],
                "direct-review",
                base
                + ("\n\n" + ctx_full if ctx_full else "")
                + (f"\n共享任务台账：\n{ledger_snap}" if ledger_snap else "")
                + "\n用户直接 @ 你（独立审计）发起提问或核查。请保持独立客观立场，不得采信未经核验的自述，结构化给出「审计结论、可核验证据与等级、风险/过拟合/逻辑漏洞、局限与待核实项」。",
                stop,
                started,
                label="独立审计直答",
            )
            r.update(status="completed", phase="acceptance", final=review_reply, error="", resumeFromCheckpoint=False)
            service._save(r)
            service._schedule_memory_distill(r["roomId"], run=r)
            return {"route_action": "end", "done": True, "terminal_status": "completed", "phase": "acceptance"}

        workers_roster = [
            {"id": x["id"], "name": x["name"], "capabilities": x["capabilities"], "backend": x["backend"], "model": x.get("model") or ""}
            for x in r["team"].values()
            if x["role"] == "worker"
        ]
        managed_roles = [{"name": x["name"], "role": x["role"]} for x in r["team"].values() if x["role"] != "worker"]
        rounds = r.setdefault("clarification", {}).setdefault("rounds", [])
        for round_no, item in enumerate(rounds, 1):
            if not item.get("answer"):
                continue
            consulted = [x for x in item.get("mentionIds", []) if x != room["leadId"]]
            outputs = item.setdefault("consultations", {})
            pending_consults = [(idx_c, eid) for idx_c, eid in enumerate(consulted, 1) if eid not in outputs]
            if len(pending_consults) > 1 and all(
                r["team"][eid]["backend"] == "api"
                or collaboration_tools.resolve_effective_policy(r["team"][eid], room).get("autoApprove")
                for _, eid in pending_consults
            ):
                run_parallel_consults(
                    service, r, round_no, item, pending_consults, base, ctx_full, stop, started,
                    brief_fn=_brief, brief_limit=CONSULT_BRIEF_ITEM,
                )
            else:
                for index, expert_id in pending_consults:
                    output = service._call(
                        r,
                        expert_id,
                        f"clarify-consult:{round_no}:{index}",
                        base
                        + ("\n\n" + ctx_full if ctx_full else "")
                        + "\n群主澄清问题：" + item["question"]
                        + "\n用户补充：" + item["answer"]
                        + "\n已有咨询结果（待核验）：" + json.dumps({k: _brief(v, CONSULT_BRIEF_ITEM) for k, v in outputs.items()}, ensure_ascii=False)
                        + "\n你只负责补充本专业的可核查事实、假设和局限，不决定任务派发、不代替独立审计。",
                        stop,
                        started,
                        label=f"第{round_no}轮专家咨询",
                    )
                    outputs[expert_id] = output
                    service._save(r)

        base_with_rounds = base + "\n澄清与专家咨询记录（已按上下文预算压缩，完整输出见群聊；未经验证）：" + json.dumps(
            brief_rounds(rounds), ensure_ascii=False
        )
        rt["base"] = base_with_rounds
        round_limit_hint = (
            f"当前已进行 {len(rounds)}/{MAX_CLARIFICATION_ROUNDS} 轮澄清，已达上限，禁止再返回 action=ask，必须基于现有信息与显式假设直接返回 action=direct 或 action=plan！"
            if len(rounds) >= MAX_CLARIFICATION_ROUNDS
            else f"当前为第 {len(rounds) + 1}/{MAX_CLARIFICATION_ROUNDS} 轮澄清判断；若信息已足以开工或用户给出了明确目标，优先 direct 或 plan，避免反复追问。"
        )
        unbound_hint = (
            ""
            if bound_project
            else "注意：本群未绑定项目仓库，若用户提及本地仓库代码/策略且未粘贴原文，应优先在一轮内简明提示绑定项目或粘贴关键片段，或直接基于已有信息推进，不要多轮空转追问。"
        )
        single_worker_hint = (
            f"当前群聊仅有 1 位执行专家（id={workers_roster[0]['id']}，名称={workers_roster[0]['name']}）：除非存在外部异步等待（waitFor），严禁把同一专家的单次核查拆成 t1(列清单)→t2(查口径)→t3(跑脚本) 等多步串行 plan（每多拆一步都会放大上下文与中断风险）；请优先返回 action=direct 由该执行专家单步端到端完成取证、脚本实测与归因输出！所有任务的 expertId 必须填该执行专家 id，绝不能填主理人或审计者。"
            if len(workers_roster) == 1
            else ""
        )
        allowed_workers_hint = (
            "允许使用的执行专家 expertId 仅有："
            + json.dumps([{"id": w["id"], "name": w["name"]} for w in workers_roster], ensure_ascii=False)
            + "；禁止使用主理人或审计者，且 tasks 中每个 id 必须唯一、dependsOn 只能引用排在前面的任务。"
        )
        clarify_prompt = (
            base_with_rounds
            + ("\n\n" + ctx_digest if ctx_digest else "")
            + "\n可执行专家列表（expertId 只能从以下 id 中原样选取；禁止填主理人/审计者）：" + json.dumps(workers_roster, ensure_ascii=False)
            + "\n系统托管角色（严禁写入 expertId 或 tasks；主理人负责澄清与汇总，独立审计由系统在执行完成后自动触发）：" + json.dumps(managed_roles, ensure_ascii=False)
            + "\n你是群主/主理人，先做需求工程而不是盲目执行。请结合「群聊长期记忆」（勿重复追问历史已确认的约束）。"
            + (
                "注意：本轮已引入多专家评审上下文（你仅看到索引摘要，完整原文将直供执行专家与独立审计），禁止返回 action=reply 单人直接回复！请优先 action=plan（由执行专家按互补维度并行评审）或 action=direct，随后由独立审计出结论。"
                if is_review_mode
                else ""
            )
            + round_limit_hint
            + unbound_hint
            + single_worker_hint
            + "判断规则："
            + build_clarify_routing_rules(room["maxTasks"])
        )
        _enter_phase(r, "clarify", label="需求路由", detail_text="主理人分析目标并规划执行路径")
        decision = service._validated_call(
            r,
            room["leadId"],
            "clarify:" + str(len(rounds) + 1),
            clarify_prompt,
            stop,
            started,
            validator=lambda out: service._clarification_decision(r, out),
            retry_hint=allowed_workers_hint,
            visible=False,
            label="需求澄清判断",
        )
        if decision.get("ledger"):
            r["ledger"] = decision["ledger"]
        if decision["action"] == "reply":
            clarify_call = r["calls"].get(f"clarify:{len(rounds) + 1}:retry") or r["calls"].get(f"clarify:{len(rounds) + 1}") or {}
            saved_rep = service.store.message(
                r["roomId"], room["leadId"], decision["reply"], runId=r["id"],
                step="lead-reply", durationSec=clarify_call.get("durationSec"),
                usage=clarify_call.get("usage"), model=clarify_call.get("model") or "",
            )
            service._publish_collab_delta(
                r["roomId"], r["id"], expert_id=room["leadId"],
                expert_name=r["team"][room["leadId"]]["name"], step="lead-reply",
                kind="message", status="complete",
                extra={"seq": int(saved_rep.get("seq") or 0), "sender": room["leadId"], "preview": _clean_preview_text(decision["reply"]), "unreadCandidate": True, "runStatus": "completed"},
            )
            final_reply = decision["reply"]
            if reviewer_mentioned:
                review_note = service._call(
                    r,
                    room["reviewerId"],
                    "direct-review",
                    base_with_rounds
                    + ("\n\n" + ctx_digest if ctx_digest else "")
                    + "\n群主已先给出回复：" + _brief(decision["reply"], RESULT_BRIEF_ITEM)
                    + "\n用户本轮同时 @ 了你（独立审计）。请从独立审计视角补充核查结论、潜在盲区与可核验证据。",
                    stop,
                    started,
                    label="独立审计补充",
                )
                final_reply = final_reply + "\n\n---\n**独立审计补充**：\n" + review_note
            r.update(status="completed", phase="acceptance", final=final_reply, error="", resumeFromCheckpoint=False)
            service._save(r)
            service._schedule_memory_distill(r["roomId"], run=r)
            return {"route_action": "end", "done": True, "terminal_status": "completed", "phase": "acceptance"}

        if decision["action"] == "ask":
            clarify_call = r["calls"].get(f"clarify:{len(rounds) + 1}:retry") or r["calls"].get(f"clarify:{len(rounds) + 1}") or {}
            item = dict(question=decision["question"], options=decision["options"], reason=decision.get("reason") or "", answer="", requestId="", askedAt=time.time())
            rounds.append(item)
            r.update(status="awaiting_user", phase="clarify", resumeFromCheckpoint=False)
            service._save(r)
            q_text = service._question_message(decision)
            saved_ask = service.store.message(
                r["roomId"], room["leadId"], q_text, runId=r["id"],
                step="clarify", options=decision["options"], durationSec=clarify_call.get("durationSec"),
                model=clarify_call.get("model") or "",
            )
            service._publish_collab_delta(
                r["roomId"], r["id"], expert_id=room["leadId"],
                expert_name=r["team"][room["leadId"]]["name"], step="clarify",
                kind="message", status="complete",
                extra={"seq": int(saved_ask.get("seq") or 0), "sender": room["leadId"], "preview": _clean_preview_text(q_text), "unreadCandidate": True, "runStatus": "awaiting_user"},
            )
            return {"route_action": "end", "done": True, "terminal_status": "awaiting_user", "phase": "clarify"}

        if decision["action"] == "direct":
            r["fastTrack"] = bool(decision.get("fastTrack")) and (not is_review_mode) and (not reviewer_mentioned)
            direct_task = dict(id="direct", expertId=decision["expertId"], dependsOn=[], instruction=decision["instruction"], acceptance=decision["acceptance"])
            if decision.get("verifyCommand"):
                direct_task["verifyCommand"] = decision["verifyCommand"]
            if decision.get("allowedPaths"):
                direct_task["allowedPaths"] = list(decision["allowedPaths"])
            r["tasks"] = [direct_task]
            target_name = r["team"][decision["expertId"]]["name"]
            d_txt = f"@{target_name} 请处理：{decision['instruction'][:240]}"
            saved_disp = service.store.message(r["roomId"], room["leadId"], d_txt, runId=r["id"], step="dispatch", mentionIds=[decision["expertId"]])
            service._publish_collab_delta(
                r["roomId"], r["id"], expert_id=room["leadId"],
                expert_name=r["team"][room["leadId"]]["name"], step="dispatch",
                kind="message", status="complete",
                extra={"seq": int(saved_disp.get("seq") or 0), "sender": room["leadId"], "preview": _clean_preview_text(d_txt), "unreadCandidate": True},
            )
        else:
            r["tasks"] = decision["tasks"]
            assigned_ids = list(dict.fromkeys(t["expertId"] for t in decision["tasks"]))
            task_lines = "；".join(f"@{r['team'][t['expertId']]['name']}({t['id']})" for t in decision["tasks"])
            p_txt = f"已拆解 {len(decision['tasks'])} 项任务，请以下成员协同执行：{task_lines}"
            saved_plan = service.store.message(r["roomId"], room["leadId"], p_txt, runId=r["id"], step="plan", mentionIds=assigned_ids)
            service._publish_collab_delta(
                r["roomId"], r["id"], expert_id=room["leadId"],
                expert_name=r["team"][room["leadId"]]["name"], step="plan",
                kind="message", status="complete",
                extra={"seq": int(saved_plan.get("seq") or 0), "sender": room["leadId"], "preview": _clean_preview_text(p_txt), "unreadCandidate": True},
            )
        _enter_phase(r, "execute", label="专家执行", detail_text=f"协同执行 {len(r.get('tasks') or [])} 项任务")
        return {"route_action": "execute", "phase": "execute"}

    # ── Node 3: execute_tasks ────────────────────────────────────────────────
    def _execute_tasks(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        if r.get("phase") not in ("repair", "synthesize"):
            _enter_phase(r, "execute", label="专家执行", detail_text=f"正在推进 {len(r.get('tasks') or [])} 项子任务")
        service._execute_task_dag(r, rt["base"], rt["ctx_full"], rt["team_roster_brief"], stop, started)
        obj_str = str(r.get("objective") or "")
        run_intent = classify_task_intent(obj_str)
        if (
            r.get("fastTrack")
            and len(r.get("tasks") or []) == 1
            and not state.get("is_review_mode")
            and not state.get("reviewer_mentioned")
        ):
            direct_tid = str(r["tasks"][0]["id"])
            direct_out = str((r.get("results") or {}).get(direct_tid) or "").strip()
            if is_fast_track_eligible(obj_str, direct_out, run_intent):
                r.update(status="completed", phase="acceptance", final=direct_out, error="", resumeFromCheckpoint=False)
                service._save(r)
                try:
                    from . import collaboration_hermes
                    collaboration_hermes.index_completed_run(service.board, r)
                except Exception:
                    pass
                service._schedule_memory_distill(r["roomId"], run=r)
                service._publish_collab_delta(r["roomId"], r["id"], step="acceptance", kind="message", status="complete")
                return {"next_step": "end", "done": True, "terminal_status": "completed", "phase": "acceptance"}
        try:
            from . import collaboration_hermes
            if collaboration_hermes.extract_and_apply_dynamic_replan(service, r, worker_outputs=r.get("results")):
                return {"next_step": "replan", "phase": "execute"}
        except Exception:
            pass
        if r.get("phase") == "repair":
            return {"next_step": "repair", "phase": "repair"}
        if r.get("phase") == "synthesize" and isinstance(r.get("review"), dict) and r["review"].get("verdict") == "PASS":
            return {"next_step": "synthesize", "phase": "synthesize"}
        _enter_phase(r, "review", label="独立审计", detail_text="执行完成，进入独立审计核验")
        return {"next_step": "quant_gate", "phase": "review"}

    # ── Node 4: quant_gate ───────────────────────────────────────────────────
    def _quant_gate(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        r_no = int(state.get("repair_round") or 0)
        snaps = r.setdefault("quantGateSnapshots", {})
        res_sig = hashlib.sha1(json.dumps(r.get("results") or {}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:8]
        key = f"{r_no}:{res_sig}"
        if isinstance(snaps.get(key), dict) and snaps[key]:
            rt["quant_gate"] = snaps[key]
        else:
            rep = service._run_quant_pre_gate(r)
            if rep:
                snaps[key] = rep
                service._save(r)
            rt["quant_gate"] = rep
        return {"phase": "review", "quant_gate": rt["quant_gate"]}

    # ── Node 5: independent_review ───────────────────────────────────────────
    def _independent_review(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        if not rt["base"]:
            r["resumeFromCheckpoint"] = False
            try:
                service._save(r)
            except Exception:
                pass
            raise RuntimeError("checkpoint resume missing base context")
        room = r["room"]
        round_no = int(state.get("repair_round") or 0)
        max_repairs = max(int(state.get("max_repairs") or MAX_REPAIR_ROUNDS), int(r.get("maxRepairRoundsOverride") or 0))
        if (r.get("fusedSteps") or r.get("handoffEvents")) and max_repairs < 2:
            max_repairs = 2
        prev_findings = state.get("prev_review_findings")
        quant_gate = rt["quant_gate"]
        ctx_full = rt["ctx_full"]
        ctx_ver = int(rt["ctx_ver"])
        obj_str = str(r.get("objective") or "")
        run_intent = classify_task_intent(obj_str)
        reviewer_mentioned = bool(state.get("reviewer_mentioned"))

        ledger_snap = build_ledger_prompt_block(r.get("ledger"))
        peer_summary = [
            f"@{x.get('fromName')}->@{x.get('toName')}: {x.get('question')} => {extract_structured_highlights(x.get('answer'), 200)}"
            for x in (r.get("peerExchanges") or [])[-6:]
        ]

        def _validate_review(raw_review):
            parsed = json_object(raw_review)
            if not isinstance(parsed, dict) or parsed.get("verdict") not in ("PASS", "REJECT"):
                raise ValueError("审计输出结构无效，不能放行")
            findings_raw = parsed.get("findings")
            limits_raw = parsed.get("limitations")
            if not isinstance(findings_raw, list) or not isinstance(limits_raw, list):
                raise ValueError("审计输出缺少 findings/limitations 列表")
            if not all(isinstance(x, (str, dict)) for x in findings_raw):
                raise ValueError("审计 findings 元素类型无效")
            valid_task_ids = {str(t.get("id") or "") for t in (r.get("tasks") or [])}
            aff_raw = parsed.get("affectedTaskIds")
            if isinstance(aff_raw, list):
                parsed["affectedTaskIds"] = [str(x) for x in aff_raw if str(x) in valid_task_ids]
            elif aff_raw is not None:
                parsed["affectedTaskIds"] = []
            for opt_key in ("consensus", "divergences"):
                if isinstance(parsed.get(opt_key), list):
                    parsed[opt_key] = [str(x).strip() for x in parsed[opt_key] if str(x or "").strip()][:8]
            return parsed

        quant_block = ("\n确定性量化机器预审报告（硬证据，严禁放水）：" + json.dumps(quant_gate, ensure_ascii=False)) if quant_gate else ""
        audit_focus = build_review_focus_block(run_intent, round_no=round_no)
        prev_findings_block = (
            "\n上一轮审计驳回项（本次为增量复审，仅需逐条核对以下阻断项是否已修复或已如实降级声明局限）："
            + json.dumps(prev_findings, ensure_ascii=False)
            if round_no > 0 and prev_findings
            else ""
        )
        _enter_phase(
            r,
            "review",
            label=("增量复审" if round_no else "独立审计"),
            detail_text=(f"正在复审第 {round_no} 轮定向修复结果" if round_no else "独立审计专家正在交叉核验证据"),
        )
        from .collaboration_worktree import build_review_evidence_pack
        evidence_pack_text = build_review_evidence_pack(r, max_total_chars=24000)
        review_prompt = (
            rt["base"]
            + ("\n\n" + ctx_full if ctx_full else "")
            + (f"\n注意：引用上下文已更新至 v{ctx_ver}，若部分早期产出基于旧版上下文，请核对证据一致性。" if ctx_ver > 1 else "")
            + (f"\n共享任务台账：\n{ledger_snap}" if ledger_snap else "")
            + ("\n成员互问记录：\n" + "\n".join(peer_summary) if peer_summary else "")
            + quant_block
            + prev_findings_block
            + "\n任务验收标准：" + json.dumps(r["tasks"], ensure_ascii=False)
            + "\n专家输出与实测证据（含 Worktree Diff / Ralph 实测；未经验证需核验）：\n" + evidence_pack_text
            + ("\n用户本轮特别 @ 了你（独立审计），请重点核查并回应用户的审计关注点。" if reviewer_mentioned else "")
            + f'\n独立审计，不得采信自述（对抗证伪模式）：{audit_focus}只返回JSON：{{"verdict":"PASS或REJECT","findings":["[阻断]/[建议] 具体证据与缺口"],"limitations":["限制"],"affectedTaskIds":["可选:需定向返工的任务ID"],"consensus":["可选:专家共识要点"],"divergences":["可选:关键分歧"]}}。'
            + "仅对实质性证据缺口、逻辑/数学漏洞或硬性风险返回 REJECT（若仅有 [建议] 优化项而无 [阻断] 项，必须返回 PASS 以免引发无意义返工消耗）；findings 必须可执行、能指导精准返工。"
            + build_recency_goal_reminder(obj_str, run_intent)
        )
        r_key = "review" if round_no == 0 else "review:" + str(round_no)
        report = service._validated_call(
            r, room["reviewerId"], r_key, review_prompt, stop, started,
            validator=_validate_review,
            retry_hint='只允许返回 JSON：{"verdict":"PASS或REJECT","findings":[...],"limitations":[...],"affectedTaskIds":[...]}。',
            visible=False, label=("复审" if round_no else "独立审计"),
        )
        raw_f_list = [str(x).strip() for x in (report.get("findings") or []) if str(x or "").strip()]
        if (
            report.get("verdict") == "REJECT"
            and raw_f_list
            and all(x.startswith(("[建议]", "[提示]", "[非阻断]", "建议：", "建议:")) for x in raw_f_list)
            and not any("[阻断" in x for x in raw_f_list)
        ):
            report["verdict"] = "PASS"
        if quant_gate and not quant_gate.get("passed") and bool(room.get("enforceQuantGate")) and should_run_quant_pre_gate(r):
            gate_findings = [
                f"[阻断·量化门禁] {b.get('detail') or b.get('rule')}"
                for b in (quant_gate.get("blockers") or [])[:5]
            ]
            report["verdict"] = "REJECT"
            report["findings"] = gate_findings + [f for f in (report.get("findings") or []) if f not in gate_findings]
        # 确定性工程硬门禁：Ralph 实测失败 / allowedPaths 越界 / 高危反作弊删改测试，均不可被 LLM 审计放水
        hard_blockers: list[str] = []
        hard_affected: list[str] = []
        for v_tid, v_res in (r.get("verifyResults") or {}).items():
            if isinstance(v_res, dict) and not v_res.get("ok") and not v_res.get("blocked"):
                hard_blockers.append(
                    f"[阻断·实测验证失败] 任务 {v_tid} 命令 `{v_res.get('command') or ''}` 退出码 {v_res.get('exitCode')}"
                )
                if str(v_tid) not in hard_affected:
                    hard_affected.append(str(v_tid))
        for l_tid, l_info in (r.get("laneWorktrees") or {}).items():
            if not isinstance(l_info, dict):
                continue
            viols = l_info.get("scopeViolations") or []
            if viols:
                hard_blockers.append(
                    f"[阻断·路径越界] 任务 {l_tid} 修改了 allowedPaths 之外的文件: {', '.join(str(x) for x in viols[:6])}"
                )
                if str(l_tid) not in hard_affected:
                    hard_affected.append(str(l_tid))
            for ac in (l_info.get("antiCheatFlags") or []):
                if isinstance(ac, dict) and ac.get("severity") == "high":
                    hard_blockers.append(f"[阻断·反作弊拦截] 任务 {l_tid}: {ac.get('detail') or ac.get('code')}")
                    if str(l_tid) not in hard_affected:
                        hard_affected.append(str(l_tid))
        if hard_blockers:
            report["verdict"] = "REJECT"
            report["findings"] = hard_blockers + [f for f in (report.get("findings") or []) if f not in hard_blockers]
            valid_tids = {str(t.get("id") or "") for t in (r.get("tasks") or [])}
            cur_aff = list(report.get("affectedTaskIds") or [])
            for h_tid in hard_affected:
                if h_tid in valid_tids and h_tid not in cur_aff:
                    cur_aff.append(h_tid)
            if cur_aff:
                report["affectedTaskIds"] = cur_aff
        r["review"] = report
        r["phase"] = "review"
        service._save(r)

        if report["verdict"] == "PASS":
            service.store.message(r["roomId"], "system", "独立审计通过，进入汇总交付。", runId=r["id"], step="review")
            return {"review_verdict": "PASS", "phase": "synthesize"}

        try:
            from . import collaboration_hermes
            if collaboration_hermes.extract_and_apply_dynamic_replan(service, r, review_report=report):
                return {"review_verdict": "REPLAN", "phase": "execute"}
        except Exception:
            pass

        stagnant = is_repair_stagnant(prev_findings, report.get("findings"))
        if round_no >= max_repairs or stagnant:
            msg_rej = (
                "独立审计连续两轮阻断项无收敛，已停止自动返工；可点击「定向补齐继续」或「补提示继续」保留已有产出补足缺口"
                if stagnant
                else "独立审计在自动返工后仍未通过；可点击「定向补齐继续」或「补提示继续」保留已有产出补足缺口"
            )
            r.update(status="rejected", phase="review", error=msg_rej, resumeFromCheckpoint=False)
            service._save(r)
            service.store.message(r["roomId"], "system", r["error"], runId=r["id"], step="review")
            service._schedule_memory_distill(r["roomId"])
            return {"review_verdict": "REJECT_FINAL", "done": True, "terminal_status": "rejected", "phase": "review"}

        return {
            "review_verdict": "REPAIR",
            "prev_review_findings": list(report.get("findings") or []),
            "repair_round": round_no + 1,
            "phase": "repair",
        }

    # ── Node 6: repair_tasks ─────────────────────────────────────────────────
    def _repair_tasks(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        room = r["room"]
        round_no = max(1, int(state.get("repair_round") or r.get("repairRound") or 1))
        report = r.get("review") or {}
        r["repairRound"] = round_no
        _enter_phase(r, "repair", label=f"定向返工 #{round_no}", detail_text=f"按审计驳回项执行第 {round_no} 轮定向修复")

        marker = "repair-notice:" + str(round_no)
        notices = r.setdefault("repairNotices", [])
        if marker not in notices:
            service.store.message(r["roomId"], "system", "独立审计驳回，进入第 " + str(round_no) + " 轮定向返工。", runId=r["id"], step="repair")
            notices.append(marker)

        findings = json.dumps(report.get("findings") or [], ensure_ascii=False)
        affected = set(str(x) for x in (report.get("affectedTaskIds") or []) if x)
        repair_tasks = [t for t in r["tasks"] if t["id"] in affected] if affected else []
        if not repair_tasks:
            repair_tasks = r["tasks"]
        repair_ctx = build_repair_context_block(rt["run_ctx"], report.get("findings"))
        base_snaps = r.setdefault("repairBaseOutputs", {})
        r_key = str(round_no)
        if not isinstance(base_snaps.get(r_key), dict):
            base_snaps[r_key] = {t["id"]: str(r["results"].get(t["id"]) or "") for t in repair_tasks}
            service._save(r)
        prev_outputs = base_snaps[r_key]

        pending_repair_tasks = []
        for t_item in repair_tasks:
            c_key = f"repair:{round_no}:{t_item['id']}"
            done_call = (r.get("calls") or {}).get(c_key)
            if done_call and done_call.get("completedAt") and str(done_call.get("output") or ""):
                r["results"][t_item["id"]] = str(done_call["output"])
            else:
                pending_repair_tasks.append(t_item)

        if pending_repair_tasks:
            def _repair_prompt(t_item):
                return (
                    rt["base"]
                    + ("\n\n" + repair_ctx if repair_ctx else "")
                    + "\n原任务：" + json.dumps(t_item, ensure_ascii=False)
                    + "\n上一版输出：" + _brief(prev_outputs.get(t_item["id"]) or "", RESULT_BRIEF_ITEM)
                    + "\n独立审计驳回点：" + findings
                    + "\n定向返工：逐条补足可核验证据或修正结论；无法补足的明确列入未完成项，禁止辩解或伪造证据。"
                )

            by_expert: dict[str, list[dict]] = {}
            for t_item in pending_repair_tasks:
                by_expert.setdefault(t_item["expertId"], []).append(t_item)

            if len(by_expert) > 1 and all(
                r["team"][eid]["backend"] == "api"
                or collaboration_tools.resolve_effective_policy(r["team"][eid], room).get("autoApprove")
                for eid in by_expert
            ):
                run_parallel_repairs(service, r, round_no, by_expert, _repair_prompt, stop, started)
            else:
                for task in pending_repair_tasks:
                    output = service._call(
                        r, task["expertId"], f"repair:{round_no}:{task['id']}",
                        _repair_prompt(task), stop, started, label=f"定向返工 第{round_no}轮 {task['id']}",
                    )
                    r["results"][task["id"]] = output
                    service._save(r)

        for task in pending_repair_tasks:
            tid_rep = str(task.get("id") or "")
            if str(task.get("verifyCommand") or "").strip():
                from . import collaboration_horizon
                from .collaboration_worktree import resolve_task_workspace
                lane_w = resolve_task_workspace(service, r, f"repair:{round_no}:{tid_rep}")
                lane_cwd = str((lane_w or {}).get("worktreePath") or "")
                vres = collaboration_horizon.run_task_verify_command(
                    service.board, r, task, stop, cwd_override=lane_cwd
                )
                if vres:
                    r.setdefault("verifyResults", {})[tid_rep] = vres
                    service.store.message(
                        r["roomId"], "system",
                        f"Ralph 返工复测（{tid_rep}）：{'PASS' if vres.get('ok') else 'FAIL'} · `{vres.get('command')}` ({vres.get('durationSec')}s)",
                        runId=r["id"], agentId=task.get("expertId"), step="verify",
                    )
            if hasattr(service, "_finalize_task_workspace"):
                try:
                    service._finalize_task_workspace(r, task)
                except Exception:
                    pass

        r["phase"] = "review"
        service._save(r)
        return {"phase": "review"}

    # ── Node 7: synthesize ───────────────────────────────────────────────────
    def _synthesize(state: CollabGraphState) -> CollabGraphState:
        r = rt["run"]
        room = r["room"]
        ctx_digest = rt["ctx_digest"]
        _enter_phase(r, "synthesize", label="汇总收口", detail_text="主理人融合多方证据生成终局结论")

        ledger_snap = build_ledger_prompt_block(r.get("ledger"))
        peer_summary = [
            f"@{x.get('fromName')}->@{x.get('toName')}: {x.get('question')} => {extract_structured_highlights(x.get('answer'), 200)}"
            for x in (r.get("peerExchanges") or [])[-6:]
        ]
        final = service._call(
            r,
            room["leadId"],
            "synthesize",
            rt["base"]
            + (
                "\n\n" + ctx_digest
                + "\n注意：你本轮看到的是引用上下文的摘要索引，完整原文已由执行专家与独立审计核验；不得基于摘要直接声称已亲自验证原文，细节证据须注明来源专家或审计发现。"
                if ctx_digest
                else ""
            )
            + (f"\n共享任务台账：\n{ledger_snap}" if ledger_snap else "")
            + ("\n成员互问结论：\n" + "\n".join(peer_summary) if peer_summary else "")
            + "\n结果：" + json.dumps(brief_results(r["results"]), ensure_ascii=False)
            + "\n审计：" + json.dumps(r["review"], ensure_ascii=False)
            + "\n汇总交付：【收口零工具效率约束：所有取证与独立审计均已完成，当前阶段严禁再次调用任何检索/Shell/MCP工具重查！】请作为主理人一次性输出高密度、可直接决策落地的结构化终局总结（严禁复述过程流水账或发起无意义的重复派单）："
            + "\n1) **核心结论与裁定**（直接给出明确结论与关键指标/定稿方案）；"
            + "\n2) **已验证证据与等级（A/B/C）**（融合各专家互补视角、成员互问结论与知识库召回依据，注明来源）；"
            + "\n3) **关键决策与排除路径**（明确采纳方案及否决原因）；"
            + "\n4) **独立审计核验与剩余风险**（列出局限、未验证假设、量化/工程边界条件；模型审计不代表真实测试通过或生产可用）；"
            + "\n5) **下一步动作与收口声明**（给出可执行下一步；若本轮已闭环，明确说明已收口等待用户最终验收）。",
            stop,
            started,
            label="汇总交付",
        )
        r.update(status="awaiting_acceptance", phase="acceptance", final=final, error="", resumeFromCheckpoint=False)
        service._save(r)
        try:
            from . import collaboration_hermes
            collaboration_hermes.index_completed_run(service.board, r)
        except Exception:
            pass
        try:
            from . import collaboration_supernova
            collaboration_supernova.on_run_completed(service, r)
        except Exception:
            pass
        service._schedule_memory_distill(r["roomId"], run=r)
        service._publish_collab_delta(r["roomId"], r["id"], step="acceptance", kind="message", status="complete")
        return {"done": True, "terminal_status": "awaiting_acceptance", "phase": "acceptance"}

    # ── Build & Compile LangGraph StateGraph ─────────────────────────────────
    builder = StateGraph(CollabGraphState)
    builder.add_node("prepare_context", lambda st: _run_node(st, "prepare_context", _prepare_context))
    builder.add_node("route_or_clarify", lambda st: _run_node(st, "route_or_clarify", _route_or_clarify))
    builder.add_node("execute_tasks", lambda st: _run_node(st, "execute_tasks", _execute_tasks))
    builder.add_node("quant_gate", lambda st: _run_node(st, "quant_gate", _quant_gate))
    builder.add_node("independent_review", lambda st: _run_node(st, "independent_review", _independent_review))
    builder.add_node("repair_tasks", lambda st: _run_node(st, "repair_tasks", _repair_tasks))
    builder.add_node("synthesize", lambda st: _run_node(st, "synthesize", _synthesize))

    builder.add_edge(START, "prepare_context")
    builder.add_edge("prepare_context", "route_or_clarify")
    builder.add_conditional_edges(
        "route_or_clarify",
        lambda st: "end" if st.get("route_action") == "end" else "execute_tasks",
        {"end": END, "execute_tasks": "execute_tasks"},
    )
    builder.add_conditional_edges(
        "execute_tasks",
        lambda st: str(st.get("next_step") or "quant_gate"),
        {"end": END, "replan": "execute_tasks", "repair": "repair_tasks", "synthesize": "synthesize", "quant_gate": "quant_gate"},
    )
    builder.add_edge("quant_gate", "independent_review")
    builder.add_conditional_edges(
        "independent_review",
        lambda st: (
            "synthesize" if st.get("review_verdict") == "PASS"
            else ("execute_tasks" if st.get("review_verdict") == "REPLAN"
                  else ("repair_tasks" if st.get("review_verdict") == "REPAIR" else "end"))
        ),
        {"synthesize": "synthesize", "execute_tasks": "execute_tasks", "repair_tasks": "repair_tasks", "end": END},
    )
    builder.add_edge("repair_tasks", "quant_gate")
    builder.add_edge("synthesize", END)

    try:
        run = service.store.get("run", run_id)
        if not run:
            return
        room_id = str(run.get("roomId") or "")
        rt["run"] = run
        rt["room"] = run.get("room") or {}
        tracker = _LeaseTracker(service, run, stop, started)
        service.trackers[run_id] = tracker
        tracker.start()

        db_path = _checkpoint_db_path(service)
        _emit_event(service, room_id, run_id, "run.started", step="prepare_context", status="running", payload={"engine": GRAPH_ENGINE_NAME})

        protected_cp: set[str] = {run_id}
        try:
            for cand in service.store.list("run", limit=200) or []:
                if cand.get("resumeFromCheckpoint") or cand.get("status") in ("queued", "running", "awaiting_approval", "awaiting_user", "interrupted"):
                    protected_cp.add(str(cand.get("id") or ""))
        except Exception:
            pass

        with _open_sqlite_saver(db_path, protected_threads=protected_cp) as (saver, cp_conn):
            app = builder.compile(checkpointer=saver)
            cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": 25}
            try:
                snap = app.get_state(cfg)
            except Exception:
                snap = None
            resume_attempts = int(run.get("resumeAttempts") or 0)
            can_resume_cp = bool(
                snap is not None
                and getattr(snap, "next", None)
                and bool(run.get("resumeFromCheckpoint"))
                and resume_attempts < 3
            )
            if can_resume_cp:
                run["resumeAttempts"] = resume_attempts + 1
                service._save(run)
                app.invoke(None, config=cfg)
            else:
                if resume_attempts >= 3:
                    run["resumeFromCheckpoint"] = False
                    run["resumeAttempts"] = 0
                    service._save(run)
                init_state: CollabGraphState = {
                    "run_id": run_id,
                    "room_id": room_id,
                    "phase": str(run.get("phase") or "prepare"),
                    "repair_round": int(run.get("repairRound") or 0),
                    "prev_review_findings": list((run.get("review") or {}).get("findings") or []),
                    "worker_epoch": int(run.get("workerEpoch") or 0),
                    "node_history": list(run.get("graphTrace") or []),
                }
                app.invoke(init_state, config=cfg)
            cp_count = _count_checkpoints(cp_conn, run_id)
            rt["run"]["checkpointCount"] = cp_count
            rt["run"]["engine"] = GRAPH_ENGINE_NAME
            rt["run"]["resumeFromCheckpoint"] = False
            rt["run"]["resumeAttempts"] = 0
            service._save(rt["run"])
    except PauseRun:
        if run is not None:
            run["resumeFromCheckpoint"] = True
            try:
                finalize_pause_run(service, run_id, tracker)
            except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                pass
            service._publish_collab_delta(room_id, run_id, step="pause", kind="message", status="cancelled")
    except Exception as exc:
        if getattr(service, "_shutting_down", False):
            if run is not None:
                run["resumeFromCheckpoint"] = True
                try:
                    finalize_pause_run(service, run_id, tracker)
                except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                    pass
                service._publish_collab_delta(room_id, run_id, step="pause", kind="message", status="cancelled")
            return
        if run is not None:
            raw_err = _redact_secrets(str(exc))[:800]
            fail_meta = run.pop("_lastFailureMeta", None)
            if not isinstance(fail_meta, dict):
                infl_now = run.get("inFlight") if isinstance(run.get("inFlight"), dict) else {}
                f_eid = str(infl_now.get("expertId") or "")
                f_exp = (run.get("team") or {}).get(f_eid) if isinstance(run.get("team"), dict) else None
                fail_meta = classify_error_meta(
                    raw_err,
                    step_key=str(infl_now.get("key") or run.get("phase") or ""),
                    expert_id=f_eid,
                    expert_name=str((f_exp or {}).get("name") or ""),
                    harness=str((f_exp or {}).get("harness") or ""),
                    kept_steps=len(run.get("calls") or {}),
                    pivot_attempted=bool(run.get("pivotEvents")),
                )
            run.update(
                status="failed",
                error=str(fail_meta.get("summary") or raw_err)[:800],
                errorRaw=raw_err,
                errorKind=str(run.get("errorKind") or fail_meta.get("code") or ""),
                errorMeta=fail_meta,
                pendingApproval=None,
                resumeFromCheckpoint=True,
            )
            err_seq = 0
            err_agent_id = str(fail_meta.get("expertId") or "") or None
            try:
                service._save(run)
                err_msg = service.store.message(
                    room_id, "system", run["error"],
                    runId=run_id, agentId=err_agent_id, step="error",
                    errorKind=run["errorKind"], errorMeta=fail_meta,
                )
                err_seq = int(err_msg.get("seq") or 0)
            except (PauseRun, sqlite3.ProgrammingError, sqlite3.OperationalError):
                pass
            service._publish_collab_delta(
                room_id, run_id, step="error", kind="message", status="error",
                extra={
                    "seq": err_seq, "sender": "system",
                    "agentId": err_agent_id,
                    "preview": _clean_preview_text(run["error"]),
                    "unreadCandidate": True, "runStatus": "failed",
                    "errorKind": run["errorKind"], "errorMeta": fail_meta,
                },
            )
    finally:
        if tracker is not None:
            try:
                tracker.cancel()
            except Exception:
                pass
        current: dict[str, Any] | None = None
        other_live = False
        try:
            with service.lock:
                reg_worker = service.workers.get(run_id)
                is_owner = (reg_worker is current_thread) or (reg_worker is None)
                other_live = (reg_worker is not None) and (reg_worker is not current_thread) and reg_worker.is_alive()
                try:
                    current = service.store.get("run", run_id)
                except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                    current = None
                if current and not other_live:
                    current["activeSeconds"] = float(current.get("activeSeconds") or 0.0) + (time.monotonic() - started)
                    try:
                        service.store.save("run", current)
                    except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                        pass
                if service.trackers.get(run_id) is tracker:
                    service.trackers.pop(run_id, None)
                if not other_live:
                    service.stops.pop(run_id, None)
                    service._run_images.pop(run_id, None)
                if is_owner:
                    service.workers.pop(run_id, None)
                    service._worker_rooms.pop(run_id, None)
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            other_live = False

        if not other_live:
            final_status = str((current or run or {}).get("status") or "failed")
            final_err = str((current or run or {}).get("error") or "")
            live_st = getattr(service, "live_state", None)
            if live_st is not None:
                try:
                    if hasattr(live_st, "emit_terminal"):
                        live_st.emit_terminal(room_id, run_id, final_status, error=final_err)
                    else:
                        live_st.flush(room_id=room_id, run_id=run_id, timeout=2.5)
                        live_st.clear_run(room_id, run_id)
                except Exception:
                    pass
            else:
                _emit_event(service, room_id, run_id, f"run.{final_status}", step=final_status, status=final_status)

            if current and current.get("status") in ("completed", "rejected", "failed", "cancelled", "awaiting_acceptance"):
                try:
                    service._cleanup_warm_cli_chats(run_id)
                except Exception:
                    pass
            if current and current.get("status") in (
                "awaiting_acceptance", "completed", "failed", "rejected", "cancelled", "interrupted", "awaiting_user", "awaiting_approval"
            ):
                is_true_terminal = final_status in ("completed", "failed", "rejected", "cancelled")
                try:
                    service._publish_collab_delta(
                        current.get("roomId") or room_id,
                        run_id,
                        step="settled",
                        kind="run_settled",
                        status=str(current.get("status") or ""),
                        extra={
                            "batchId": str(current.get("batchId") or ""),
                            "lane": str(current.get("lane") or "main"),
                            "phase": str(current.get("phase") or ""),
                            "hasFinal": bool(current.get("final")),
                            "error": str(current.get("error") or "")[:240],
                            "activeSeconds": round(float(current.get("activeSeconds") or 0.0), 3),
                            "terminal": is_true_terminal,
                            "suspended": not is_true_terminal,
                        },
                    )
                except Exception:
                    pass
