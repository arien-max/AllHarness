"""Autonomous Scientific Research Engine (Dual-Loop + BFTS + UCB + Human Steering).

Integrates with AllHarness Gateway Collaboration rooms while staying cleanly
decoupled from collaboration.py (respecting the 2200-line single-file budget).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .collaboration_store import Conflict
from .openai_api import stream_chat_completion
from .research_debate import (
    DEFAULT_ELO,
    apply_red_team_verdict,
    build_red_team_prompt,
    run_tournament_round,
    synthesize_meta_review,
)
from .research_guardrails import OOSVault, compute_pareto_front
from .research_sandbox import ArtifactBlackboard, ResearchSandbox
from .research_store import VALID_AUTONOMY, VALID_STEER_KIND, ResearchStore

UCB_EXPLORATION_C = 1.25
ELO_WEIGHT = 0.35
HUMAN_BOOST_WEIGHT = 1.5
MAX_STALL_BEFORE_PRUNE = 3


class _JobCancelled(Exception):
    pass


def _parse_json_obj(raw: str) -> dict[str, Any]:
    s = str(raw or "").strip()
    s = re.sub(r"<(?:think|thinking|reasoning)>[\s\S]*?</(?:think|thinking|reasoning)>", "", s, flags=re.IGNORECASE).strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        start, end = s.find("{"), s.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(s[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    raise ValueError("模型未返回合法 JSON 对象")


def compute_ucb_priority(node: dict[str, Any], total_visits: int) -> float:
    """Best-First Tree Search (BFTS) priority combining metric quality, UCB exploration, Elo, and human boost."""
    m = node.get("metrics") or {}
    sr = float(m.get("valSharpe", m.get("sharpe", 0.0)) or 0.0)
    dsr = float(m.get("dsr", 0.0) or 0.0)
    dd = abs(float(m.get("maxDrawdown", m.get("maxDD", 0.0)) or 0.0))
    if dd > 1.0:
        dd /= 100.0
    metric_norm = max(-1.0, min(3.0, sr * 0.5 + dsr * 0.8 - dd * 1.5)) if m else 0.35
    visits = max(0, int(node.get("visitCount") or 0))
    explore = UCB_EXPLORATION_C * math.sqrt(math.log(max(2, total_visits + 1)) / (visits + 1.0))
    elo_norm = (float(node.get("eloScore") or DEFAULT_ELO) - DEFAULT_ELO) / 200.0
    boost = float(node.get("userBoost") or 0.0)
    pareto_bonus = 0.45 if int(node.get("paretoRank") or 0) == 1 else 0.0
    stall_penalty = 0.6 * max(0, int(node.get("stallCount") or 0))
    return round(metric_norm + explore + ELO_WEIGHT * elo_norm + HUMAN_BOOST_WEIGHT * boost + pareto_bonus - stall_penalty, 4)


def build_prefix_cached_prompt(
    *,
    role_system: str,
    session: dict[str, Any],
    dead_ends: list[dict[str, Any]],
    artifact_cards: str,
    dynamic_task: str,
) -> tuple[str, str]:
    """Prefix-Cache-friendly layout: immutable system/spec/constraints first, dynamic slice last."""
    ds = session.get("datasetSpec") or {}
    oos = OOSVault.public_view(session.get("oosLock"))
    system_prefix = (
        f"{role_system}\n\n"
        "=== 不可变课题契约 (Prefix Cache Anchor) ===\n"
        f"课题：{session.get('title')}\n"
        f"目标：{session.get('objective')}\n"
        f"数据集切分：{json.dumps(ds, ensure_ascii=False)}\n"
        f"OOS 盲测锁：{json.dumps(oos, ensure_ascii=False)}\n"
        "科学铁律：禁止未来函数/前视偏差、禁止零滑点、禁止编造指标；一切量化结论必须基于真实沙箱实测产物指针。\n"
    )
    meta = str(session.get("metaSummary") or "").strip()
    dead_block = ""
    if dead_ends:
        dead_block = "=== 已证伪死胡同档案（禁止重复试错）===\n" + "\n".join(
            f"- {d['title']}: {d.get('deadEndReason') or d['status']}" for d in dead_ends[:8]
        ) + "\n\n"
    user_body = (
        (f"=== 跨代元反思记忆 ===\n{meta}\n\n" if meta else "")
        + dead_block
        + (f"{artifact_cards}\n\n" if artifact_cards else "")
        + "=== 当前动态任务 ===\n"
        + dynamic_task
    )
    return system_prefix, user_body


class ResearchEngine:
    """Orchestrates human-guided autonomous scientific research sessions."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.store = ResearchStore(board.storage)
        self.repo_root = Path(str(getattr(board, "repo_root", ".") or ".")).resolve()
        self.blackboard = ArtifactBlackboard(self.store, self.repo_root / ".allharness" / "research_artifacts")
        self.sandbox = ResearchSandbox(self.store, self.blackboard, self.repo_root, board_dir=getattr(board, "dir", None))
        self.lock = threading.RLock()
        self._session_locks: dict[str, threading.Lock] = {}
        self.api_semaphore = threading.Semaphore(8)
        self.sandbox_semaphore = self.sandbox.exec_semaphore
        self._active_loops: dict[str, threading.Event] = {}
        try:
            self.store.recover_orphaned_jobs()
        except Exception:
            pass

    def _get_session_lock(self, session_id: str) -> threading.Lock:
        with self.lock:
            lk = self._session_locks.get(session_id)
            if lk is None:
                lk = threading.Lock()
                self._session_locks[session_id] = lk
            return lk

    def create_session(self, payload: dict[str, Any]) -> dict[str, Any]:
        room_id = str(payload.get("roomId") or "").strip()
        if not room_id:
            raise ValueError("必须指定所属群聊 roomId")
        title = str(payload.get("title") or "自主量化科研课题").strip()[:140]
        objective = str(payload.get("objective") or "").strip()[:8000]
        if not objective:
            raise ValueError("研究目标 objective 不能为空")
        autonomy = str(payload.get("autonomyLevel") or "L2").strip().upper()
        if autonomy not in VALID_AUTONOMY:
            raise ValueError("自主等级必须为 L1 / L2 / L3 / L4")

        ds = dict(payload.get("datasetSpec")) if isinstance(payload.get("datasetSpec"), dict) else {}
        if payload.get("webSearchEnabled") is not None:
            ds["webSearchEnabled"] = bool(payload.get("webSearchEnabled"))
        elif "webSearchEnabled" not in ds:
            ds["webSearchEnabled"] = True
        oos_cfg = payload.get("oosLock") if isinstance(payload.get("oosLock"), dict) else {}
        oos_lock = OOSVault.create_lock(
            is_end=str(oos_cfg.get("isEnd") or ds.get("isEnd") or ""),
            val_end=str(oos_cfg.get("valEnd") or ds.get("valEnd") or ""),
            oos_start=str(oos_cfg.get("oosStart") or ds.get("oosStart") or ""),
            oos_end=str(oos_cfg.get("oosEnd") or ds.get("oosEnd") or ""),
            oos_paths=oos_cfg.get("oosPaths") if isinstance(oos_cfg.get("oosPaths"), list) else [],
            max_unlocks=int(oos_cfg.get("maxUnlocks") or 1),
        )
        raw_budgets = payload.get("budgets") if isinstance(payload.get("budgets"), dict) else {}
        budgets = {
            "maxEpochs": max(1, min(50, int(raw_budgets.get("maxEpochs") or 8))),
            "branchWidth": max(1, min(8, int(raw_budgets.get("branchWidth") or 3))),
            "maxAttempts": max(1, min(200, int(raw_budgets.get("maxAttempts") or 40))),
            "sandboxTimeoutSec": max(5, min(180, int(raw_budgets.get("sandboxTimeoutSec") or 45))),
            "metaReviewEvery": max(1, min(10, int(raw_budgets.get("metaReviewEvery") or 2))),
        }
        sandbox_grant = {
            "granted": bool(payload.get("grantSandbox", True)),
            "readOnlyData": True,
            "isolatedWorktree": True,
            "noNetwork": True,
            "grantedAt": time.time(),
        }

        sess = self.store.create_session({
            "roomId": room_id,
            "projectKey": str(payload.get("projectKey") or ""),
            "title": title,
            "objective": objective,
            "autonomyLevel": autonomy,
            "status": "idle",
            "datasetSpec": ds,
            "oosLock": oos_lock,
            "budgets": budgets,
            "sandboxGrant": sandbox_grant,
        })

        # Optional automatic real-market dataset snapshot materialization
        symbols = ds.get("symbols")
        if isinstance(symbols, str):
            symbols = [x.strip() for x in symbols.split(",") if x.strip()]
        if ds.get("source") and ds.get("source") != "none" and symbols:
            try:
                from . import research_quant_data
                snap = research_quant_data.materialize_dataset_snapshot(
                    self.blackboard.base_dir,
                    sess["id"],
                    source=str(ds.get("source") or "eastmoney_public"),
                    symbols=symbols,
                    is_end=str(oos_lock.get("isEnd") or ""),
                    val_end=str(oos_lock.get("valEnd") or ""),
                    oos_start=str(oos_lock.get("oosStart") or ""),
                    oos_end=str(oos_lock.get("oosEnd") or ""),
                    repo_root=self.repo_root,
                )
                if snap.get("ok"):
                    ds.update({
                        "source": snap["source"],
                        "symbols": snap["symbols"],
                        "datasetHash": snap["datasetHash"],
                        "explorePath": snap["explorePath"],
                        "oosPath": snap["oosPath"],
                        "dateRange": snap["dateRange"],
                        "isEnd": snap["isEnd"],
                        "valEnd": snap["valEnd"],
                        "oosStart": snap["oosStart"],
                        "oosEnd": snap["oosEnd"],
                    })
                    new_lock = OOSVault.create_lock(
                        is_end=snap["isEnd"],
                        val_end=snap["valEnd"],
                        oos_start=snap["oosStart"],
                        oos_end=snap["oosEnd"],
                        oos_paths=[snap["oosPath"]],
                        max_unlocks=int(oos_lock.get("maxUnlocks") or 1),
                    )
                    self.store.update_session(sess["id"], datasetSpec=ds, oosLock=new_lock)
                elif snap.get("error"):
                    ds["fetchWarning"] = snap["error"]
                    self.store.update_session(sess["id"], datasetSpec=ds)
            except Exception as exc:
                ds["fetchWarning"] = str(exc)[:240]
                self.store.update_session(sess["id"], datasetSpec=ds)

        seeds = payload.get("seedHypotheses") if isinstance(payload.get("seedHypotheses"), list) else []
        for idx, item in enumerate(seeds[:6], 1):
            if isinstance(item, str) and item.strip():
                self.store.create_node({
                    "sessionId": sess["id"],
                    "epoch": 0,
                    "title": f"人类种子假说 #{idx}",
                    "hypothesis": item.strip(),
                    "mechanism": "人类领航员初始先验",
                    "researchRole": "human_seed",
                    "userBoost": 0.5,
                })
            elif isinstance(item, dict) and str(item.get("hypothesis") or "").strip():
                self.store.create_node({
                    "sessionId": sess["id"],
                    "epoch": 0,
                    "title": str(item.get("title") or f"人类种子假说 #{idx}")[:160],
                    "hypothesis": str(item.get("hypothesis")).strip(),
                    "mechanism": str(item.get("mechanism") or "人类领航员初始先验"),
                    "researchRole": "human_seed",
                    "userBoost": float(item.get("userBoost") if item.get("userBoost") is not None else 0.5),
                })

        try:
            from . import research_trial_ledger
            ws_scan = research_trial_ledger.scan_workspace_dead_ends(self.repo_root, limit=12)
            for de in ws_scan.get("deadEnds") or []:
                self.store.create_node({
                    "sessionId": sess["id"],
                    "epoch": 0,
                    "title": de["title"][:160],
                    "hypothesis": de["title"],
                    "mechanism": "工作区历史预注册实验死胡同",
                    "researchRole": "workspace_history",
                    "status": "falsified",
                    "deadEndReason": de["reason"][:400],
                })
        except Exception:
            pass

        return self.get_session_detail(sess["id"])

    def list_sessions(self, room_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        items = self.store.list_sessions(room_id=room_id, limit=limit)
        for s in items:
            s["oosLock"] = OOSVault.public_view(s.get("oosLock"))
        return items

    def get_session_detail(self, session_id: str) -> dict[str, Any]:
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        nodes = self.store.list_nodes(session_id, limit=300)
        total_visits = sum(int(n.get("visitCount") or 0) for n in nodes)
        for n in nodes:
            if n["status"] not in ("falsified", "pruned"):
                n["ucbScore"] = compute_ucb_priority(n, total_visits)
        pareto_ids = compute_pareto_front(nodes)
        experiments = self.store.list_experiments(session_id, limit=120)
        artifacts = self.store.list_artifacts(session_id, limit=120)
        debates = self.store.list_debates(session_id, limit=80)
        steering = self.store.list_steering(session_id, limit=60)
        dead_ends = self.store.list_dead_ends(session_id, limit=30)
        jobs = self.store.list_jobs(session_id, limit=10)
        active_job = next((j for j in jobs if j["status"] in ("queued", "running")), None)
        trial_ledger: dict[str, Any] = {}
        try:
            from . import research_trial_ledger
            trial_ledger = research_trial_ledger.get_trial_ledger_summary(
                self.board.storage, project_key=str(sess.get("projectKey") or "")
            )
        except Exception:
            trial_ledger = {}
        public_sess = dict(sess, oosLock=OOSVault.public_view(sess.get("oosLock")))
        return {
            "session": public_sess,
            "nodes": nodes,
            "paretoIds": pareto_ids,
            "experiments": experiments,
            "artifacts": artifacts,
            "debates": debates,
            "steering": steering,
            "deadEnds": dead_ends,
            "jobs": jobs,
            "activeJob": active_job,
            "trialLedger": trial_ledger,
        }

    def steer(self, payload: dict[str, Any]) -> dict[str, Any]:
        session_id = str(payload.get("sessionId") or "").strip()
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        kind = str(payload.get("kind") or "").strip().lower()
        if kind not in VALID_STEER_KIND:
            raise ValueError(f"不支持的引导指令: {kind}")
        target_node_id = str(payload.get("targetNodeId") or "").strip()
        extra = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        if not extra:
            extra = {k: v for k, v in payload.items() if k not in ("sessionId", "kind", "targetNodeId")}

        event = self.store.enqueue_steering(session_id, kind, payload=extra, target_node_id=target_node_id)
        immediate_result: dict[str, Any] = {}

        if kind == "boost":
            node = self.store.get_node(target_node_id)
            if not node or node["sessionId"] != session_id:
                raise ValueError("boost 必须指定有效的 targetNodeId")
            delta = float(extra.get("delta", 1.0))
            new_boost = max(-3.0, min(5.0, float(node.get("userBoost") or 0.0) + delta))
            immediate_result["node"] = self.store.update_node(target_node_id, userBoost=new_boost)
            self.store.mark_steering_applied(event["id"])
        elif kind == "prune":
            node = self.store.get_node(target_node_id)
            if not node or node["sessionId"] != session_id:
                raise ValueError("prune 必须指定有效的 targetNodeId")
            reason = str(extra.get("reason") or "人类领航员手动剪枝").strip()[:400]
            immediate_result["node"] = self.store.update_node(target_node_id, status="pruned", deadEndReason=reason)
            self.store.mark_steering_applied(event["id"])
        elif kind == "fork":
            node = self.store.get_node(target_node_id)
            if not node or node["sessionId"] != session_id:
                raise ValueError("fork 必须指定有效的 targetNodeId")
            new_title = str(extra.get("title") or f"{node['title']} (分支对照)").strip()[:160]
            new_hyp = str(extra.get("hypothesis") or node["hypothesis"]).strip()
            note = str(extra.get("note") or extra.get("text") or "").strip()
            if note and note not in new_hyp:
                new_hyp = f"{new_hyp}\n[人类分叉引导] {note}"
            forked = self.store.create_node({
                "sessionId": session_id,
                "parentId": node["parentId"] or node["id"],
                "forkedFromId": node["id"],
                "epoch": int(sess.get("currentEpoch") or 0),
                "title": new_title,
                "hypothesis": new_hyp,
                "mechanism": str(extra.get("mechanism") or node.get("mechanism") or ""),
                "researchRole": "human_fork",
                "status": "proposed",
                "eloScore": float(node.get("eloScore") or DEFAULT_ELO),
                "userBoost": float(extra.get("userBoost", 1.0)),
                "checkpoint": {"forkedFromMetrics": node.get("metrics") or {}, "forkedAt": time.time()},
            })
            immediate_result["forkedNode"] = forked
            self.store.mark_steering_applied(event["id"])
        elif kind == "seed":
            hyp = str(extra.get("hypothesis") or extra.get("text") or "").strip()
            if not hyp:
                raise ValueError("seed 必须提供 hypothesis 或 text")
            seeded = self.store.create_node({
                "sessionId": session_id,
                "parentId": target_node_id,
                "epoch": int(sess.get("currentEpoch") or 0),
                "title": str(extra.get("title") or "人类注入种子假说")[:160],
                "hypothesis": hyp,
                "mechanism": str(extra.get("mechanism") or "人类领航员注入"),
                "researchRole": "human_seed",
                "status": "proposed",
                "userBoost": float(extra.get("userBoost", 1.2)),
            })
            immediate_result["node"] = seeded
            self.store.mark_steering_applied(event["id"])
        elif kind == "set_autonomy":
            level = str(extra.get("autonomyLevel") or extra.get("level") or "").strip().upper()
            if level not in VALID_AUTONOMY:
                raise ValueError("自主等级必须为 L1 / L2 / L3 / L4")
            immediate_result["session"] = self.store.update_session(session_id, autonomyLevel=level)
            self.store.mark_steering_applied(event["id"])
        elif kind == "pause":
            stop_evt = self._active_loops.get(session_id)
            if stop_evt:
                stop_evt.set()
            immediate_result["session"] = self.store.update_session(session_id, status="paused")
            self.store.mark_steering_applied(event["id"])
        elif kind == "resume":
            immediate_result["session"] = self.store.update_session(session_id, status="idle")
            self.store.mark_steering_applied(event["id"])
        elif kind == "approve_oos":
            node = self.store.get_node(target_node_id)
            if not node or node["sessionId"] != session_id:
                raise ValueError("approve_oos 必须指定有效的 targetNodeId")
            new_lock, token = OOSVault.issue_unlock_token(sess.get("oosLock") or {}, session_id, target_node_id)
            self.store.update_session(session_id, oosLock=new_lock)
            immediate_result["oosUnlockToken"] = token
            immediate_result["oosLock"] = OOSVault.public_view(new_lock)
            self.store.mark_steering_applied(event["id"])
        elif kind == "inject":
            note = str(extra.get("text") or extra.get("instruction") or "").strip()
            if not note:
                raise ValueError("inject 必须提供引导指令 text")
            immediate_result["queued"] = True

        return {"event": event, "result": immediate_result, "detail": self.get_session_detail(session_id)}

    def _consume_pending_injections(self, session_id: str) -> list[str]:
        pending = self.store.list_steering(session_id, pending_only=True, limit=50)
        notes: list[str] = []
        for ev in pending:
            if ev["kind"] == "inject":
                txt = str((ev.get("payload") or {}).get("text") or (ev.get("payload") or {}).get("instruction") or "").strip()
                if txt:
                    notes.append(txt)
                self.store.mark_steering_applied(ev["id"])
        if notes:
            sess = self.store.get_session(session_id)
            if sess:
                merged_obj = str(sess.get("objective") or "")
                addon = "\n[人类领航实时引导] " + "；".join(notes)
                if addon not in merged_obj:
                    self.store.update_session(session_id, objective=(merged_obj + addon)[:8000])
        return notes

    def _resolve_red_team_provider(self, primary_provider_id: str, sess: dict[str, Any]) -> str:
        """Prefer explicit redTeamProviderId or a distinct enabled provider to avoid same-model echo."""
        budgets = sess.get("budgets") or {}
        explicit = str(budgets.get("redTeamProviderId") or "").strip()
        if explicit:
            return explicit
        openai_store = getattr(getattr(self.board, "runner", None), "openai_store", None)
        if openai_store is None:
            return primary_provider_id
        try:
            prim = self._resolve_provider(primary_provider_id)
            prim_id = str((prim or {}).get("id") or primary_provider_id or "")
            prim_model = str((prim or {}).get("model") or "")
            for item in openai_store.list_providers():
                if item.get("enabled", True) is False or not item.get("id"):
                    continue
                cid = str(item["id"])
                if cid != prim_id and str(item.get("model") or "") != prim_model:
                    return cid
        except Exception:
            pass
        return primary_provider_id

    def _resolve_provider(self, explicit_provider_id: str = "") -> dict[str, Any] | None:
        openai_store = getattr(getattr(self.board, "runner", None), "openai_store", None)
        if openai_store is None:
            return None
        if explicit_provider_id:
            p = openai_store.get_provider(explicit_provider_id, purpose="chat", include_secret=True)
            if p:
                return dict(p)
        for item in openai_store.list_providers():
            if item.get("enabled", True) is not False and item.get("id"):
                p = openai_store.get_provider(str(item["id"]), purpose="chat", include_secret=True)
                if p:
                    return dict(p)
        return None

    def _call_llm(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        provider_id: str = "",
        max_tokens: int = 4096,
        cancel_event: threading.Event | None = None,
    ) -> str:
        provider = self._resolve_provider(provider_id)
        if not provider:
            raise ValueError("未找到可用的 API 模型配置")
        last_exc: Exception | None = None
        for attempt in range(3):
            if cancel_event is not None and cancel_event.is_set():
                raise _JobCancelled("研究作业已取消")
            try:
                with self.api_semaphore:
                    res = stream_chat_completion(
                        provider,
                        [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
                        max_tokens=max_tokens,
                        timeout_sec=90,
                        cancel_event=cancel_event,
                    )
                    return str(res.get("text") or res.get("content") or "")
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                transient = any(t in msg for t in ("timeout", "timed out", "429", "502", "503", "504", "connection", "reset", "temporarily"))
                if attempt < 2 and transient and not (cancel_event and cancel_event.is_set()):
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
        raise last_exc or RuntimeError("LLM 调用失败")

    def _publish_research_delta(self, session_id: str, event_kind: str, payload: dict[str, Any]) -> None:
        bus = getattr(self.board, "stream_bus", None)
        if bus is None:
            return
        bus.publish(
            "research_delta",
            f"research:{session_id}",
            {"sessionId": session_id, "kind": event_kind, **payload},
        )

    @staticmethod
    def _strip_code_fences(raw: str) -> str:
        s = str(raw or "").strip()
        m = re.search(r"```(?:python)?\s*\n([\s\S]*?)```", s, re.IGNORECASE)
        return m.group(1).strip() if m else s

    def _synthesize_experiment_code(
        self,
        session: dict[str, Any],
        node: dict[str, Any],
        *,
        invoke_fn: Callable[[str, str], str],
        prior_error: str = "",
    ) -> str:
        ds = session.get("datasetSpec") or {}
        has_data_file = bool(ds.get("explorePath") and Path(str(ds["explorePath"])).is_file())
        data_hint = (
            "环境变量 ALLHARNESS_DATA_FILE 指向真实行情 JSON 文件（结构：{'barsBySymbol':{'000300':[{'trade_date','open','high','low','close','volume','amount','pct_chg'}]},'isEnd':'...','valEnd':'...'}），"
            "必须读取该真实数据进行因果 T+1 实盘回测，严禁使用 random 造假数据！"
            if has_data_file else
            "严禁使用 random 捏造虚假收益；若无本地行情文件，请严格构造确定性逻辑校验并输出真实数据缺失说明。"
        )
        sys_p = (
            "你是量化科研沙箱代码生成器。只输出一段可直接用 python3 -I 运行的纯标准库脚本"
            "（仅用 math, statistics, json, os, pathlib, datetime），严禁网络/外部包，严禁未来函数(shift(-k))，"
            "必须包含双边>=30bps成本与T+1假设，并将结果 JSON 写入 os.environ['ALLHARNESS_METRICS_PATH']（同时打印 __RESEARCH_METRICS__ <json> __END_METRICS__）。\n"
            + data_hint
        )
        usr_p = (
            f"课题目标：{session.get('objective') or session.get('title')}\n"
            f"假说标题：{node.get('title')}\n"
            f"假说内容：{node.get('hypothesis')}\n"
            + (f"上次失败/驳回诊断（请针对性修复）：{prior_error[:600]}\n" if prior_error else "")
            + "请输出完整可运行 Python 验证脚本（不含解释文字）。"
        )
        try:
            raw = invoke_fn(sys_p, usr_p)
            return self._strip_code_fences(raw)
        except Exception:
            return ""

    def _run_web_presearch(self, session: dict[str, Any], *, max_results: int = 6) -> str:
        ds = session.get("datasetSpec") or {}
        if ds.get("webSearchEnabled") is False:
            return ""
        q = str(session.get("title") or session.get("objective") or "").strip()[:120]
        if not q:
            return ""
        try:
            from . import research_web
            res = research_web.federated_search(
                q,
                max_results=max_results,
                timeout_sec=10.0,
                repo_root=self.repo_root,
                board_dir=getattr(self.board, "dir", None),
            )
            if res.get("results"):
                self.blackboard.put_json(
                    session_id=session["id"],
                    kind="web_search",
                    payload=res,
                    title=f"联网文献与资讯预研 (E{int(session.get('currentEpoch') or 0) + 1})",
                    summary=f"{len(res['results'])} 条结果 · " + ", ".join(p["provider"] for p in res.get("providerStatus", []) if p.get("count")),
                )
                return research_web.format_web_evidence_block(res, max_chars=2200)
        except Exception:
            pass
        return ""

    def step_epoch(
        self,
        session_id: str,
        *,
        provider_id: str = "",
        llm_fn: Callable[[str, str], str] | None = None,
        experiment_code_fn: Callable[[dict[str, Any]], str] | None = None,
        job_id: str = "",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Advance one full scientific epoch (Web Research + BFTS + Sandbox + Red-Team + Elo + Meta-Review)."""
        sess_lock = self._get_session_lock(session_id)
        if not sess_lock.acquire(blocking=False):
            raise Conflict("该课题当前已有科研轮次正在执行，请等待完成或先取消当前作业")

        stop_evt = stop_event or threading.Event()
        with self.lock:
            self._active_loops[session_id] = stop_evt

        def _report_job(phase: str, done: int = 0, total: int = 0, node_id: str = "", detail: str = "") -> None:
            if job_id:
                try:
                    self.store.update_job(job_id, phase=phase, progressDone=done, progressTotal=total, currentNodeId=node_id, detail=detail)
                except Exception:
                    pass
            self._publish_research_delta(session_id, "job_progress", {
                "jobId": job_id, "phase": phase, "progressDone": done, "progressTotal": total,
                "nodeId": node_id, "title": detail,
            })

        try:
            sess = self.store.get_session(session_id)
            if not sess:
                raise ValueError(f"研究课题不存在: {session_id}")
            if sess.get("status") == "paused":
                raise Conflict("课题当前处于暂停状态，请先点击「恢复」后再继续推进")

            budgets = sess.get("budgets") or {}
            max_epochs = int(budgets.get("maxEpochs") or 8)
            branch_width = int(budgets.get("branchWidth") or 3)
            max_attempts = int(budgets.get("maxAttempts") or 40)
            if int(sess.get("currentEpoch") or 0) >= max_epochs:
                self.store.update_session(session_id, status="completed")
                return {"status": "completed", "reason": "已达到课题最大研究代数上限", "detail": self.get_session_detail(session_id)}
            if int(sess.get("totalAttempts") or 0) >= max_attempts:
                self.store.update_session(session_id, status="completed")
                return {"status": "completed", "reason": "已达到课题最大实验次数预算", "detail": self.get_session_detail(session_id)}

            next_epoch = int(sess.get("currentEpoch") or 0) + 1
            self.store.update_session(session_id, status="running", currentEpoch=next_epoch)
            self._publish_research_delta(session_id, "epoch_start", {"epoch": next_epoch, "jobId": job_id})
            injected = self._consume_pending_injections(session_id)
            sess = self.store.get_session(session_id) or sess

            # Auto-prune repeatedly stalled nodes
            all_nodes = self.store.list_nodes(session_id, limit=300)
            for n in all_nodes:
                if n["status"] not in ("falsified", "pruned", "oos_verified") and int(n.get("stallCount") or 0) >= MAX_STALL_BEFORE_PRUNE:
                    self.store.update_node(
                        n["id"],
                        status="pruned",
                        deadEndReason=f"内环进展账本检测到连续 {n['stallCount']} 次相同故障卡死，自动剪枝回溯",
                    )

            all_nodes = self.store.list_nodes(session_id, limit=300)
            dead_ends = self.store.list_dead_ends(session_id, limit=20)
            artifact_cards = self.blackboard.format_pointer_cards(session_id, limit=12)

            if stop_evt.is_set():
                raise _JobCancelled("课题已暂停或取消")

            web_evidence = ""
            if llm_fn is None and (next_epoch == 1 or injected):
                _report_job("web_research", 1, 5, detail=f"Epoch {next_epoch} 联网检索前沿资料…")
                web_evidence = self._run_web_presearch(sess)

            def _invoke_llm(sys_p: str, usr_p: str) -> str:
                if stop_evt.is_set():
                    raise _JobCancelled("课题已暂停或取消")
                if llm_fn is not None:
                    return llm_fn(sys_p, usr_p)
                return self._call_llm(sys_p, usr_p, provider_id=provider_id, cancel_event=stop_evt)

            active_nodes = [n for n in all_nodes if n["status"] not in ("falsified", "pruned")]
            proposed = [n for n in active_nodes if n["status"] == "proposed"]
            newly_created: list[dict[str, Any]] = []

            if not proposed:
                _report_job("generating_hypotheses", 2, 5, detail=f"Epoch {next_epoch} 设计正交假说…")
                total_visits = sum(int(n.get("visitCount") or 0) for n in active_nodes)
                parents = sorted(active_nodes, key=lambda x: compute_ucb_priority(x, total_visits), reverse=True)[:2]
                parent_id = parents[0]["id"] if parents else ""
                sys_p, usr_p = build_prefix_cached_prompt(
                    role_system="你是首席量化假说设计师。请基于帕累托前沿、联网文献证据与人类最新引导，提出正交、可证伪、可执行的新假说。",
                    session=sess,
                    dead_ends=dead_ends,
                    artifact_cards=(artifact_cards + ("\n\n" + web_evidence if web_evidence else "")).strip(),
                    dynamic_task=(
                        f"当前进入第 {next_epoch} 代探索，请生成 {min(3, branch_width)} 个正交可证伪假说。\n"
                        f"本代父节点参考：{json.dumps([{'id': p['id'], 'title': p['title'], 'metrics': p.get('metrics')} for p in parents], ensure_ascii=False)}\n"
                        '仅返回严格 JSON：{"hypotheses":[{"title":"短标题","hypothesis":"可证伪假设陈述","mechanism":"经济学/统计直觉","operator":"branch|refine|combine|simplify"}]}'
                    ),
                )
                generated_list: list[dict[str, Any]] = []
                try:
                    raw_gen = _invoke_llm(sys_p, usr_p)
                    parsed_gen = _parse_json_obj(raw_gen)
                    if isinstance(parsed_gen.get("hypotheses"), list):
                        generated_list = [h for h in parsed_gen["hypotheses"] if isinstance(h, dict)]
                except _JobCancelled:
                    raise
                except Exception:
                    generated_list = []

                if not generated_list:
                    generated_list = [{
                        "title": f"Epoch {next_epoch} 探索假说",
                        "hypothesis": f"基于课题目标「{sess['title']}」构造第 {next_epoch} 代对照实验假说",
                        "mechanism": "由外环 BFTS 调度自动派生",
                    }]

                for h in generated_list[:branch_width]:
                    node = self.store.create_node({
                        "sessionId": session_id,
                        "parentId": parent_id,
                        "epoch": next_epoch,
                        "title": str(h.get("title") or f"假说 E{next_epoch}")[:160],
                        "hypothesis": str(h.get("hypothesis") or sess["objective"])[:4000],
                        "mechanism": str(h.get("mechanism") or "")[:2000],
                        "researchRole": "hypothesis_generator",
                        "status": "proposed",
                    })
                    newly_created.append(node)
                    proposed.append(node)

            all_nodes = self.store.list_nodes(session_id, limit=300)
            total_visits = sum(int(n.get("visitCount") or 0) for n in all_nodes)
            candidates = [n for n in all_nodes if n["status"] in ("proposed", "debated")]
            for n in candidates:
                sc = compute_ucb_priority(n, total_visits)
                self.store.update_node(n["id"], ucbScore=sc)
                n["ucbScore"] = sc
            candidates.sort(key=lambda x: x["ucbScore"], reverse=True)
            selected = candidates[:branch_width]

            if stop_evt.is_set():
                raise _JobCancelled("课题已暂停或取消")

            exp_results: list[dict[str, Any]] = []
            can_auto_code = experiment_code_fn is None and (llm_fn is not None or self._resolve_provider(provider_id) is not None)
            if (experiment_code_fn is not None or can_auto_code) and selected:
                _report_job("sandbox_running", 3, 5, detail=f"并行运行 {len(selected)} 路沙箱实验…")

                def _run_one(node_item: dict[str, Any]) -> dict[str, Any]:
                    try:
                        if stop_evt.is_set():
                            return {"ok": False, "nodeId": node_item["id"], "error": "cancelled"}
                        if experiment_code_fn is not None:
                            code = experiment_code_fn(node_item)
                        else:
                            code = self._synthesize_experiment_code(sess, node_item, invoke_fn=_invoke_llm)
                        if not str(code or "").strip():
                            return {"ok": False, "nodeId": node_item["id"], "error": "empty experiment code"}
                        self._publish_research_delta(session_id, "experiment_start", {"epoch": next_epoch, "nodeId": node_item["id"], "title": node_item.get("title", "")})
                        res = self.sandbox.run_python_experiment(
                            session_id=session_id,
                            node_id=node_item["id"],
                            code=code,
                            timeout_sec=int(budgets.get("sandboxTimeoutSec") or 45),
                            cancel_event=stop_evt,
                        )
                        self._publish_research_delta(session_id, "experiment_done", {"epoch": next_epoch, "nodeId": node_item["id"], "ok": bool(res.get("ok"))})
                        return res
                    except Exception as exc:
                        self._publish_research_delta(session_id, "experiment_done", {"epoch": next_epoch, "nodeId": node_item["id"], "ok": False, "error": str(exc)[:200]})
                        return {"ok": False, "nodeId": node_item["id"], "error": str(exc)[:400]}

                with ThreadPoolExecutor(max_workers=min(3, len(selected))) as pool:
                    futs = [pool.submit(_run_one, n) for n in selected]
                    for fut in as_completed(futs):
                        exp_results.append(fut.result())

            if stop_evt.is_set():
                raise _JobCancelled("课题已暂停或取消")

            red_team_reports: list[dict[str, Any]] = []
            _report_job("red_team", 4, 5, detail="红军独立证伪审查中…")
            rt_provider_id = self._resolve_red_team_provider(provider_id, sess)
            for n in selected:
                if stop_evt.is_set():
                    raise _JobCancelled("课题已暂停或取消")
                fresh_node = self.store.get_node(n["id"])
                if not fresh_node or fresh_node["status"] in ("falsified", "pruned"):
                    continue
                if llm_fn is not None or self._resolve_provider(rt_provider_id):
                    latest_exps = self.store.list_experiments(session_id, node_id=fresh_node["id"], limit=1)
                    stress_info = ((latest_exps[0].get("guardrail") or {}).get("stress") if latest_exps else None) or {}
                    code_arts = [a for a in self.store.list_artifacts(session_id, node_id=fresh_node["id"], limit=8) if a.get("kind") == "experiment_code"]
                    code_snip = ""
                    if code_arts:
                        try:
                            code_snip = self.blackboard.read_slice(code_arts[0]["uri"], start_line=1, end_line=100, max_chars=4000).get("content") or ""
                        except Exception:
                            code_snip = ""
                    extra_cards = artifact_cards
                    if stress_info.get("summary"):
                        extra_cards = (extra_cards + "\n\n[反事实压测实测]\n" + str(stress_info["summary"])).strip()
                    if code_snip:
                        extra_cards = (extra_cards + "\n\n[实验源码切片]\n" + code_snip[:2400]).strip()
                    rt_prompt = build_red_team_prompt(sess, fresh_node, extra_cards)
                    parsed_rt: dict[str, Any] = {}
                    for _attempt in range(2):
                        try:
                            if llm_fn is not None:
                                raw_rt = _invoke_llm("你是独立红军证伪专家，严禁放过漏洞。", rt_prompt)
                            else:
                                raw_rt = self._call_llm("你是独立红军证伪专家，严禁放过漏洞。", rt_prompt, provider_id=rt_provider_id, cancel_event=stop_evt)
                            parsed_rt = _parse_json_obj(raw_rt)
                            if parsed_rt.get("verdict"):
                                break
                        except _JobCancelled:
                            raise
                        except Exception:
                            parsed_rt = {}
                    if not parsed_rt.get("verdict"):
                        if stress_info and not stress_info.get("passed", True):
                            parsed_rt = {
                                "verdict": "WEAKENED",
                                "severity": "medium",
                                "attacks": [str(stress_info.get("summary") or "红军模型调用异常且反事实压测未通过")],
                                "stressTests": ["人工复核反事实压测失败项"],
                            }
                            self.store.update_node(fresh_node["id"], status="insufficient_evidence")
                        else:
                            parsed_rt = {
                                "verdict": "WEAKENED",
                                "severity": "low",
                                "attacks": ["红军证伪模型响应异常，保守降级为待复核"],
                                "stressTests": ["重新执行红军证伪"],
                            }
                    red_team_reports.append(apply_red_team_verdict(self.store, session_id, fresh_node["id"], next_epoch, parsed_rt))

            _report_job("tournament_meta", 5, 5, detail="Elo 锦标赛与跨代元反思汇总…")
            tournament = run_tournament_round(self.store, session_id, next_epoch)

            meta_every = int(budgets.get("metaReviewEvery") or 2)
            meta_result = None
            if next_epoch % meta_every == 0:
                meta_cb = None
                if llm_fn is not None or self._resolve_provider(provider_id):
                    meta_cb = lambda summary: _invoke_llm(
                        "你是量化科研跨代元反思主编。请提炼已证伪死胡同与有效规律，输出精炼可执行的下一步研究纲领（不超过1500字）。",
                        summary,
                    )
                meta_result = synthesize_meta_review(self.store, session_id, next_epoch, llm_meta_fn=meta_cb, board=self.board)

            autonomy = str(sess.get("autonomyLevel") or "L2").upper()
            next_status = "awaiting_steering" if autonomy in ("L1", "L2") else "idle"
            brief = {
                "epoch": next_epoch,
                "injectedSteering": injected,
                "expandedNodes": [n["id"] for n in selected],
                "experimentsRun": len(exp_results),
                "paretoIds": tournament["paretoIds"],
                "bestNodeId": tournament["bestNodeId"],
                "topLeaderboard": [
                    {
                        "id": x["id"],
                        "title": x["title"],
                        "eloScore": x["eloScore"],
                        "status": x["status"],
                        "metrics": x.get("metrics") or {},
                    }
                    for x in tournament["leaderboard"][:3]
                ],
                "generatedAt": time.time(),
            }
            self.store.update_session(session_id, status=next_status, milestoneBrief=brief)
            self._publish_research_delta(session_id, "epoch_done", {"epoch": next_epoch, "status": next_status, "bestNodeId": tournament["bestNodeId"], "experimentsRun": len(exp_results)})

            return {
                "epoch": next_epoch,
                "status": next_status,
                "newlyCreated": newly_created,
                "experiments": exp_results,
                "redTeam": red_team_reports,
                "tournament": tournament,
                "metaReview": meta_result,
                "milestoneBrief": brief,
                "detail": self.get_session_detail(session_id),
            }
        except _JobCancelled:
            cur = self.store.get_session(session_id)
            if cur and cur.get("status") == "running":
                self.store.update_session(session_id, status="paused")
            raise
        except Exception:
            cur = self.store.get_session(session_id)
            if cur and cur.get("status") == "running":
                self.store.update_session(session_id, status="idle")
            raise
        finally:
            with self.lock:
                if self._active_loops.get(session_id) is stop_evt:
                    self._active_loops.pop(session_id, None)
            sess_lock.release()

    def start_job(
        self,
        session_id: str,
        *,
        mode: str = "step",
        provider_id: str = "",
        max_epochs: int | None = None,
    ) -> dict[str, Any]:
        """Submit an asynchronous research job (single step or L3/L4 autonomous multi-epoch loop)."""
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        if sess.get("status") == "paused":
            raise Conflict("课题处于暂停状态，请先点击「恢复」")
        with self.lock:
            active = self.store.active_job_for_session(session_id)
            if active:
                raise Conflict(f"本课题已有运行中作业 ({active['id']})，请等待或先取消")
            job_mode = "auto" if str(mode or "step").strip().lower() == "auto" else "step"
            job = self.store.create_job(session_id, mode=job_mode, detail="作业已入队，准备执行…")
            stop_evt = threading.Event()
            self._active_loops[session_id] = stop_evt

        def _bg() -> None:
            try:
                if job_mode == "step":
                    res = self.step_epoch(session_id, provider_id=provider_id, job_id=job["id"], stop_event=stop_evt)
                    self.store.update_job(job["id"], status="completed", phase="done", progressDone=5, progressTotal=5, detail=f"Epoch {res.get('epoch', '')} 已完成", result={"epoch": res.get("epoch")}, finishedAt=time.time())
                    return

                # Multi-epoch autonomous loop (L3/L4)
                cur_sess = self.store.get_session(session_id) or sess
                budgets = cur_sess.get("budgets") or {}
                cap_epochs = int(max_epochs or budgets.get("maxEpochs") or 8)
                stagnant_epochs = 0
                prev_pareto: set[str] = set()
                epochs_done = 0
                while not stop_evt.is_set():
                    cur_sess = self.store.get_session(session_id)
                    if not cur_sess or cur_sess.get("status") in ("paused", "completed"):
                        break
                    if int(cur_sess.get("currentEpoch") or 0) >= cap_epochs or int(cur_sess.get("totalAttempts") or 0) >= int(budgets.get("maxAttempts") or 40):
                        self.store.update_session(session_id, status="completed")
                        break
                    res = self.step_epoch(session_id, provider_id=provider_id, job_id=job["id"], stop_event=stop_evt)
                    epochs_done += 1
                    cur_pareto = set((res.get("tournament") or {}).get("paretoIds") or [])
                    if cur_pareto and cur_pareto == prev_pareto:
                        stagnant_epochs += 1
                    else:
                        stagnant_epochs = 0
                    prev_pareto = cur_pareto
                    if stagnant_epochs >= 3:
                        break
                    autonomy = str((self.store.get_session(session_id) or {}).get("autonomyLevel") or "L2").upper()
                    if autonomy == "L1" or (autonomy == "L2" and epochs_done >= int(budgets.get("metaReviewEvery") or 2)):
                        break
                final_status = "cancelled" if stop_evt.is_set() else "completed"
                self.store.update_job(job["id"], status=final_status, phase="done", detail=f"自主探索结束（共推进 {epochs_done} 代）", finishedAt=time.time())
            except _JobCancelled:
                self.store.update_job(job["id"], status="cancelled", phase="cancelled", detail="已由用户暂停/取消", finishedAt=time.time())
            except Exception as exc:
                self.store.update_job(job["id"], status="failed", phase="error", error=str(exc)[:600], detail=f"执行异常: {str(exc)[:180]}", finishedAt=time.time())
                self._publish_research_delta(session_id, "job_error", {"jobId": job["id"], "error": str(exc)[:240]})

        threading.Thread(target=_bg, name=f"research-job-{job['id']}", daemon=True).start()
        return {"job": self.store.get_job(job["id"]) or job, "detail": self.get_session_detail(session_id)}

    def cancel_job(self, session_id: str, job_id: str = "") -> dict[str, Any]:
        target = self.store.get_job(job_id) if job_id else self.store.active_job_for_session(session_id)
        if job_id and (not target or target.get("sessionId") != session_id):
            raise ValueError(f"作业不存在或不属于当前课题: {job_id}")
        with self.lock:
            evt = self._active_loops.get(session_id)
            if evt:
                evt.set()
        if target and target.get("status") in ("queued", "running", "cancelling"):
            new_st = "cancelled" if target.get("status") == "queued" else "cancelling"
            self.store.update_job(
                target["id"],
                status=new_st,
                phase="cancelled" if new_st == "cancelled" else "cancelling",
                detail="已请求停止，等待安全退出" if new_st == "cancelling" else "已请求停止",
                finishedAt=time.time() if new_st == "cancelled" else 0.0,
            )
        sess = self.store.get_session(session_id)
        if sess and sess.get("status") == "running":
            self.store.update_session(session_id, status="paused")
        return {"cancelled": True, "detail": self.get_session_detail(session_id)}

    def retry_node(self, session_id: str, node_id: str, *, provider_id: str = "") -> dict[str, Any]:
        """Retry a failed/insufficient node by feeding prior error diagnostics back to code synthesis."""
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        node = self.store.get_node(node_id)
        if not node or node.get("sessionId") != session_id:
            raise ValueError(f"假说节点不存在: {node_id}")
        exps = self.store.list_experiments(session_id, node_id=node_id, limit=5)
        prior_err = (exps[0].get("error") if exps else "") or node.get("deadEndReason") or ""
        code = self._synthesize_experiment_code(
            sess,
            node,
            invoke_fn=lambda s, u: self._call_llm(s, u, provider_id=provider_id),
            prior_error=prior_err,
        )
        if not code:
            raise ValueError("未能生成修复后的实验脚本")
        res = self.sandbox.run_python_experiment(
            session_id=session_id,
            node_id=node_id,
            code=code,
            timeout_sec=int((sess.get("budgets") or {}).get("sandboxTimeoutSec") or 45),
        )
        return {"retryResult": res, "detail": self.get_session_detail(session_id)}

    def run_oos_validation(self, session_id: str, node_id: str, *, unlock_token: str = "") -> dict[str, Any]:
        """Issue single-blind OOS token (if omitted) and validate node on physical OOS holdout."""
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        node = self.store.get_node(node_id)
        if not node or node.get("sessionId") != session_id:
            raise ValueError(f"假说节点不存在: {node_id}")
        token = str(unlock_token or "").strip()
        if not token:
            new_lock, token = OOSVault.issue_unlock_token(sess.get("oosLock") or {}, session_id, node_id)
            self.store.update_session(session_id, oosLock=new_lock)

        ds = sess.get("datasetSpec") or {}
        oos_path = str(ds.get("oosPath") or "")
        if oos_path and Path(oos_path).is_file():
            # Deterministic OOS backtest using real OOS snapshot
            from . import research_quant_data
            loaded = json.loads(Path(oos_path).read_text(encoding="utf-8"))
            bt = research_quant_data.run_deterministic_backtest(
                loaded.get("barsBySymbol") or {},
                strategy=str((node.get("checkpoint") or {}).get("strategy") or "momentum"),
                cost_bps=35.0,
                oos_only=True,
            )
            consumed_lock, ok_tok = OOSVault.consume_unlock_token((self.store.get_session(session_id) or sess).get("oosLock") or {}, session_id, node_id, token)
            if not ok_tok:
                raise ValueError("OOS 解锁令牌核销失败")
            self.store.update_session(session_id, oosLock=consumed_lock)
            from .research_guardrails import evaluate_quant_metrics
            gate = evaluate_quant_metrics(bt, num_trials=max(1, int(sess.get("totalAttempts") or 1)), require_real_evidence=True)
            ckpt = dict(node.get("checkpoint") or {}, oosMetrics=bt, oosGate=gate, oosVerifiedAt=time.time())
            if gate.get("passed"):
                self.store.update_node(node_id, status="oos_verified", checkpoint=ckpt)
            else:
                ckpt["lastOosError"] = "; ".join(gate.get("failures") or [])
                self.store.update_node(node_id, checkpoint=ckpt)
            return {"ok": bool(gate.get("passed")), "oosMetrics": bt, "metricsGate": gate, "detail": self.get_session_detail(session_id)}

        # Otherwise execute latest experiment code in OOS sandbox mode
        arts = self.store.list_artifacts(session_id, node_id=node_id, limit=20)
        code_art = next((a for a in arts if a.get("kind") == "experiment_code"), None)
        if not code_art:
            raise ValueError("该节点尚无已归档的实验代码或真实 OOS 数据集，请先运行验证实验或加载行情数据")
        code = self.blackboard.read_slice(code_art["uri"], start_line=1, end_line=1000, max_chars=50000).get("content") or ""
        # Strip line numbers added by read_slice
        raw_code = "\n".join(ln.split(": ", 1)[1] if ": " in ln else ln for ln in code.splitlines())
        res = self.sandbox.run_python_experiment(session_id=session_id, node_id=node_id, code=raw_code, oos_unlock_token=token)
        return {"ok": bool(res.get("ok")), "sandbox": res, "detail": self.get_session_detail(session_id)}

    def export_experiment_package(self, session_id: str, node_id: str) -> dict[str, Any]:
        """Export a verified research node into workspace `experiments/<slug>/` with freeze.lock.json."""
        from . import research_trial_ledger
        sess = self.store.get_session(session_id)
        if not sess:
            raise ValueError(f"研究课题不存在: {session_id}")
        node = self.store.get_node(node_id)
        if not node or node.get("sessionId") != session_id:
            raise ValueError(f"假说节点不存在: {node_id}")
        exps = self.store.list_experiments(session_id, node_id=node_id, limit=5)
        latest_exp = exps[0] if exps else None
        arts = self.store.list_artifacts(session_id, node_id=node_id, limit=20)
        code_art = next((a for a in arts if a.get("kind") == "experiment_code"), None)
        raw_code = ""
        if code_art:
            sl = self.blackboard.read_slice(code_art["uri"], start_line=1, end_line=1200, max_chars=50000).get("content") or ""
            raw_code = "\n".join(ln.split(": ", 1)[1] if ": " in ln else ln for ln in sl.splitlines())
        return research_trial_ledger.export_node_to_workspace_experiment(
            self.repo_root, sess, node, latest_exp, raw_code
        )

    def export_markdown_report(self, session_id: str) -> dict[str, Any]:
        det = self.get_session_detail(session_id)
        sess = det["session"]
        ds = sess.get("datasetSpec") or {}
        pareto_set = set(det.get("paretoIds") or [])
        nodes = det.get("nodes") or []
        oos = sess.get("oosLock") or {}
        lines = [
            f"# 自主科研实验报告：{sess['title']}",
            "",
            f"- **课题 ID**: `{sess['id']}`",
            f"- **自主等级**: `{sess['autonomyLevel']}` · **当前状态**: `{sess['status']}` · **代数**: `Epoch {sess['currentEpoch']}` · **总实验数**: `{sess['totalAttempts']}`",
            f"- **研究目标**: {sess['objective']}",
            f"- **数据源**: `{ds.get('source') or '未绑定'}` · **标的**: `{', '.join(ds.get('symbols') or []) or '-'}` · **区间**: `{ds.get('dateRange') or '-'}` · **数据集哈希**: `{ds.get('datasetHash') or 'unspecified'}`",
            f"- **物理切分**: `IS <= {ds.get('isEnd') or '-'}` · `Val <= {ds.get('valEnd') or '-'}` · `OOS: {ds.get('oosStart') or '-'}..{ds.get('oosEnd') or '-'}` · **OOS 解锁次数**: `{oos.get('unlockCount', 0)}/{oos.get('maxUnlocks', 1)}`",
            f"- **交易成本与制度口径**: `双边 >= 30bps · T+1 次日开盘成交 · 涨停不可买 / 跌停及停牌不可卖`",
            "",
            "## 帕累托前沿与核心假说",
        ]
        for n in nodes:
            tag = "[Pareto]" if n["id"] in pareto_set else f"[{n['status']}]"
            m = n.get("metrics") or {}
            lines.append(f"### {tag} {n['title']} (`{n['id']}`)")
            lines.append(f"- 假说：{n['hypothesis']}")
            if m:
                lines.append(f"- 指标：ValSharpe={m.get('valSharpe', '-')}, DSR={m.get('dsr', '-')}, MaxDD={m.get('maxDrawdown', '-')}, NetExp={m.get('fillableNetExpectancy', m.get('netExpectancy', '-'))}, FillRate={m.get('fillRate', '-')}")
            if n.get("deadEndReason"):
                lines.append(f"- 证伪/剪枝原因：{n['deadEndReason']}")
            lines.append("")
        if sess.get("metaSummary"):
            lines.extend(["## 跨代元反思", sess["metaSummary"], ""])
        md = "\n".join(lines)
        art = self.blackboard.put_text(
            session_id=session_id,
            kind="research_report",
            content=md,
            title=f"科研报告 E{sess['currentEpoch']}",
            ext=".md",
        )
        return {"markdown": md, "artifact": art, "filename": f"research_{sess['id']}_E{sess['currentEpoch']}.md"}


def research_manager(board: Any) -> ResearchEngine:
    with board.lock:
        value = getattr(board, "research_engine", None)
        if value is None:
            value = ResearchEngine(board)
            board.research_engine = value
        return value
