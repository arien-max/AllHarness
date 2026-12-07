"""Multi-Signal Agent Liveness & Bayesian Log-Normal Phi-Accrual Radar.

Replaces the blunt binary `now - beat_at > 600` stale heuristic with a 6-channel
telemetry fusion engine that accurately distinguishes:
  - editing   (actively modifying files / git commits / MCP fs_edit)
  - executing (running tests, dev_service, managed runs, git network ops)
  - thinking  (LLM reasoning between tool calls, active SSE/transcript stream)
  - reading   (inspecting files, symbols, KB, git diff/log)
  - active    (recent heartbeat / RPC / live session)
  - quiet     (silent observation window)
  - suspected (Phi-accrual anomaly: silence exceeds learned cadence)
  - offline   (hard dead PID or severe Phi-accrual timeout)
"""
from __future__ import annotations

from collections import deque
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Sequence
import uuid

from . import auto_heal, client_family, client_launcher, mcp_audit, project_access, session_discovery
from .store_helpers import HOST, _now, display_path, pid_alive as default_pid_alive

# 8 crisp states ordered by priority
STATES: dict[str, dict[str, Any]] = {
    "editing":   {"label": "正在改文件",     "labelEn": "Editing files",   "working": True,  "priority": 8},
    "executing": {"label": "执行命令/工具中", "labelEn": "Running tool",    "working": True,  "priority": 7},
    "thinking":  {"label": "深度思考中",     "labelEn": "Thinking",        "working": True,  "priority": 6},
    "reading":   {"label": "阅读分析中",     "labelEn": "Reading code",    "working": True,  "priority": 5},
    "active":    {"label": "在线活跃",       "labelEn": "Active",          "working": True,  "priority": 4},
    "quiet":     {"label": "静默观察",       "labelEn": "Quiet",           "working": False, "priority": 3},
    "suspected": {"label": "疑似停滞",       "labelEn": "Suspected stall", "working": False, "priority": 2},
    "offline":   {"label": "已掉线/无响应",   "labelEn": "Offline",         "working": False, "priority": 1},
}

_EDIT_TOOLS = frozenset({
    "fs_write", "fs_edit", "fs_multi_edit", "fs_patch", "fs_delete", "fs_move",
    "code_rename_symbol", "git_commit", "git_restore", "git_ship", "git_rm",
    "worktree_integrate", "worktree_create", "worktree_remove", "workspace_clean",
})
_EXEC_TOOLS = frozenset({
    "dev_test", "dev_service", "run_launch", "project_check", "git_fetch",
    "git_pull", "git_push", "git_rebase", "deploy_request", "deploy_verify",
    "page_interact", "visual_diff", "e2e_diagnose",
})
_READ_TOOLS = frozenset({
    "fs_read", "fs_list", "fs_find", "fs_search", "fs_grep", "code_symbols",
    "git_status", "git_diff", "git_log", "git_show", "git_branch",
    "project_info", "env_diagnose", "page_observe", "local_http_probe",
    "context_pack", "gateway_overview", "gateway_guide", "shared_context",
    "board_summary", "task_list", "task_get", "task_check", "task_liveness",
    "kb_brief", "kb_search", "kb_get", "kb_health", "quant_audit_code",
    "quant_audit_metrics", "quant_evidence_card",
})

_SKIP_DIRS = frozenset({".git", "node_modules", "target", "dist", "build", "__pycache__", ".venv", "venv"})
_FS_MAX_FILES = 120
_FS_MAX_DEPTH = 3
_PROCS_CACHE_TTL = 5.0
_TRANSCRIPT_CACHE_TTL = 3.0
_SNAP_CACHE_TTL = 2.0
_AUTO_BEAT_COOLDOWN = 15.0
_AUTO_BEAT_PERSIST_COOLDOWN = 60.0
_DELTA_PUSH_COOLDOWN = 1.0


def _classify_mcp_tool(tool_name: str) -> str:
    name = str(tool_name or "").strip().lower()
    if name in _EDIT_TOOLS or any(k in name for k in ("_edit", "_write", "_patch", "_delete", "_commit", "edit_", "write_", "patch_", "replace_")):
        return "editing"
    if name in _EXEC_TOOLS or any(k in name for k in ("_run", "_exec", "_test", "_launch", "_deploy")):
        return "executing"
    if name in _READ_TOOLS or any(k in name for k in ("_read", "_list", "_find", "_search", "_get", "_log", "_diff")):
        return "reading"
    return "executing"


def _extract_mcp_target(arguments: dict[str, Any] | None) -> tuple[str, int | None]:
    args = arguments if isinstance(arguments, dict) else {}
    target = ""
    for key in ("path", "file", "target", "command", "query", "pattern"):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            target = v.strip()
            break
    if not target:
        for key in ("paths", "scope", "files"):
            arr = args.get(key)
            if isinstance(arr, list) and arr:
                first = str(arr[0] or "").strip()
                if first:
                    target = first
                    break
    tid: int | None = None
    for key in ("taskId", "id"):
        raw = args.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                val = int(raw)
                if val > 0:
                    tid = val
                    break
            except (TypeError, ValueError):
                pass
    return target[:160], tid


def _target_matches_task(target: str, task: dict[str, Any]) -> bool:
    t_norm = str(target or "").replace("\\", "/").lower().strip()
    if not t_norm:
        return False
    t_base = Path(t_norm).name.lower()
    for sp in (task.get("scope") or []):
        sp_norm = str(sp or "").replace("\\", "/").lower().strip()
        if not sp_norm:
            continue
        if sp_norm in t_norm or t_norm in sp_norm:
            return True
        sp_base = Path(sp_norm).name.lower()
        if sp_base and "." in sp_base and sp_base == t_base:
            return True
    wt = str(task.get("worktree") or "").replace("\\", "/").lower().strip()
    if wt:
        wt_base = Path(wt).name.lower()
        if wt in t_norm or (wt_base and wt_base in t_norm):
            return True
    for mod in (task.get("modules") or []):
        m_norm = str(mod or "").lower().strip()
        if m_norm and (f"{m_norm}/" in t_norm or t_norm.startswith(m_norm)):
            return True
    return False


def _mcp_event_matches_task(
    ev: dict[str, Any],
    task: dict[str, Any],
    tid: int,
    agent: str,
    fam: str,
    is_remote_mcp: bool,
    multi_task_same_agent: bool,
) -> bool:
    ev_agent = str(ev.get("agent") or ev.get("actor") or "").strip()
    ev_client = str(ev.get("clientName") or ev.get("client") or "").strip()
    ev_akey = str(ev.get("agentKey") or ev_agent or "").strip()
    agent_hit = (
        (agent and (ev_agent == agent or ev_akey == agent))
        or (is_remote_mcp and fam != "other" and client_family.client_family(ev_client or ev_akey, actor=ev_agent or ev_akey) == fam)
    )
    if not agent_hit:
        return False
    ev_tid = ev.get("taskId")
    if ev_tid is not None and int(ev_tid or 0) > 0:
        return int(ev_tid) == tid
    if not multi_task_same_agent:
        return True
    target = str(ev.get("target") or "").strip()
    if not target:
        return False
    return _target_matches_task(target, task)


def _fmt_age(sec: float | None) -> str:
    if sec is None:
        return "未知"
    s = max(0, int(round(sec)))
    if s < 5:
        return "刚刚"
    if s < 60:
        return f"{s}s 前"
    m = s // 60
    if m < 60:
        return f"{m}m 前"
    return f"{m // 60}h{m % 60}m 前"


def _fmt_ts(ts: float) -> str:
    if not ts or ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _fmt_hms(ts: float) -> str:
    if not ts or ts <= 0:
        return ""
    return time.strftime("%H:%M:%S", time.localtime(ts))


def compute_phi_accrual(
    silence_sec: float,
    intervals: Sequence[float] = (),
    *,
    is_remote_mcp: bool = False,
    sse_connected: bool = False,
) -> dict[str, Any]:
    """Bayesian Log-Normal Phi-Accrual Failure Detector.

    Adapts to each agent/task's own observed cadence (fast-looping vs deep-reasoning)
    via a conjugate Normal-Inverse prior on log inter-arrival intervals.
    """
    valid = [float(dt) for dt in intervals if 2.0 <= float(dt) <= 600.0]
    n = len(valid)
    n0 = 4.0
    mu0 = math.log(45.0 if is_remote_mcp else 35.0)
    sigma0 = 0.85

    if n > 0:
        ys = [math.log(dt) for dt in valid]
        sum_y = sum(ys)
        mu_hat = (n0 * mu0 + sum_y) / (n0 + n)
        ss = sum((y - mu_hat) ** 2 for y in ys)
        sigma_hat = max(0.65, math.sqrt((n0 * (sigma0 ** 2) + ss) / (n0 + n)))
    else:
        mu_hat = mu0
        sigma_hat = sigma0

    s_eff = max(0.5, float(silence_sec))
    z = (math.log(s_eff) - mu_hat) / sigma_hat
    survival = 0.5 * math.erfc(z / math.sqrt(2.0))
    phi = -math.log10(max(survival, 1e-9))

    if sse_connected and s_eff < 900.0:
        phi *= 0.72

    phi = max(0.0, round(phi, 3))
    score = int(round(100.0 * max(0.0, min(1.0, 10.0 ** (-phi / 2.2)))))

    if phi < 1.2:
        band = "healthy"
    elif phi < 2.8:
        band = "quiet"
    elif phi < 4.5:
        band = "suspected"
    else:
        band = "offline"

    return {
        "phi": phi,
        "score": score,
        "band": band,
        "muSec": round(math.exp(mu_hat), 1),
        "samples": n,
    }


class LivenessTracker:
    """Per-board thread-safe telemetry registry & 6-channel fusion cache."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self._lock = threading.RLock()
        self._in_flight: dict[str, dict[str, Any]] = {}
        self._agent_events: dict[str, deque[dict[str, Any]]] = {}
        self._agent_intervals: dict[str, deque[float]] = {}
        self._agent_last_ts: dict[str, float] = {}
        self._session_sse: dict[str, dict[str, Any]] = {}
        self._session_rpc: dict[str, dict[str, Any]] = {}
        self._task_hb_meta: dict[int, dict[str, Any]] = {}
        self._task_intervals: dict[int, deque[float]] = {}
        self._task_last_fs_sig: dict[int, dict[str, tuple[int, int]]] = {}
        self._task_fs_state: dict[int, dict[str, Any]] = {}
        self._task_transcript_size: dict[str, int] = {}
        self._task_auto_beat: dict[int, float] = {}
        self._task_auto_persist: dict[int, float] = {}
        self._task_delta_push: dict[int, float] = {}
        self._last_delta_sig: dict[int, tuple] = {}
        self._snapshot_cache: dict[int, dict[str, Any]] = {}
        self._snapshot_at: float = 0.0
        self._audit_hydrated: bool = False
        self._procs_cache: tuple[float, set[str]] = (0.0, set())
        self._transcript_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._semantic_state_started: dict[int, tuple[str, float]] = {}

    def _agent_key(self, agent: str, client_name: str = "") -> str:
        a = str(agent or "").strip()
        if a:
            return a
        c = str(client_name or "").strip()
        return f"{c}-mcp" if c else "mcp-client"

    def _record_agent_event_locked(self, agent_key: str, ts: float, event: dict[str, Any]) -> None:
        prev = self._agent_last_ts.get(agent_key)
        if prev is not None:
            dt = ts - prev
            if 2.0 <= dt <= 600.0:
                self._agent_intervals.setdefault(agent_key, deque(maxlen=24)).append(dt)
        if prev is None or ts > prev:
            self._agent_last_ts[agent_key] = ts
        ring = self._agent_events.setdefault(agent_key, deque(maxlen=16))
        ring.appendleft(event)

    def _hydrate_from_audit_once(self) -> None:
        with self._lock:
            if self._audit_hydrated:
                return
            self._audit_hydrated = True
        if self.board is None or not getattr(self.board, "dir", None):
            return
        try:
            res = mcp_audit.get_store(self.board).query_logs(page=1, page_size=50)
            items = list(res.get("items") or [])
        except Exception:
            return
        # query_logs returns newest first; iterate oldest->newest to build intervals accurately
        for row in reversed(items):
            ts = float(row.get("tsEpoch") or 0.0)
            if ts <= 0:
                continue
            actor = str(row.get("actor") or "").strip()
            cname = str(row.get("clientName") or "").strip()
            akey = self._agent_key(actor, cname)
            tool = str(row.get("tool") or "").strip()
            kind = _classify_mcp_tool(tool)
            target = str(row.get("path") or "").strip()
            ev = {
                "ts": ts,
                "channel": "mcp",
                "kind": kind,
                "tool": tool,
                "client": cname,
                "actor": actor,
                "project": str(row.get("project") or ""),
                "target": target,
                "taskId": None,
                "ok": bool(row.get("ok", True)),
                "durationMs": float(row.get("durationMs") or 0.0),
                "label": f"MCP {tool}" + (f" · {Path(target).name}" if target else ""),
            }
            with self._lock:
                self._record_agent_event_locked(akey, ts, ev)

    def _match_active_task_ids(self, *, agent: str, client_name: str, project: str, target: str, explicit_tid: int | None) -> list[int]:
        if self.board is None:
            return [explicit_tid] if explicit_tid else []
        try:
            tasks = list(self.board.state.get("tasks") or [])
        except Exception:
            return [explicit_tid] if explicit_tid else []

        active = [t for t in tasks if t.get("status") == "active"]
        if explicit_tid:
            for t in active:
                if int(t.get("id") or 0) == explicit_tid:
                    return [explicit_tid]

        a_low = str(agent or "").strip().lower()
        c_low = str(client_name or "").strip().lower()
        fam = client_family.client_family(c_low, actor=a_low)
        target_norm = str(target or "").replace("\\", "/").lower()
        proj_norm = str(project or "").strip()

        scored: list[tuple[int, int]] = []
        for t in active:
            tid = int(t.get("id") or 0)
            if not tid:
                continue
            t_agent = str(t.get("agent") or "").strip().lower()
            t_proj = str(t.get("project") or "")
            t_fam = client_family.client_family(
                t.get("active_harness") or (t.get("client") or {}).get("harness"),
                actor=t_agent,
            )
            score = 0
            if a_low and t_agent == a_low:
                score += 10
            elif fam != "other" and t_fam == fam and (t_agent.endswith("-mcp") or "mcp" in a_low):
                score += 4
            if score == 0:
                continue
            if proj_norm and t_proj == proj_norm:
                score += 3
            if target_norm:
                for sp in (t.get("scope") or []):
                    sp_norm = str(sp).replace("\\", "/").lower()
                    if sp_norm and (sp_norm in target_norm or target_norm in sp_norm):
                        score += 5
                        break
            scored.append((score, tid))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored:
            return []
        same_agent_count = sum(1 for t in active if str(t.get("agent") or "").strip().lower() == a_low)
        if same_agent_count > 1:
            matched = [tid for sc, tid in scored if sc >= 15]
            return matched[:2]
        top_score = scored[0][0]
        return [tid for sc, tid in scored if sc == top_score][:2]

    def _auto_beat_task(self, tid: int, now: float, *, kind: str, detail: str = "") -> None:
        if self.board is None or not tid:
            return
        with self._lock:
            last_beat = self._task_auto_beat.get(tid, 0.0)
            if now - last_beat < _AUTO_BEAT_COOLDOWN:
                return
            self._task_auto_beat[tid] = now
            prev_ts = None
            ring = self._task_intervals.setdefault(tid, deque(maxlen=24))
            # record interval if we have prior snapshot
            if tid in self._snapshot_cache:
                prev_at = float(self._snapshot_cache[tid].get("lastSignalEpoch") or 0.0)
                if prev_at > 0:
                    prev_ts = prev_at
            if prev_ts is not None and 2.0 <= (now - prev_ts) <= 600.0:
                ring.append(now - prev_ts)

        should_persist = False
        with self.board.lock:
            t = self.board._find(tid)
            if not t or t.get("status") != "active":
                return
            t["beat_at"] = now
            t["updated_at"] = now
            expires = float(t.get("expires_at") or 0.0)
            if expires - now < 900.0:
                ttl_sec = max(1800.0, float(t.get("ttl") or 60) * 60.0)
                t["expires_at"] = max(expires, now + ttl_sec)
            with self._lock:
                last_p = self._task_auto_persist.get(tid, 0.0)
                if now - last_p >= _AUTO_BEAT_PERSIST_COOLDOWN:
                    self._task_auto_persist[tid] = now
                    should_persist = True
            if should_persist:
                try:
                    self.board._save(event_type="auto_beat", task_id=tid, actor=t.get("agent") or "liveness",
                                     payload={"kind": kind, "detail": detail[:120]})
                except Exception:
                    pass

    def _publish_delta(self, tid: int, lv: dict[str, Any], now: float) -> None:
        bus = getattr(self.board, "stream_bus", None)
        if bus is None:
            return
        sig = (lv.get("state"), lv.get("activeTool"), lv.get("activeFile"), int(lv.get("score") or 0) // 5)
        with self._lock:
            prev_sig = self._last_delta_sig.get(tid)
            last_push = self._task_delta_push.get(tid, 0.0)
            if prev_sig == sig and (now - last_push) < 20.0:
                return
            if (now - last_push) < _DELTA_PUSH_COOLDOWN and prev_sig == sig:
                return
            self._last_delta_sig[tid] = sig
            self._task_delta_push[tid] = now
        try:
            bus.publish(
                "liveness_delta",
                f"task:{tid}",
                {"taskId": tid, "liveness": compact_liveness(lv), "stale": not lv.get("working") and lv.get("state") in ("suspected", "offline")},
            )
        except Exception:
            pass

    def on_mcp_call_start(
        self,
        *,
        session_id: str = "",
        agent: str = "",
        client_name: str = "",
        tool: str = "",
        arguments: dict[str, Any] | None = None,
        project: str = "",
    ) -> str:
        now = _now()
        call_id = uuid.uuid4().hex[:12]
        akey = self._agent_key(agent, client_name)
        kind = _classify_mcp_tool(tool)
        target, explicit_tid = _extract_mcp_target(arguments)
        ev = {
            "ts": now,
            "channel": "mcp",
            "kind": kind,
            "tool": tool,
            "client": client_name,
            "actor": agent,
            "project": project,
            "target": target,
            "taskId": explicit_tid,
            "inFlight": True,
            "label": f"MCP {tool}" + (f" · {Path(target).name}" if target else ""),
        }
        with self._lock:
            self._in_flight[call_id] = {
                "callId": call_id,
                "sessionId": session_id,
                "agentKey": akey,
                "agent": agent,
                "clientName": client_name,
                "tool": tool,
                "kind": kind,
                "target": target,
                "project": project,
                "taskId": explicit_tid,
                "startedAt": now,
            }
            self._record_agent_event_locked(akey, now, ev)
        for tid in self._match_active_task_ids(agent=agent, client_name=client_name, project=project, target=target, explicit_tid=explicit_tid):
            self._auto_beat_task(tid, now, kind=kind, detail=ev["label"])
            lv = self._quick_evaluate_task_id(tid, now)
            if lv:
                self._publish_delta(tid, lv, now)
        return call_id

    def on_mcp_call_end(self, call_id: str, *, ok: bool = True, duration_ms: float = 0.0, detail: str = "") -> None:
        if not call_id:
            return
        now = _now()
        with self._lock:
            rec = self._in_flight.pop(call_id, None)
            if not rec:
                return
            akey = rec["agentKey"]
            self._agent_last_ts[akey] = now
            for ev in self._agent_events.get(akey, ()):
                if ev.get("inFlight") and ev.get("tool") == rec["tool"]:
                    ev["inFlight"] = False
                    ev["ok"] = bool(ok)
                    ev["durationMs"] = round(float(duration_ms), 1)
                    ev["endedAt"] = now
                    break
        for tid in self._match_active_task_ids(
            agent=rec["agent"], client_name=rec["clientName"],
            project=rec["project"], target=rec["target"], explicit_tid=rec["taskId"],
        ):
            lv = self._quick_evaluate_task_id(tid, now)
            if lv:
                self._publish_delta(tid, lv, now)

    def on_mcp_rpc(self, *, session_id: str = "", agent: str = "", client_name: str = "", method: str = "", project: str = "") -> None:
        now = _now()
        akey = self._agent_key(agent, client_name)
        with self._lock:
            if session_id:
                self._session_rpc[session_id] = {
                    "agentKey": akey, "agent": agent, "clientName": client_name,
                    "method": method, "project": project, "ts": now,
                }
            prev = self._agent_last_ts.get(akey)
            if prev is None or now > prev:
                if prev is not None and 2.0 <= (now - prev) <= 600.0:
                    self._agent_intervals.setdefault(akey, deque(maxlen=24)).append(now - prev)
                self._agent_last_ts[akey] = now

    def on_mcp_sse(self, *, session_id: str = "", agent: str = "", client_name: str = "", connected: bool = True) -> None:
        if not session_id:
            return
        now = _now()
        akey = self._agent_key(agent, client_name)
        with self._lock:
            entry = self._session_sse.setdefault(session_id, {
                "agentKey": akey, "agent": agent, "clientName": client_name, "count": 0, "ts": now,
            })
            entry["count"] = max(0, int(entry.get("count") or 0) + (1 if connected else -1))
            entry["ts"] = now
            if entry["count"] == 0 and not connected:
                self._session_sse.pop(session_id, None)

    def record_heartbeat_meta(
        self,
        task_id: int,
        *,
        phase: str = "",
        activity: str = "",
        files: Any = None,
        progress: Any = None,
        now: float | None = None,
    ) -> None:
        ts = float(now if now is not None else _now())
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return
        clean_files: list[str] = []
        if isinstance(files, (list, tuple)):
            clean_files = [str(f).strip()[:160] for f in files[:8] if str(f).strip()]
        prog_val: int | None = None
        if progress is not None and not isinstance(progress, bool):
            try:
                prog_val = max(0, min(100, int(progress)))
            except (TypeError, ValueError):
                pass
        with self._lock:
            self._task_hb_meta[tid] = {
                "phase": str(phase or "").strip().lower()[:32],
                "activity": str(activity or "").strip()[:240],
                "files": clean_files,
                "progress": prog_val,
                "ts": ts,
            }

    def _quick_evaluate_task_id(self, tid: int, now: float) -> dict[str, Any] | None:
        if self.board is None:
            return None
        try:
            with self.board.lock:
                t = self.board._find(tid)
                task_copy = dict(t) if t else None
        except Exception:
            return None
        if not task_copy:
            return None
        lv = self.evaluate_task(task_copy, now=now, probe_ctx={})
        with self._lock:
            self._snapshot_cache[tid] = lv
        return lv

    # ---------------- Background Sensors (run outside board.lock) ----------------

    def _running_procs_cached(self, running_procs: set[str] | None, now: float) -> set[str]:
        if running_procs is not None:
            return running_procs
        with self._lock:
            ts, cached = self._procs_cache
            if now - ts <= _PROCS_CACHE_TTL and cached:
                return set(cached)
        try:
            procs = set(client_launcher.running_process_names())
        except Exception:
            procs = set()
        with self._lock:
            self._procs_cache = (now, procs)
        return procs

    def _probe_fs_mutation(self, task: dict[str, Any], project_roots: dict[str, Path], now: float) -> dict[str, Any]:
        tid = int(task.get("id") or 0)
        wt = str(task.get("worktree") or "").strip()
        root: Path | None = None
        if wt:
            cand = Path(wt)
            if cand.exists():
                root = cand
        if root is None:
            proj = str(task.get("project") or getattr(self.board, "default_project", "") or "")
            root = project_roots.get(proj) or Path(getattr(self.board, "repo_root", ".") or ".")

        scope_entries = [str(s).strip() for s in (task.get("scope") or []) if str(s).strip()]
        if not scope_entries and wt:
            scope_entries = ["."]

        new_sig: dict[str, tuple[int, int]] = {}
        latest_mtime = 0.0
        latest_file = ""

        def _visit(path: Path, rel_base: str, depth: int) -> None:
            nonlocal latest_mtime, latest_file
            if len(new_sig) >= _FS_MAX_FILES or depth > _FS_MAX_DEPTH:
                return
            try:
                st = path.stat()
            except OSError:
                return
            if path.is_file():
                key = rel_base.replace("\\", "/")
                sig = (int(st.st_mtime_ns), int(st.st_size))
                new_sig[key] = sig
                mt = float(st.st_mtime)
                if mt > latest_mtime:
                    latest_mtime = mt
                    latest_file = key
                return
            if path.is_dir():
                try:
                    with os.scandir(path) as it:
                        for entry in it:
                            if len(new_sig) >= _FS_MAX_FILES:
                                break
                            if entry.name in _SKIP_DIRS:
                                continue
                            sub_rel = f"{rel_base}/{entry.name}" if rel_base and rel_base != "." else entry.name
                            if entry.is_file(follow_symlinks=False):
                                try:
                                    est = entry.stat(follow_symlinks=False)
                                    sig = (int(est.st_mtime_ns), int(est.st_size))
                                    key = sub_rel.replace("\\", "/")
                                    new_sig[key] = sig
                                    mt = float(est.st_mtime)
                                    if mt > latest_mtime:
                                        latest_mtime = mt
                                        latest_file = key
                                except OSError:
                                    pass
                            elif entry.is_dir(follow_symlinks=False) and depth < _FS_MAX_DEPTH:
                                _visit(Path(entry.path), sub_rel, depth + 1)
                except OSError:
                    pass

        for rel in scope_entries[:16]:
            target = (root / rel) if not Path(rel).is_absolute() else Path(rel)
            if target.exists():
                _visit(target, rel, 0)

        # Also check .git/index & .git/HEAD mtime for git commits/staging
        for gfile in ("index", "HEAD"):
            gp = root / ".git" / gfile
            if gp.is_file():
                try:
                    gst = gp.stat()
                    new_sig[f".git/{gfile}"] = (int(gst.st_mtime_ns), int(gst.st_size))
                except OSError:
                    pass

        delta_files: list[str] = []
        with self._lock:
            prev_sig = self._task_last_fs_sig.get(tid)
            if prev_sig is not None:
                for k, v in new_sig.items():
                    if prev_sig.get(k) != v and not k.startswith(".git/"):
                        delta_files.append(k)
            self._task_last_fs_sig[tid] = new_sig
            prev_state = self._task_fs_state.get(tid) or {}
            last_change_at = float(prev_state.get("lastChangeAt") or 0.0)
            last_file = str(prev_state.get("lastFile") or latest_file or "")
            if delta_files:
                last_change_at = now
                last_file = delta_files[0]
            elif latest_mtime > 0 and (now - latest_mtime) <= 30.0 and latest_mtime > last_change_at:
                last_change_at = latest_mtime
                last_file = latest_file
            elif last_change_at == 0.0 and latest_mtime > 0:
                created = float(task.get("created_at") or 0.0)
                if latest_mtime >= created - 2.0:
                    last_change_at = latest_mtime
                    last_file = latest_file
            self._task_fs_state[tid] = {"lastChangeAt": last_change_at, "lastFile": last_file}

        if delta_files:
            self._auto_beat_task(tid, now, kind="editing", detail=f"文件改动 {delta_files[0]}")

        return {
            "lastChangeAt": last_change_at,
            "lastFile": last_file,
            "deltaCount": len(delta_files),
            "scanned": len(new_sig),
        }

    def _tail_peek_jsonl(self, path: Path, mtime: float, size: int) -> dict[str, Any]:
        """O(1) 4KB tail peek on JSONL session transcript to infer thinking vs editing vs idle_waiting."""
        key = str(path)
        with self._lock:
            prev_size = self._task_transcript_size.get(key)
            self._task_transcript_size[key] = size
        grew = prev_size is not None and size > prev_size

        tail_text = ""
        try:
            with path.open("rb") as f:
                if size > 4096:
                    f.seek(size - 4096)
                tail_text = f.read(4096).decode("utf-8", errors="replace")
        except OSError:
            return {"microState": "thinking" if grew else "", "grew": grew, "tailText": ""}

        last_row: dict[str, Any] | None = None
        for line in reversed(tail_text.splitlines()):
            s = line.strip()
            if not s or not s.startswith("{"):
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    last_row = obj
                    break
            except ValueError:
                continue

        micro = ""
        detail = ""
        if last_row:
            tools = last_row.get("tool_calls") or last_row.get("toolCalls")
            role = str(last_row.get("role") or last_row.get("type") or "").lower()
            has_think = bool(last_row.get("thinking") or last_row.get("reasoning") or last_row.get("thought"))
            if isinstance(tools, list) and tools:
                first_t = tools[0] if isinstance(tools[0], dict) else {}
                tname = str(first_t.get("name") or first_t.get("tool") or "").strip()
                micro = _classify_mcp_tool(tname) if tname else "executing"
                detail = f"工具调用 {tname}" if tname else "工具调用中"
            elif has_think:
                micro = "thinking"
                detail = "模型推理/思考中"
            elif role in ("user", "tool", "tool_result"):
                micro = "thinking"
                detail = "等待模型生成下一步"
            elif role in ("assistant", "model"):
                if grew:
                    micro = "thinking"
                    detail = "流式输出中"
                else:
                    micro = "idle_waiting"
                    detail = "本轮已回复，等待下一指令"

        return {"microState": micro, "detail": detail, "grew": grew, "tailText": tail_text.lower()}

    def _probe_transcripts_for_family(
        self,
        fam: str,
        now: float,
        home_override: Path | str | None = None,
    ) -> list[dict[str, Any]]:
        if home_override is None:
            with self._lock:
                cached = self._transcript_cache.get(fam)
                if cached and (now - cached[0]) <= _TRANSCRIPT_CACHE_TTL:
                    return cached[1]

        roots = session_discovery._default_roots() if home_override is None else {
            "antigravity": Path(home_override) / ".gemini" / "antigravity" / "brain",
            "agy": Path(home_override) / ".gemini" / "antigravity-cli" / "brain",
            "gemini_cli": Path(home_override) / ".gemini" / "tmp",
            "codex": Path(home_override) / ".codex" / "sessions",
            "claude": Path(home_override) / ".claude" / "projects",
            "devin_db": Path(home_override) / "Devin" / "cli" / "sessions.db",
            "opencode_db": Path(home_override) / "opencode" / "opencode.db",
            "workbuddy_db": Path(home_override) / ".workbuddy" / "workbuddy.db",
            "codebuddy": Path(home_override) / ".codebuddy" / "projects",
        }

        candidates: list[tuple[float, Path, int]] = []
        if fam in ("antigravity", "agy"):
            base = roots.get(fam)
            if base and base.is_dir():
                try:
                    for sub in base.iterdir():
                        if not sub.is_dir():
                            continue
                        tp = sub / ".system_generated" / "logs" / "transcript.jsonl"
                        if tp.is_file():
                            st = tp.stat()
                            candidates.append((float(st.st_mtime), tp, int(st.st_size)))
                except OSError:
                    pass
        elif fam in ("codex", "claude", "gemini_cli", "codebuddy"):
            base = roots.get(fam)
            if base and base.is_dir():
                try:
                    for root_dir, _dirs, files in os.walk(base):
                        for fn in files:
                            if fn.endswith(".jsonl") or fn.endswith(".json"):
                                p = Path(root_dir) / fn
                                st = p.stat()
                                candidates.append((float(st.st_mtime), p, int(st.st_size)))
                            if len(candidates) >= 60:
                                break
                        if len(candidates) >= 60:
                            break
                except OSError:
                    pass
        elif fam in ("devin", "opencode", "workbuddy"):
            db_key = f"{fam}_db"
            dbp = roots.get(db_key)
            if dbp and dbp.is_file():
                for p in (dbp, dbp.with_name(dbp.name + "-wal")):
                    if p.is_file():
                        try:
                            st = p.stat()
                            candidates.append((float(st.st_mtime), p, int(st.st_size)))
                        except OSError:
                            pass

        candidates.sort(key=lambda x: -x[0])
        out: list[dict[str, Any]] = []
        for mt, path, sz in candidates[:3]:
            if path.suffix in (".jsonl", ".json"):
                peek = self._tail_peek_jsonl(path, mt, sz)
            else:
                peek = {"microState": "thinking" if (now - mt) <= 30.0 else "", "detail": "本地会话库有写入", "grew": False, "tailText": ""}
            out.append({"path": str(path), "mtime": mt, "size": sz, **peek})

        if home_override is None:
            with self._lock:
                self._transcript_cache[fam] = (now, out)
        return out

    def collect_liveness_snapshot(
        self,
        *,
        force: bool = False,
        now: float | None = None,
        home_override: Path | str | None = None,
        pid_alive_fn=None,
        running_procs: set[str] | None = None,
    ) -> dict[int, dict[str, Any]]:
        self._hydrate_from_audit_once()
        cur = float(now if now is not None else _now())
        with self._lock:
            if not force and self._snapshot_cache and (cur - self._snapshot_at) <= _SNAP_CACHE_TTL:
                return dict(self._snapshot_cache)

        try:
            with self.board.lock:
                active_tasks = [dict(t) for t in (self.board.state.get("tasks") or []) if t.get("status") == "active"]
        except Exception:
            active_tasks = []

        if not active_tasks:
            with self._lock:
                self._snapshot_cache = {}
                self._snapshot_at = cur
            return {}

        try:
            active_runs = {int(r.get("taskId") or r.get("task_id") or 0): r for r in (self.board.storage.active_runs() or [])}
        except Exception:
            active_runs = {}

        project_roots = auto_heal._project_roots_map(self.board)
        procs = self._running_procs_cached(running_procs, cur)
        pid_fn = pid_alive_fn or default_pid_alive

        # Group active tasks by client family and exact agent to match transcripts & MCP events cleanly
        fam_counts: dict[str, int] = {}
        agent_counts: dict[str, int] = {}
        task_fams: dict[int, str] = {}
        for t in active_tasks:
            tid = int(t.get("id") or 0)
            ag_low = str(t.get("agent") or "").strip().lower()
            agent_counts[ag_low] = agent_counts.get(ag_low, 0) + 1
            fam = client_family.client_family(
                t.get("active_harness") or (t.get("client") or {}).get("harness"),
                actor=t.get("agent"),
            )
            task_fams[tid] = fam
            fam_counts[fam] = fam_counts.get(fam, 0) + 1

        results: dict[int, dict[str, Any]] = {}
        for t in active_tasks:
            tid = int(t.get("id") or 0)
            fs_info = self._probe_fs_mutation(t, project_roots, cur)
            fam = task_fams.get(tid, "other")
            transcripts = self._probe_transcripts_for_family(fam, cur, home_override=home_override)
            matched_tr = None
            if transcripts:
                proj_low = str(t.get("project") or "").lower()
                wt_low = Path(str(t.get("worktree") or "")).name.lower()
                scope_names = [Path(str(s)).name.lower() for s in (t.get("scope") or [])[:4] if s]
                for tr in transcripts:
                    tail = tr.get("tailText") or ""
                    if (wt_low and wt_low in tail) or (f"#{tid}" in tail) or any(sn and sn in tail for sn in scope_names):
                        matched_tr = tr
                        break
                if matched_tr is None and fam_counts.get(fam, 0) == 1:
                    first_tr = transcripts[0]
                    if not proj_low or proj_low in (first_tr.get("tailText") or "") or not first_tr.get("tailText"):
                        matched_tr = first_tr

            probe_ctx = {
                "activeRun": active_runs.get(tid),
                "fsInfo": fs_info,
                "transcript": matched_tr,
                "runningProcs": procs,
                "pidAliveFn": pid_fn,
                "multiTaskSameAgent": agent_counts.get(str(t.get("agent") or "").strip().lower(), 0) > 1,
            }
            lv = self.evaluate_task(t, now=cur, probe_ctx=probe_ctx)
            results[tid] = lv
            self._publish_delta(tid, lv, cur)

        with self._lock:
            self._snapshot_cache = dict(results)
            self._snapshot_at = cur
        return results

    def evaluate_task(self, task: dict[str, Any], *, now: float | None = None, probe_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
        self._hydrate_from_audit_once()
        cur = float(now if now is not None else _now())
        tid = int(task.get("id") or 0)
        agent = str(task.get("agent") or "").strip()
        client = task.get("client") or {}
        harness = str(task.get("active_harness") or client.get("harness") or "").strip()
        fam = client_family.client_family(harness, actor=agent)
        is_remote_mcp = agent.lower().endswith("-mcp") or "mcp" in agent.lower()
        pctx = probe_ctx or {}

        # 1) Hard dead PID veto
        pid = task.get("pid")
        task_host = str(task.get("host") or HOST)
        pid_fn = pctx.get("pidAliveFn") or default_pid_alive
        pid_state = "unknown"
        if pid and task_host == HOST:
            try:
                alive = bool(pid_fn(pid))
            except Exception:
                alive = True
            pid_state = "alive" if alive else "dead"
            if not alive:
                return self._build_result(
                    task_id=tid,
                    task_status=str(task.get("status") or ""),
                    state="offline", score=0, phi=9.0, confidence=99, evidence="实测",
                    last_signal_ts=float(task.get("beat_at") or task.get("updated_at") or cur),
                    cur=cur, primary="process",
                    headline=f"绑定进程 PID {pid} 已退出",
                    signals=[{"channel": "process", "label": "进程存活", "status": "offline", "ageSec": 0, "detail": f"PID {pid} 已退出", "active": False}],
                )

        # 2) Gather 6 channels
        # S1: Managed Run / ACP Chat
        active_run = pctx.get("activeRun")
        run_ts = 0.0
        run_detail = "无托管运行"
        if active_run:
            run_ts = float(active_run.get("updated_at") or active_run.get("started_at") or cur)
            run_detail = f"Run #{active_run.get('id')} ({active_run.get('status')})"

        # S2: MCP In-flight, recent calls, SSE streams
        if "multiTaskSameAgent" in pctx:
            multi_task = bool(pctx.get("multiTaskSameAgent"))
        else:
            try:
                ag_low = agent.lower()
                multi_task = sum(1 for t in (self.board.state.get("tasks") or []) if t.get("status") == "active" and str(t.get("agent") or "").strip().lower() == ag_low) > 1
            except Exception:
                multi_task = False

        with self._lock:
            in_flight_hits = [
                rec for rec in self._in_flight.values()
                if _mcp_event_matches_task(rec, task, tid, agent, fam, is_remote_mcp, multi_task)
            ]
            ev_candidates: list[dict[str, Any]] = []
            for akey, ring in self._agent_events.items():
                if akey == agent or (is_remote_mcp and fam != "other" and client_family.client_family(akey, actor=akey) == fam):
                    for ev in ring:
                        if _mcp_event_matches_task(ev, task, tid, agent, fam, is_remote_mcp, multi_task):
                            ev_candidates.append(ev)
            ev_candidates.sort(key=lambda e: -float(e.get("ts") or 0.0))

            sse_count = sum(
                int(s.get("count") or 0) for s in self._session_sse.values()
                if s.get("agent") == agent or (is_remote_mcp and fam != "other" and client_family.client_family(s.get("clientName"), actor=s.get("agent")) == fam)
            )
            rpc_ts = 0.0 if multi_task else max(
                [float(r.get("ts") or 0.0) for r in self._session_rpc.values()
                 if r.get("agent") == agent or (is_remote_mcp and fam != "other" and client_family.client_family(r.get("clientName"), actor=r.get("agent")) == fam)] or [0.0]
            )
            hb_meta = dict(self._task_hb_meta.get(tid) or {})
            intervals = list(self._task_intervals.get(tid) or ()) + list(self._agent_intervals.get(agent) or ())

        latest_mcp = ev_candidates[0] if ev_candidates else None
        mcp_ts = float(latest_mcp.get("ts") or 0.0) if latest_mcp else 0.0
        mcp_ts = max(mcp_ts, rpc_ts)
        mcp_connected = bool(sse_count > 0 or in_flight_hits or (mcp_ts > 0 and cur - mcp_ts <= 180.0))

        # S3: Filesystem / Worktree Mutation
        fs_info = pctx.get("fsInfo") or {}
        fs_ts = float(fs_info.get("lastChangeAt") or 0.0)
        fs_file = str(fs_info.get("lastFile") or "")

        # S4: Native Client Transcript
        tr = pctx.get("transcript") or {}
        tr_ts = float(tr.get("mtime") or 0.0)
        tr_micro = str(tr.get("microState") or "")

        # S5: Process / IDE status
        procs = pctx.get("runningProcs") or set()
        ide_running = False
        if fam in client_launcher.IDE_SPECS:
            try:
                ide_running = bool(client_launcher.detect_ide_status(fam, running_procs=procs).get("running"))
            except Exception:
                ide_running = False

        # S6: Explicit Board Beat & Metadata
        beat_at = float(task.get("beat_at") or task.get("updated_at") or task.get("created_at") or cur)
        hb_ts = max(beat_at, float(hb_meta.get("ts") or 0.0))

        # Combine timestamps & compute Bayesian Log-Normal Phi-Accrual
        signal_times = [ts for ts in (run_ts, mcp_ts, fs_ts, tr_ts, hb_ts) if ts > 0]
        last_signal_ts = max(signal_times) if signal_times else beat_at
        silence_sec = max(0.0, cur - last_signal_ts)
        phi_res = compute_phi_accrual(
            silence_sec, intervals, is_remote_mcp=is_remote_mcp, sse_connected=(sse_count > 0)
        )

        # Priority Decision Fusion
        active_tool = ""
        active_file = fs_file
        primary = "heartbeat"
        headline = ""
        state = "active"
        evidence = "日志"
        conf = 82

        if in_flight_hits:
            hit = in_flight_hits[0]
            state = hit["kind"]
            active_tool = hit["tool"]
            active_file = hit["target"] or fs_file
            primary = "mcp"
            headline = f"MCP 调用中: {active_tool}" + (f" · {Path(active_file).name}" if active_file else "")
            evidence = "实测"
            conf = 99
            phi_res["score"] = 100
        elif active_run:
            state = "executing"
            primary = "run"
            headline = run_detail
            evidence = "实测"
            conf = 98
            phi_res["score"] = max(phi_res["score"], 96)
        elif fs_ts > 0 and (cur - fs_ts) <= 30.0:
            state = "editing"
            primary = "fs_mutation"
            headline = f"文件改动: {Path(fs_file).name}" if fs_file else "工作区文件持续变更"
            evidence = "实测"
            conf = 96
            phi_res["score"] = max(phi_res["score"], 95)
        elif tr_ts > 0 and (cur - tr_ts) <= 45.0 and tr_micro in ("editing", "executing", "reading", "thinking"):
            state = tr_micro
            primary = "transcript"
            headline = str(tr.get("detail") or "本地会话流活跃")
            evidence = "实测"
            conf = 92
            phi_res["score"] = max(phi_res["score"], 90)
        elif mcp_ts > 0 and (cur - mcp_ts) <= 120.0:
            # Post-tool LLM thinking window!
            if (cur - mcp_ts) <= 15.0 and latest_mcp:
                state = latest_mcp.get("kind") or "reading"
                active_tool = str(latest_mcp.get("tool") or "")
                active_file = str(latest_mcp.get("target") or fs_file)
                headline = f"刚完成 {active_tool}，继续处理中"
            else:
                state = "thinking"
                active_tool = str((latest_mcp or {}).get("tool") or "")
                headline = f"MCP 推理窗口 ({active_tool} 后 {_fmt_age(cur - mcp_ts)})" if active_tool else "MCP 推理思考中"
            primary = "mcp"
            evidence = "实测"
            conf = 88
        elif tr_ts > 0 and (cur - tr_ts) <= 120.0 and tr_micro == "thinking":
            state = "thinking"
            primary = "transcript"
            headline = str(tr.get("detail") or "模型推理中")
            evidence = "实测"
            conf = 86
        elif hb_meta.get("phase") and (cur - float(hb_meta.get("ts") or 0.0)) <= 240.0:
            ph = hb_meta["phase"]
            state = ph if ph in STATES else "thinking"
            primary = "heartbeat"
            headline = hb_meta.get("activity") or f"阶段: {ph}"
            evidence = "日志"
            conf = 84
        elif (cur - beat_at) <= 90.0:
            state = "active"
            primary = "heartbeat"
            headline = f"任务续租活跃 ({_fmt_age(cur - beat_at)})"
            evidence = "日志"
            conf = 82
        elif tr_micro == "idle_waiting" and tr_ts > 0 and silence_sec > 45.0:
            state = "quiet"
            primary = "transcript"
            headline = "会话已回复，等待下一轮指令"
            evidence = "实测"
            conf = 86
        else:
            band = phi_res["band"]
            if band == "healthy":
                state = "thinking" if (mcp_connected or ide_running) else "active"
                headline = "深度思考/长耗时处理中" if state == "thinking" else f"在线保持 ({_fmt_age(silence_sec)})"
                conf = 76
            elif band == "quiet":
                state = "quiet"
                headline = f"静默 {_fmt_age(silence_sec)} (Φ={phi_res['phi']})"
                conf = 74
            elif band == "suspected":
                state = "suspected"
                headline = f"已静默 {_fmt_age(silence_sec)}，超出常规节奏 (Φ={phi_res['phi']})"
                conf = 82
            else:
                state = "offline"
                headline = f"长时间无信号 ({_fmt_age(silence_sec)}，Φ={phi_res['phi']})"
                conf = 90
            evidence = "代码推断" if band in ("healthy", "quiet") else "日志"

        signals = [
            {
                "channel": "mcp", "label": "MCP 实时流",
                "status": "live" if (in_flight_hits or (mcp_ts > 0 and cur - mcp_ts <= 120)) else ("warm" if sse_count > 0 else "idle"),
                "ageSec": int(cur - mcp_ts) if mcp_ts > 0 else None,
                "detail": (f"调用中 {in_flight_hits[0]['tool']}" if in_flight_hits else (latest_mcp["label"] if latest_mcp else ("SSE 在线" if sse_count > 0 else "无近期调用"))),
                "active": bool(in_flight_hits or (mcp_ts > 0 and cur - mcp_ts <= 120)),
            },
            {
                "channel": "fs_mutation", "label": "文件改动",
                "status": "live" if (fs_ts > 0 and cur - fs_ts <= 30) else ("warm" if fs_ts > 0 and cur - fs_ts <= 180 else "idle"),
                "ageSec": int(cur - fs_ts) if fs_ts > 0 else None,
                "detail": Path(fs_file).name if fs_file else ("无近期改动"),
                "active": bool(fs_ts > 0 and cur - fs_ts <= 30),
            },
            {
                "channel": "transcript", "label": "客户端思考流",
                "status": "live" if (tr_ts > 0 and cur - tr_ts <= 60) else "idle",
                "ageSec": int(cur - tr_ts) if tr_ts > 0 else None,
                "detail": str(tr.get("detail") or ("未匹配本地会话" if not tr else _fmt_age(cur - tr_ts))),
                "active": bool(tr_ts > 0 and cur - tr_ts <= 60 and tr_micro != "idle_waiting"),
            },
            {
                "channel": "run", "label": "后台运行",
                "status": "live" if active_run else "idle",
                "ageSec": int(cur - run_ts) if active_run else None,
                "detail": run_detail,
                "active": bool(active_run),
            },
            {
                "channel": "process", "label": "进程存活",
                "status": "live" if (pid_state == "alive" or ide_running) else ("offline" if pid_state == "dead" else "idle"),
                "ageSec": 0 if (pid_state == "alive" or ide_running) else None,
                "detail": (f"PID {pid} 在线" if pid_state == "alive" else ("IDE 进程在线" if ide_running else "远程/未绑定 PID")),
                "active": bool(pid_state == "alive" or ide_running),
            },
            {
                "channel": "heartbeat", "label": "任务心跳",
                "status": "live" if (cur - hb_ts <= 120) else ("warm" if cur - hb_ts <= 600 else "idle"),
                "ageSec": int(cur - hb_ts),
                "detail": hb_meta.get("activity") or _fmt_age(cur - hb_ts),
                "active": bool(cur - hb_ts <= 120),
            },
        ]

        recent_actions = [
            {
                "ts": _fmt_hms(float(e.get("ts") or 0.0)),
                "ageSec": max(0, int(cur - float(e.get("ts") or cur))),
                "channel": e.get("channel") or "mcp",
                "kind": e.get("kind") or "reading",
                "label": str(e.get("label") or e.get("tool") or "")[:90],
            }
            for e in ev_candidates[:6]
        ]

        return self._build_result(
            task_id=tid,
            task_status=str(task.get("status") or ""),
            state=state,
            score=phi_res["score"],
            phi=phi_res["phi"],
            confidence=conf,
            evidence=evidence,
            last_signal_ts=last_signal_ts,
            cur=cur,
            primary=primary,
            headline=headline,
            active_tool=active_tool,
            active_file=active_file,
            mcp_connected=mcp_connected,
            sse_streams=sse_count,
            in_flight_count=len(in_flight_hits),
            phase=str(hb_meta.get("phase") or ""),
            progress=hb_meta.get("progress"),
            recent_actions=recent_actions,
            signals=signals,
        )

    def _build_result(
        self,
        *,
        task_id: int = 0,
        task_status: str = "",
        state: str,
        score: int,
        phi: float,
        confidence: int,
        evidence: str,
        last_signal_ts: float,
        cur: float,
        primary: str,
        headline: str,
        active_tool: str = "",
        active_file: str = "",
        mcp_connected: bool = False,
        sse_streams: int = 0,
        in_flight_count: int = 0,
        phase: str = "",
        progress: int | None = None,
        recent_actions: list[dict[str, Any]] | None = None,
        signals: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        meta = STATES.get(state, STATES["active"])
        if task_status in ("done", "abandoned"):
            agent_state = "done"
            working_mode = ""
        elif task_status == "waiting" or "permission" in phase.lower() or "approval" in phase.lower():
            agent_state = "blocked"
            working_mode = ""
        elif state in ("quiet", "suspected", "offline", "silent", "stale") and in_flight_count == 0:
            agent_state = "waiting"
            working_mode = ""
        else:
            agent_state = "working"
            working_mode = "monitoring" if (sse_streams > 0 and in_flight_count == 0 and not active_tool) else ""

        state_started_at = cur
        if task_id > 0:
            with self._lock:
                prev = self._semantic_state_started.get(task_id)
                if prev and prev[0] == agent_state:
                    state_started_at = prev[1]
                else:
                    self._semantic_state_started[task_id] = (agent_state, cur)
                    state_started_at = cur

        return {
            "state": state,
            "agentState": agent_state,
            "workingMode": working_mode,
            "stateStartedAt": round(state_started_at, 3),
            "label": meta["label"],
            "labelEn": meta["labelEn"],
            "working": bool(meta["working"]),
            "score": int(max(0, min(100, score))),
            "phi": float(phi),
            "confidence": int(max(0, min(100, confidence))),
            "evidenceLevel": evidence,
            "lastSignalSec": max(0, int(cur - last_signal_ts)),
            "lastSignalEpoch": round(last_signal_ts, 3),
            "lastSignalAt": _fmt_ts(last_signal_ts),
            "primaryChannel": primary,
            "headline": headline[:140],
            "activeTool": active_tool,
            "activeFile": display_path(active_file)[:120] if active_file else "",
            "mcpConnected": bool(mcp_connected),
            "sseStreams": int(sse_streams),
            "inFlightCount": int(in_flight_count),
            "phase": phase,
            "progress": progress,
            "recentActions": recent_actions or [],
            "signals": signals or [],
        }

    def get_cached(self, tid: int, task_row: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self._lock:
            cached = self._snapshot_cache.get(tid)
            if cached is not None:
                return dict(cached)
        if task_row is not None and task_row.get("status") == "active":
            # Zero-I/O fast fallback on first tick
            return self.evaluate_task(task_row, probe_ctx={})
        return None


_TRACKERS_LOCK = threading.Lock()
_TRACKERS: dict[int, LivenessTracker] = {}


def get_tracker(board: Any) -> LivenessTracker:
    key = id(board) if board is not None else 0
    with _TRACKERS_LOCK:
        tr = _TRACKERS.get(key)
        if tr is None:
            tr = LivenessTracker(board)
            _TRACKERS[key] = tr
        return tr


def compact_liveness(full: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(full, dict):
        return None
    return {
        "state": full.get("state"),
        "label": full.get("label"),
        "labelEn": full.get("labelEn"),
        "working": bool(full.get("working")),
        "score": full.get("score"),
        "phi": full.get("phi"),
        "confidence": full.get("confidence"),
        "evidenceLevel": full.get("evidenceLevel"),
        "lastSignalSec": full.get("lastSignalSec"),
        "lastSignalAt": full.get("lastSignalAt"),
        "primaryChannel": full.get("primaryChannel"),
        "headline": full.get("headline"),
        "activeTool": full.get("activeTool"),
        "activeFile": full.get("activeFile"),
        "mcpConnected": bool(full.get("mcpConnected")),
        "signals": list(full.get("signals") or [])[:4],
    }


def on_mcp_call_start(board: Any, **kwargs) -> str:
    try:
        return get_tracker(board).on_mcp_call_start(**kwargs)
    except Exception:
        return ""


def on_mcp_call_end(board: Any, call_id: str, **kwargs) -> None:
    try:
        get_tracker(board).on_mcp_call_end(call_id, **kwargs)
    except Exception:
        pass


def on_mcp_rpc(board: Any, **kwargs) -> None:
    try:
        get_tracker(board).on_mcp_rpc(**kwargs)
    except Exception:
        pass


def on_mcp_sse(board: Any, **kwargs) -> None:
    try:
        get_tracker(board).on_mcp_sse(**kwargs)
    except Exception:
        pass


def record_heartbeat_meta(board: Any, task_id: Any, **kwargs) -> None:
    try:
        get_tracker(board).record_heartbeat_meta(task_id, **kwargs)
    except Exception:
        pass


def refresh_board_liveness(board: Any, *, force: bool = False, pid_alive_fn=None) -> dict[int, dict[str, Any]]:
    try:
        return get_tracker(board).collect_liveness_snapshot(force=force, pid_alive_fn=pid_alive_fn)
    except Exception:
        return {}


def is_task_verified_working(board: Any, task_id: int) -> bool:
    try:
        lv = get_tracker(board).get_cached(int(task_id))
        return bool(lv and lv.get("working"))
    except Exception:
        return False


def attach_to_task_views(board: Any, views: Any, *, detailed: bool = False) -> None:
    if board is None or not views:
        return
    tracker = get_tracker(board)
    items = views.values() if isinstance(views, dict) else views
    for v in items:
        if not isinstance(v, dict) or v.get("status") != "active":
            continue
        tid = int(v.get("id") or 0)
        lv = tracker.get_cached(tid, task_row=v)
        if not lv:
            continue
        v["liveness"] = lv if detailed else compact_liveness(lv)
        if lv.get("working"):
            v["stale"] = False
        elif lv.get("state") == "offline":
            v["stale"] = True


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    if route != "/_board/api/liveness":
        return None
    if method not in ("GET", "HEAD"):
        return (405, {"Content-Type": "application/json; charset=utf-8"}, b'{"ok":false,"error":"Method not allowed"}')

    force = str((query.get("force") or ["0"])[0]).lower() in ("1", "true")
    tid_raw = str((query.get("taskId") or [""])[0]).strip()
    proj_filter = str(auth.get("project") or "") if auth.get("role") == "project" else str((query.get("project") or [""])[0]).strip()

    tracker = get_tracker(board)
    snap = tracker.collect_liveness_snapshot(force=force)

    if tid_raw:
        try:
            tid = int(tid_raw)
        except (TypeError, ValueError):
            return (400, {"Content-Type": "application/json; charset=utf-8"}, b'{"ok":false,"error":"Invalid taskId"}')
        if auth.get("role") == "project" and not project_access.project_task_owned(board, tid, proj_filter):
            return (403, {"Content-Type": "application/json; charset=utf-8"}, b'{"ok":false,"error":"Forbidden"}')
        lv = snap.get(tid)
        if lv is None:
            with board.lock:
                t = board._find(tid)
                tcopy = dict(t) if t else None
            if not tcopy:
                return (404, {"Content-Type": "application/json; charset=utf-8"}, b'{"ok":false,"error":"Task not found"}')
            lv = tracker.evaluate_task(tcopy, probe_ctx={})
        payload = {"ok": True, "taskId": tid, "liveness": lv}
        return (200, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    with board.lock:
        active_tasks = [
            dict(t) for t in (board.state.get("tasks") or [])
            if t.get("status") == "active" and (not proj_filter or str(t.get("project") or board.default_project) == proj_filter)
        ]

    items = []
    for t in active_tasks:
        tid = int(t.get("id") or 0)
        lv = snap.get(tid) or tracker.evaluate_task(t, probe_ctx={})
        items.append({"taskId": tid, "agent": t.get("agent"), "title": t.get("title"), "liveness": lv})

    payload = {"ok": True, "count": len(items), "items": items}
    return (200, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
