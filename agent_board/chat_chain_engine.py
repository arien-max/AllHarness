"""Durable Conversational Chain & Wait-State Orchestrator for AllHarness AI Chat Console."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any

from . import chat_chain_agent_ops, chat_chain_probes, chat_chain_store, chat_engine_registry, chat_turn_queue

_RUN_STATUS_BY_KIND = {
    "ai_turn": "waiting_turn",
    "shell_exec": "waiting_command",
    "wait_project": "waiting_project",
    "wait_http": "waiting_probe",
    "wait_port": "waiting_probe",
    "wait_file": "waiting_probe",
    "wait_agent": "waiting_agent",
    "dispatch_agent": "waiting_agent",
    "wait_timer": "waiting_timer",
    "human_gate": "waiting_gate",
}

CHAIN_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "cmd_then_ai",
        "title": "命令执行 → 等待返回 → AI 续接处理",
        "titleEn": "Run Command -> Wait -> AI Follow-up",
        "description": "先执行脚本/测试命令并实时监控输出，结束后自动将退出码与日志尾部交由 AI 处理。",
        "descriptionEn": "Execute a shell/test command, stream tail progress, then feed exit code & logs to AI.",
        "steps": [
            {
                "kind": "shell_exec",
                "title": "执行脚本/命令",
                "stepKey": "cmd",
                "config": {"command": "pytest -q", "timeoutSec": 300, "expectExitCode": 0, "onFailure": "stop"},
            },
            {
                "kind": "ai_turn",
                "title": "AI 续接分析/处理",
                "stepKey": "ai_next",
                "config": {"prompt": "请根据上述命令执行结果继续完成下一步工作。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "wait_project_then_ai",
        "title": "等待项目启动健康 → AI 实机验收",
        "titleEn": "Wait Project Healthy -> AI Verification",
        "description": "等待目标项目启动或托管发布完成并探活通过后，自动通知 AI 开始验收或下一步操作。",
        "descriptionEn": "Monitor project startup/deploy readiness, then automatically trigger AI verification.",
        "steps": [
            {
                "kind": "wait_project",
                "title": "等待项目启动健康",
                "stepKey": "proj_ready",
                "config": {"action": "monitor", "intervalSec": 2.0, "timeoutSec": 300, "successThreshold": 1},
            },
            {
                "kind": "ai_turn",
                "title": "AI 实机验收",
                "stepKey": "ai_verify",
                "config": {"prompt": "项目已启动健康就绪，请立即进行验收测试并总结结果。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "dev_test_repair_verify",
        "title": "AI 执行 → 脚本验证（失败自动AI修复） → 等待服务就绪 → AI 终验",
        "titleEn": "AI Dev -> Script Test (Auto AI Repair) -> Wait HTTP -> AI Signoff",
        "description": "完整闭环工作流：脚本失败时自动把错误日志退回 AI 修复再重测（最多 2 轮），通过后等待服务就绪并终验。",
        "descriptionEn": "Closed-loop pipeline: auto-routes test failures to AI for repair (up to 2 rounds), waits HTTP, then signs off.",
        "steps": [
            {
                "kind": "ai_turn",
                "title": "AI 实施开发改动",
                "stepKey": "ai_dev",
                "config": {"prompt": "请按要求完成代码改动。", "injectPrevContext": True},
            },
            {
                "kind": "shell_exec",
                "title": "运行回归测试（失败自动修复）",
                "stepKey": "test_gate",
                "config": {
                    "command": "pytest -q",
                    "timeoutSec": 300,
                    "expectExitCode": 0,
                    "onFailure": "ai_repair",
                    "maxRepairRounds": 2,
                    "repairPrompt": "请根据失败输出定位根因并修复代码，修复完成后简要说明改动。",
                },
            },
            {
                "kind": "wait_http",
                "title": "等待服务 HTTP 就绪",
                "stepKey": "http_ready",
                "config": {"url": "http://127.0.0.1:8080/api/health", "expectStatus": "200", "timeoutSec": 180, "successThreshold": 2},
            },
            {
                "kind": "ai_turn",
                "title": "AI 最终验收总结",
                "stepKey": "ai_final",
                "config": {"prompt": "测试与服务探活均已通过，请输出最终交付验收结论。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "gated_release_chain",
        "title": "AI 拟定方案 → 人工门禁审批 → 脚本执行 → AI 复盘总结",
        "titleEn": "AI Proposal -> Human Gate -> Script Exec -> AI Summary",
        "description": "高风险变更前插入人工审批门禁（支持微调下一步指令），放行后自动执行脚本并总结。",
        "descriptionEn": "Pauses at an interactive human approval gate before executing sensitive scripts.",
        "steps": [
            {
                "kind": "ai_turn",
                "title": "AI 拟定执行方案",
                "stepKey": "ai_plan",
                "config": {"prompt": "请分析当前状态并给出安全可执行的操作方案。", "injectPrevContext": True},
            },
            {
                "kind": "human_gate",
                "title": "人工审批门禁",
                "stepKey": "gate",
                "config": {"prompt": "请确认以上方案无误后放行执行后续脚本（可直接微调下一步指令）。"},
            },
            {
                "kind": "shell_exec",
                "title": "执行受控脚本",
                "stepKey": "exec_cmd",
                "config": {"command": "echo approved", "timeoutSec": 300, "expectExitCode": 0},
            },
            {
                "kind": "ai_turn",
                "title": "AI 复盘总结",
                "stepKey": "ai_summary",
                "config": {"prompt": "请总结本次受控执行的结果与后续注意事项。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "wait_log_then_ai",
        "title": "监听日志/文件就绪信号 → 自动发送下一步指示",
        "titleEn": "Wait Log/File Signal -> AI Next Instruction",
        "description": "持续监听指定日志或文件命中关键正则后，自动把匹配片段喂给 AI 进行下一步处理。",
        "descriptionEn": "Watches a file or log pattern and triggers the next AI prompt as soon as it matches.",
        "steps": [
            {
                "kind": "wait_file",
                "title": "监听日志关键字",
                "stepKey": "log_signal",
                "config": {"path": "logs/app.log", "mode": "regex", "pattern": "Started .* in .* seconds", "timeoutSec": 300},
            },
            {
                "kind": "ai_turn",
                "title": "AI 接续处理",
                "stepKey": "ai_next",
                "config": {"prompt": "目标日志信号已出现，请继续执行后续验证或排查。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "wait_agent_then_ai",
        "title": "等待其他 Agent 完成 → 自动续接大模型处理",
        "titleEn": "Wait Other Agent -> AI Follow-up",
        "description": "零轮询等待指定的 AI 会话、多Agent群聊、Mesh 子任务或任务板任务完成，自动把对方产出注入当前对话继续下一步。",
        "descriptionEn": "Wait for another chat, collaboration room, mesh dispatch, or board task to settle, then feed its output to AI.",
        "steps": [
            {
                "kind": "wait_agent",
                "title": "等待其他 Agent 完成",
                "stepKey": "wait_peer",
                "config": {"targetType": "chat", "targetId": "", "joinMode": "all", "timeoutSec": 1800},
            },
            {
                "kind": "ai_turn",
                "title": "AI 接收产出并推进下一步",
                "stepKey": "ai_next",
                "config": {"prompt": "前置 Agent 任务已完成，请结合其产出结论继续执行下一步。", "injectPrevContext": True},
            },
        ],
    },
    {
        "id": "fanout_subagents_then_synthesize",
        "title": "并行派发多子 Agent → 汇合等待 → 主控汇总",
        "titleEn": "Parallel Subagent Fan-out -> Join -> AI Synthesize",
        "description": "同时向多个异构 CLI/API 子 Agent 派发子任务（支持 worktree 隔离与断线重连），全部汇合后交由主控模型汇总裁定。",
        "descriptionEn": "Fan out 1..6 heterogeneous subagents in parallel, wait for all/any to settle, then synthesize with AI.",
        "steps": [
            {
                "kind": "dispatch_agent",
                "title": "并行派发子 Agent",
                "stepKey": "fanout",
                "config": {
                    "waitMode": "all",
                    "timeoutSec": 1800,
                    "workers": [
                        {"harness": "codex", "name": "worker-1", "permissionMode": "read-only", "spec": "请独立检查并输出可核验结论。"},
                        {"harness": "claude-code", "name": "worker-2", "permissionMode": "read-only", "spec": "请从另一视角独立核查并输出边界风险。"},
                    ],
                },
            },
            {
                "kind": "ai_turn",
                "title": "主控模型汇合裁定",
                "stepKey": "ai_synth",
                "config": {"prompt": "所有子 Agent 已汇合返回，请对比各路证据与分歧并给出最终结论。", "injectPrevContext": True},
            },
        ],
    },
]


@dataclass
class _RunControl:
    run_id: int
    chat_id: int
    thread: threading.Thread | None = None
    step_cancel: threading.Event = field(default_factory=threading.Event)
    run_cancel: threading.Event = field(default_factory=threading.Event)
    pause_req: threading.Event = field(default_factory=threading.Event)
    skip_req: threading.Event = field(default_factory=threading.Event)
    gate_event: threading.Event = field(default_factory=threading.Event)
    wake_event: threading.Event = field(default_factory=threading.Event)
    gate_decision: dict[str, Any] = field(default_factory=dict)
    last_sse_emit: float = 0.0


class ChatChainManager:
    """Thread-safe durable orchestrator for multi-step AI chat chains with wait states."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.storage = board.storage
        self._lock = threading.RLock()
        self._workers: dict[int, _RunControl] = {}
        self._turn_conds: dict[int, threading.Condition] = {}
        self._turn_signals: dict[int, dict[str, Any]] = {}
        self._shutdown_event = threading.Event()
        chat_chain_store.ensure_schema(self.storage)

    def _turn_cond(self, chat_id: int) -> threading.Condition:
        with self._lock:
            cond = self._turn_conds.get(chat_id)
            if cond is None:
                cond = threading.Condition()
                self._turn_conds[chat_id] = cond
            return cond

    def on_chat_turn_finished(self, chat_id: int, *, status: str = "complete", turn_id: str = "", error: str = "") -> None:
        cid = int(chat_id or 0)
        if cid <= 0:
            return
        cond = self._turn_cond(cid)
        with cond:
            self._turn_signals[cid] = {
                "ts": time.monotonic(),
                "status": str(status or "complete"),
                "turnId": str(turn_id or ""),
                "error": str(error or ""),
            }
            cond.notify_all()

    def has_active_run(self, chat_id: int) -> bool:
        return self.get_active_run(chat_id) is not None

    def get_active_run(self, chat_id: int) -> dict[str, Any] | None:
        cid = int(chat_id or 0)
        if cid <= 0:
            return None
        return chat_chain_store.get_active_run_for_chat(self.storage, cid)

    def list_runs(self, *, chat_id: int = 0, active_only: bool = False, limit: int = 30) -> list[dict[str, Any]]:
        return chat_chain_store.list_runs(self.storage, chat_id=chat_id, active_only=active_only, limit=limit)

    def get_run(self, run_id: int, *, include_events: bool = True, event_limit: int = 40) -> dict[str, Any] | None:
        return chat_chain_store.get_run(
            self.storage, int(run_id or 0), include_events=include_events, event_limit=event_limit
        )

    def templates_payload(self) -> dict[str, Any]:
        projects: list[dict[str, Any]] = []
        try:
            for p in self.storage.list_projects() or []:
                projects.append({
                    "key": str(p.get("key") or ""),
                    "label": str(p.get("label") or p.get("key") or ""),
                    "rootPath": str(p.get("root_path") or p.get("rootPath") or ""),
                })
        except Exception:
            projects = []
        return {"ok": True, "templates": CHAIN_TEMPLATES, "projects": projects}

    def _publish_run(self, run: dict[str, Any] | None, *, force: bool = False, ctrl: _RunControl | None = None) -> None:
        if not run:
            return
        now = time.monotonic()
        if not force and ctrl is not None and (now - ctrl.last_sse_emit) < 0.55:
            return
        if ctrl is not None:
            ctrl.last_sse_emit = now
        try:
            chat_turn_queue.publish_chat_delta(
                self.board.chat,
                int(run["chatId"]),
                kind="chain",
                msg_key=f"chain:{int(run['id'])}",
                status=str(run.get("status") or "running"),
                extra={"chain": run},
            )
        except Exception:
            pass

    def _ensure_chat_id(
        self,
        chat_id: int,
        *,
        harness: str = "",
        cwd: str = "",
        project_key: str = "",
        model: str = "",
        actor: str = "operator",
    ) -> int:
        cid = int(chat_id or 0)
        if cid > 0:
            row = self.storage.get_chat_session(cid)
            if not row:
                raise ValueError(f"聊天会话 #{cid} 不存在")
            return cid
        if not str(harness or "").strip():
            raise ValueError("请先选择或创建对话会话，或指定目标客户端 harness")
        opened = self.board.chat.open_chat(
            task_id=0,
            harness=str(harness).strip(),
            cwd=str(cwd or ""),
            model=str(model or ""),
            actor=actor,
            new_session=True,
            project_key=project_key or None,
        )
        return int(opened.get("id") or 0)

    def create_run(
        self,
        *,
        chat_id: int = 0,
        title: str = "",
        steps: list[dict[str, Any]],
        actor: str = "operator",
        auto_start: bool = True,
        harness: str = "",
        cwd: str = "",
        project_key: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        cid = self._ensure_chat_id(
            chat_id, harness=harness, cwd=cwd, project_key=project_key, model=model, actor=actor
        )
        if auto_start:
            existing = self.get_active_run(cid)
            if existing:
                raise ValueError(f"当前会话已有进行中的链路 #{existing['id']}（{existing['status']}），请先等待、取消或向其追加步骤")
        run = chat_chain_store.create_run(
            self.storage,
            cid,
            title=title,
            steps=steps,
            created_by=actor,
            status="running" if auto_start else "draft",
        )
        self._publish_run(run, force=True)
        if auto_start:
            self._spawn_worker(int(run["id"]), cid)
        return self.get_run(int(run["id"])) or run

    def quick_wait_and_send(
        self,
        *,
        chat_id: int = 0,
        wait_step: dict[str, Any],
        next_prompt: str,
        title: str = "",
        actor: str = "operator",
        harness: str = "",
        cwd: str = "",
        project_key: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        clean_prompt = str(next_prompt or "").strip()
        if not clean_prompt:
            raise ValueError("下一步 AI 指示内容不能为空")
        if not isinstance(wait_step, dict):
            raise ValueError("等待条件步骤格式无效")
        steps = [
            wait_step,
            {
                "kind": "ai_turn",
                "title": "自动发送下一步 AI 指示",
                "stepKey": "ai_next",
                "config": {"prompt": clean_prompt, "injectPrevContext": True, "model": str(model or "")},
            },
        ]
        auto_title = str(title or "").strip() or f"{wait_step.get('title') or wait_step.get('kind')} → AI 下一步"
        return self.create_run(
            chat_id=chat_id,
            title=auto_title,
            steps=steps,
            actor=actor,
            auto_start=True,
            harness=harness,
            cwd=cwd,
            project_key=project_key,
            model=model,
        )

    def start_run(self, run_id: int, *, actor: str = "operator") -> dict[str, Any]:
        run = self.get_run(run_id)
        if not run:
            raise ValueError(f"链路 #{run_id} 不存在")
        if run["status"] not in ("draft", "paused", "failed"):
            raise ValueError(f"链路当前状态 {run['status']} 不能重复启动")
        existing = self.get_active_run(int(run["chatId"]))
        if existing and int(existing["id"]) != int(run_id):
            raise ValueError(f"当前会话已有进行中的链路 #{existing['id']}")
        chat_chain_store.record_event(self.storage, int(run_id), "started", f"{actor} 启动链路")
        updated = chat_chain_store.update_run(
            self.storage, int(run_id), status="running", error="", started_at=run.get("startedAt") or time.time()
        )
        self._publish_run(updated, force=True)
        self._spawn_worker(int(run_id), int(run["chatId"]))
        return self.get_run(int(run_id)) or {}

    def pause_run(self, run_id: int, *, actor: str = "operator") -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        if run["status"] in chat_chain_store.TERMINAL_RUN_STATUSES:
            raise ValueError("已结束的链路不能暂停")
        with self._lock:
            ctrl = self._workers.get(rid)
            if ctrl is not None:
                ctrl.pause_req.set()
                ctrl.step_cancel.set()
                ctrl.gate_event.set()
                ctrl.wake_event.set()
        chat_chain_store.record_event(self.storage, rid, "paused", f"{actor} 请求暂停链路")
        updated = chat_chain_store.update_run(self.storage, rid, status="paused")
        self._publish_run(updated, force=True)
        return updated or run

    def resume_run(self, run_id: int, *, actor: str = "operator") -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        if run["status"] in chat_chain_store.TERMINAL_RUN_STATUSES:
            raise ValueError("已结束的链路不能恢复")
        cur_idx = int(run.get("currentStepIndex") or 0)
        steps = run.get("steps") or []
        if 0 <= cur_idx < len(steps) and steps[cur_idx]["status"] in ("failed", "running", "waiting"):
            chat_chain_store.update_step(self.storage, int(steps[cur_idx]["id"]), status="pending", error="", wait_state={})
        chat_chain_store.record_event(self.storage, rid, "resumed", f"{actor} 恢复执行链路")
        updated = chat_chain_store.update_run(self.storage, rid, status="running", error="")
        self._publish_run(updated, force=True)
        self._spawn_worker(rid, int(run["chatId"]))
        return self.get_run(rid) or {}

    def skip_current_step(self, run_id: int, *, reason: str = "", actor: str = "operator") -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        if run["status"] in chat_chain_store.TERMINAL_RUN_STATUSES:
            raise ValueError("已结束的链路不能跳过步骤")
        cur_idx = int(run.get("currentStepIndex") or 0)
        steps = run.get("steps") or []
        if not (0 <= cur_idx < len(steps)):
            raise ValueError("没有可跳过的当前步骤")
        cur_step = steps[cur_idx]
        with self._lock:
            ctrl = self._workers.get(rid)
            if ctrl is not None:
                ctrl.skip_req.set()
                ctrl.step_cancel.set()
                ctrl.gate_event.set()
                ctrl.wake_event.set()
            else:
                chat_chain_store.update_step(
                    self.storage,
                    int(cur_step["id"]),
                    status="skipped",
                    wait_state={},
                    output={"ok": True, "summary": f"已手动跳过（{reason or actor}）"},
                    finished_at=time.time(),
                )
                chat_chain_store.update_run(self.storage, rid, current_step_index=cur_idx + 1, status="running", error="")
                self._spawn_worker(rid, int(run["chatId"]))
        chat_chain_store.record_event(
            self.storage, rid, "step_skipped", f"{actor} 跳过步骤 #{cur_idx + 1}" + (f"：{reason}" if reason else ""),
            step_id=int(cur_step["id"]),
        )
        return self.get_run(rid) or {}

    def retry_step(self, run_id: int, *, step_id: int = 0, actor: str = "operator") -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        with self._lock:
            if rid in self._workers and self._workers[rid].thread and self._workers[rid].thread.is_alive():
                raise ValueError("链路正在运行中，请先暂停后再指定重试")
        steps = run.get("steps") or []
        target = None
        if int(step_id or 0) > 0:
            target = next((s for s in steps if int(s["id"]) == int(step_id)), None)
        else:
            cur_idx = int(run.get("currentStepIndex") or 0)
            if 0 <= cur_idx < len(steps):
                target = steps[cur_idx]
        if not target:
            raise ValueError("未找到可重试的步骤")
        t_idx = int(target["stepIndex"])
        for st in steps:
            if int(st["stepIndex"]) >= t_idx:
                chat_chain_store.update_step(
                    self.storage,
                    int(st["id"]),
                    status="pending",
                    error="",
                    wait_state={},
                    output={},
                    repair_round=0,
                    finished_at=None,
                )
        chat_chain_store.record_event(
            self.storage, rid, "step_retried", f"{actor} 从第 {t_idx + 1} 步重新执行", step_id=int(target["id"])
        )
        updated = chat_chain_store.update_run(
            self.storage, rid, status="running", current_step_index=t_idx, error="", finished_at=None
        )
        self._publish_run(updated, force=True)
        self._spawn_worker(rid, int(run["chatId"]))
        return self.get_run(rid) or {}

    def approve_gate(
        self,
        run_id: int,
        *,
        decision: str = "approve",
        note: str = "",
        override_next_prompt: str = "",
        actor: str = "operator",
    ) -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        if run["status"] != "waiting_gate":
            raise ValueError(f"链路当前状态为 {run['status']}，不在人工审批门禁状态")
        dec = "reject" if str(decision or "approve").strip().lower() in ("reject", "deny", "cancel") else "approve"
        cur_idx = int(run.get("currentStepIndex") or 0)
        steps = run.get("steps") or []
        cur_step = steps[cur_idx] if 0 <= cur_idx < len(steps) else None
        if not cur_step:
            raise ValueError("当前门禁步骤不存在")

        if dec == "approve" and str(override_next_prompt or "").strip():
            for nxt in steps[cur_idx + 1 :]:
                if nxt["kind"] == "ai_turn":
                    cfg = dict(nxt.get("config") or {})
                    cfg["prompt"] = str(override_next_prompt).strip()
                    chat_chain_store.update_step(self.storage, int(nxt["id"]), config=cfg)
                    break

        with self._lock:
            ctrl = self._workers.get(rid)
            if ctrl is not None and ctrl.thread and ctrl.thread.is_alive():
                ctrl.gate_decision = {"decision": dec, "note": str(note or ""), "actor": actor}
                ctrl.gate_event.set()
                return self.get_run(rid) or {}

        if dec == "reject":
            chat_chain_store.update_step(
                self.storage,
                int(cur_step["id"]),
                status="cancelled",
                wait_state={},
                output={"ok": False, "summary": f"人工门禁拒绝（{note or actor}）"},
                finished_at=time.time(),
            )
            chat_chain_store.record_event(self.storage, rid, "gate_rejected", f"{actor} 拒绝放行：{note}", step_id=int(cur_step["id"]))
            updated = chat_chain_store.update_run(self.storage, rid, status="cancelled", finished_at=time.time())
            self._publish_run(updated, force=True)
            return updated or {}

        chat_chain_store.update_step(
            self.storage,
            int(cur_step["id"]),
            status="succeeded",
            wait_state={},
            output={"ok": True, "summary": f"人工门禁已放行（{note or actor}）"},
            finished_at=time.time(),
        )
        chat_chain_store.record_event(self.storage, rid, "gate_approved", f"{actor} 批准放行", step_id=int(cur_step["id"]))
        updated = chat_chain_store.update_run(self.storage, rid, status="running", current_step_index=cur_idx + 1)
        self._publish_run(updated, force=True)
        self._spawn_worker(rid, int(run["chatId"]))
        return self.get_run(rid) or {}

    def cancel_run(self, run_id: int, *, actor: str = "operator") -> dict[str, Any]:
        rid = int(run_id or 0)
        run = self.get_run(rid)
        if not run:
            raise ValueError(f"链路 #{rid} 不存在")
        if run["status"] in chat_chain_store.TERMINAL_RUN_STATUSES:
            return run
        with self._lock:
            ctrl = self._workers.get(rid)
            if ctrl is not None:
                ctrl.run_cancel.set()
                ctrl.step_cancel.set()
                ctrl.gate_event.set()
                ctrl.wake_event.set()
        if run["status"] == "waiting_turn":
            try:
                self.board.chat.cancel(int(run["chatId"]), actor=actor)
            except Exception:
                pass
        cur_idx = int(run.get("currentStepIndex") or 0)
        steps = run.get("steps") or []
        if 0 <= cur_idx < len(steps) and steps[cur_idx]["status"] in ("running", "waiting", "awaiting_gate", "pending"):
            chat_chain_store.update_step(
                self.storage, int(steps[cur_idx]["id"]), status="cancelled", wait_state={}, finished_at=time.time()
            )
        chat_chain_store.record_event(self.storage, rid, "cancelled", f"{actor} 终止链路")
        updated = chat_chain_store.update_run(self.storage, rid, status="cancelled", finished_at=time.time())
        self._publish_run(updated, force=True)
        return updated or {}

    def append_step(self, run_id: int, step_spec: dict[str, Any]) -> dict[str, Any]:
        updated = chat_chain_store.append_step(self.storage, int(run_id), step_spec)
        self._publish_run(updated, force=True)
        return updated

    def update_step(self, run_id: int, step_id: int, patch: dict[str, Any]) -> dict[str, Any]:
        updated = chat_chain_store.update_pending_step(self.storage, int(run_id), int(step_id), patch)
        self._publish_run(updated, force=True)
        return updated

    def delete_step(self, run_id: int, step_id: int) -> dict[str, Any]:
        updated = chat_chain_store.delete_pending_step(self.storage, int(run_id), int(step_id))
        self._publish_run(updated, force=True)
        return updated

    def reorder_steps(self, run_id: int, ordered_step_ids: list[int]) -> dict[str, Any]:
        updated = chat_chain_store.reorder_pending_steps(self.storage, int(run_id), ordered_step_ids)
        self._publish_run(updated, force=True)
        return updated

    def rehydrate_on_boot(self) -> None:
        runs = chat_chain_store.list_recoverable_runs(self.storage)
        for run in runs:
            rid = int(run["id"])
            st = str(run.get("status") or "")
            if st in ("waiting_project", "waiting_probe", "waiting_timer", "waiting_agent"):
                cur_idx = int(run.get("currentStepIndex") or 0)
                steps = run.get("steps") or []
                if 0 <= cur_idx < len(steps):
                    cur_step = steps[cur_idx]
                    if str(cur_step.get("kind") or "") == "dispatch_agent":
                        # 保留已派发的 dispatchIds，重启后直接重新挂载等待而不重复派发
                        chat_chain_store.update_step(
                            self.storage, int(cur_step["id"]), status="pending", wait_state=cur_step.get("waitState") or {}
                        )
                    else:
                        chat_chain_store.update_step(self.storage, int(cur_step["id"]), status="pending", wait_state={})
                chat_chain_store.record_event(self.storage, rid, "rehydrated", f"网关重启后自动恢复中间态监听（{st}）")
                self._spawn_worker(rid, int(run["chatId"]))
            elif st == "waiting_gate":
                chat_chain_store.record_event(self.storage, rid, "rehydrated", "网关重启后继续保持人工审批门禁等待")
            else:
                cur_idx = int(run.get("currentStepIndex") or 0)
                steps = run.get("steps") or []
                msg = "网关重启中断了执行中的子进程或 AI 回合，可一键「重试当前步」或「跳过继续」"
                if 0 <= cur_idx < len(steps) and steps[cur_idx]["status"] in ("running", "waiting"):
                    chat_chain_store.update_step(
                        self.storage, int(steps[cur_idx]["id"]), status="failed", wait_state={}, error=msg
                    )
                chat_chain_store.record_event(self.storage, rid, "interrupted_by_restart", msg)
                chat_chain_store.update_run(self.storage, rid, status="paused", error=msg)
        try:
            from . import collaboration_wait
            collaboration_wait.wait_manager(self.board).rehydrate_on_boot()
        except Exception:
            pass

    def shutdown(self, timeout: float = 2.0) -> None:
        try:
            from . import collaboration_wait
            collaboration_wait.wait_manager(self.board).shutdown(timeout=min(1.0, float(timeout)))
        except Exception:
            pass
        self._shutdown_event.set()
        with self._lock:
            ctrls = list(self._workers.values())
        for ctrl in ctrls:
            ctrl.step_cancel.set()
            ctrl.gate_event.set()
            ctrl.wake_event.set()
        deadline = time.monotonic() + max(0.2, float(timeout))
        for ctrl in ctrls:
            if ctrl.thread and ctrl.thread.is_alive():
                rem = max(0.05, deadline - time.monotonic())
                ctrl.thread.join(timeout=rem)

    def _spawn_worker(self, run_id: int, chat_id: int) -> None:
        with self._lock:
            existing = self._workers.get(run_id)
            if existing and existing.thread and existing.thread.is_alive():
                return
            ctrl = _RunControl(run_id=run_id, chat_id=chat_id)
            t = threading.Thread(
                target=self._run_worker,
                args=(ctrl,),
                name=f"chat-chain-{run_id}",
                daemon=True,
            )
            ctrl.thread = t
            self._workers[run_id] = ctrl
            t.start()

    def _build_ctx(self, run: dict[str, Any], cur_idx: int) -> dict[str, Any]:
        chat = self.storage.get_chat_session(int(run["chatId"])) or {}
        meta = chat.get("meta") if isinstance(chat.get("meta"), dict) else {}
        steps = run.get("steps") or []
        steps_by_key: dict[str, Any] = {}
        for s in steps:
            out = dict(s.get("output") or {})
            out.setdefault("status", s.get("status"))
            steps_by_key[str(s.get("stepKey") or "")] = out
        prev_step = steps[cur_idx - 1] if cur_idx > 0 and (cur_idx - 1) < len(steps) else None
        prev_out = dict((prev_step or {}).get("output") or {})
        if prev_step:
            prev_out.setdefault("status", prev_step.get("status"))
            prev_out.setdefault("output", prev_out.get("tail") or prev_out.get("replyText") or prev_out.get("summary") or "")
        return {
            "board": self.board,
            "runId": int(run["id"]),
            "chat": chat,
            "cwd": str(chat.get("cwd") or getattr(self.board, "repo_root", ".")),
            "projectKey": str(meta.get("projectKey") or ""),
            "actor": str(run.get("createdBy") or "operator"),
            "prev": prev_out,
            "prevStep": prev_step,
            "stepsByKey": steps_by_key,
        }

    def _wait_chat_idle(self, ctrl: _RunControl, *, timeout_sec: float = 1800.0) -> tuple[bool, str]:
        cid = ctrl.chat_id
        cond = self._turn_cond(cid)
        deadline = time.monotonic() + timeout_sec
        last_sig_ts = (self._turn_signals.get(cid) or {}).get("ts", 0.0)
        while not ctrl.run_cancel.is_set() and not ctrl.step_cancel.is_set() and not self._shutdown_event.is_set():
            if time.monotonic() >= deadline:
                return False, "等待 AI 回合完成超时"
            chat = self.storage.get_chat_session(cid) or {}
            engine = str(((chat.get("meta") or {}).get("chatEngine")) or "")
            if engine == "gui-bridge":
                try:
                    pre_msgs = self.storage.list_chat_messages(cid, limit=1)
                    chat_engine_registry.sync_gui_bridge_state(self.board.chat, chat, force=True)
                    post_msgs = self.storage.list_chat_messages(cid, limit=1)
                    if post_msgs and (not pre_msgs or int(post_msgs[-1]["id"]) != int(pre_msgs[-1]["id"])):
                        return True, "complete"
                except Exception:
                    pass
            state = self.board.chat._state(cid)
            with state.lock:
                active = bool(state.prompt_active or state.booting)
            if not active and str(chat.get("status") or "") not in ("running", "starting"):
                sig = self._turn_signals.get(cid) or {}
                return True, str(sig.get("status") or chat.get("status") or "complete")
            with cond:
                sig = self._turn_signals.get(cid) or {}
                if sig.get("ts", 0.0) > last_sig_ts:
                    last_sig_ts = sig["ts"]
                    if not active:
                        return True, str(sig.get("status") or "complete")
                cond.wait(timeout=0.75)
        return False, "cancelled"

    def _execute_ai_turn(
        self,
        ctrl: _RunControl,
        step: dict[str, Any],
        prompt_text: str,
        *,
        is_repair: bool = False,
    ) -> dict[str, Any]:
        cid = ctrl.chat_id
        rid = ctrl.run_id
        sid = int(step["id"])
        cfg = step.get("config") or {}
        started = time.monotonic()

        # 若会话当前正在跑其他回合，先显式等待空闲
        state = self.board.chat._state(cid)
        with state.lock:
            busy = bool(state.prompt_active or state.booting)
        if busy:
            chat_chain_store.update_step(
                self.storage, sid, status="waiting",
                wait_state={"phase": "waiting_turn", "reason": "等待当前进行中的对话回合完成…", "startedAt": time.time()},
            )
            chat_chain_store.update_run(self.storage, rid, status="waiting_turn")
            self._publish_run(self.get_run(rid), force=True, ctrl=ctrl)
            ok_idle, _ = self._wait_chat_idle(ctrl)
            if not ok_idle:
                return {"ok": False, "summary": "等待前置回合取消或超时", "error": "cancelled", "durationMs": int((time.monotonic() - started) * 1000)}

        before_msgs = self.storage.list_chat_messages(cid, limit=1)
        before_max_id = int(before_msgs[-1]["id"]) if before_msgs else 0

        chat_chain_store.update_step(
            self.storage, sid,
            status="waiting",
            wait_state={
                "phase": "waiting_turn",
                "reason": "AI 正在自动修复并执行本轮指示…" if is_repair else "已发送指示给 AI，等待本轮响应完成…",
                "startedAt": time.time(),
            },
        )
        chat_chain_store.update_run(self.storage, rid, status="waiting_turn")
        self._publish_run(self.get_run(rid), force=True, ctrl=ctrl)

        self.board.chat.send_message(
            cid,
            prompt_text,
            actor=f"chain#{rid}",
            message_meta={
                "chainRunId": rid,
                "chainStepId": sid,
                "chainStepKey": step.get("stepKey") or "",
                "chainRepair": bool(is_repair),
            },
            model=str(cfg.get("model") or ""),
            permission_mode=str(cfg.get("permissionMode") or ""),
            effort=str(cfg.get("effort") or "") if "effort" in cfg else None,
        )

        # gui-bridge 是投递到外部桌面端收件箱；如果是纯 mcp-bridge，直接等待新回复同步
        chat_row = self.storage.get_chat_session(cid) or {}
        engine = str(((chat_row.get("meta") or {}).get("chatEngine")) or "")
        if engine == "gui-bridge":
            # 给 gui-bridge 一轮等待回复同步；若仍无新消息则继续循环直到新 assistant 消息到达
            deadline = time.monotonic() + float(cfg.get("timeoutSec") or 600)
            while time.monotonic() < deadline and not ctrl.run_cancel.is_set() and not ctrl.step_cancel.is_set() and not self._shutdown_event.is_set():
                try:
                    chat_engine_registry.sync_gui_bridge_state(self.board.chat, chat_row, force=True)
                except Exception:
                    pass
                msgs = [
                    m for m in self.storage.list_chat_messages_delta(cid, after_id=before_max_id, limit=50)
                    if m.get("role") == "assistant" and not (m.get("meta") or {}).get("bridgeDispatch")
                ]
                if msgs:
                    break
                ctrl.wake_event.wait(0.8)
            turn_status = "complete"
        else:
            ok_done, turn_status = self._wait_chat_idle(ctrl, timeout_sec=float(cfg.get("timeoutSec") or 1800))
            if not ok_done:
                if ctrl.run_cancel.is_set():
                    try:
                        self.board.chat.cancel(cid, actor=f"chain#{rid}")
                    except Exception:
                        pass
                return {"ok": False, "summary": "AI 回合等待被中断", "error": turn_status, "durationMs": int((time.monotonic() - started) * 1000)}

        new_msgs = self.storage.list_chat_messages_delta(cid, after_id=before_max_id, limit=100)
        replies = [str(m.get("content") or "") for m in new_msgs if m.get("role") == "assistant" and m.get("kind") == "text"]
        errs = [str(m.get("content") or "") for m in new_msgs if m.get("role") == "system" and m.get("kind") == "error"]
        reply_text = "\n\n".join(x for x in replies if x.strip()).strip()
        duration_ms = int((time.monotonic() - started) * 1000)

        chat_after = self.storage.get_chat_session(cid) or {}
        is_err = (turn_status == "error") or (str(chat_after.get("status") or "") == "error" and not reply_text)
        if is_err:
            err_detail = "\n".join(errs) or str(chat_after.get("last_error") or "AI 回合执行失败")
            return {
                "ok": False,
                "summary": f"AI 回合失败: {err_detail[:200]}",
                "replyText": reply_text,
                "tail": reply_text[-4000:],
                "error": err_detail[:1200],
                "durationMs": duration_ms,
            }
        return {
            "ok": True,
            "summary": f"AI 回合完成（{len(reply_text)} 字符, {duration_ms}ms）",
            "replyText": reply_text[:12000],
            "tail": reply_text[-4000:],
            "durationMs": duration_ms,
        }

    def _execute_human_gate(self, ctrl: _RunControl, step: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
        rid = ctrl.run_id
        sid = int(step["id"])
        cfg = step.get("config") or {}
        steps = run.get("steps") or []
        cur_idx = int(step["stepIndex"])
        default_next = ""
        for nxt in steps[cur_idx + 1 :]:
            if nxt["kind"] == "ai_turn":
                default_next = str((nxt.get("config") or {}).get("prompt") or "")
                break
        prompt_msg = str(cfg.get("prompt") or "请确认前置步骤结果并决定是否放行继续。").strip()
        ctrl.gate_event.clear()
        ctrl.gate_decision = {}

        chat_chain_store.update_step(
            self.storage,
            sid,
            status="awaiting_gate",
            wait_state={
                "phase": "waiting_gate",
                "prompt": prompt_msg,
                "defaultNextPrompt": default_next,
                "startedAt": time.time(),
            },
        )
        chat_chain_store.update_run(self.storage, rid, status="waiting_gate")
        chat_chain_store.record_event(self.storage, rid, "gate_waiting", prompt_msg, step_id=sid)
        self.storage.add_chat_message(
            ctrl.chat_id,
            role="system",
            kind="notice",
            content=f"[链路 #{rid} 人工审批门禁] {prompt_msg}",
            status="complete",
            meta={"chainRunId": rid, "chainStepId": sid, "chainGate": True},
        )
        self._publish_run(self.get_run(rid), force=True, ctrl=ctrl)

        while not ctrl.gate_event.is_set() and not ctrl.run_cancel.is_set() and not ctrl.step_cancel.is_set() and not self._shutdown_event.is_set():
            ctrl.gate_event.wait(0.4)

        if self._shutdown_event.is_set() or ctrl.pause_req.is_set() or ctrl.run_cancel.is_set() or ctrl.skip_req.is_set():
            return {"ok": False, "summary": "门禁等待被中断", "error": "interrupted"}
        dec = ctrl.gate_decision or {}
        if dec.get("decision") == "reject":
            return {"ok": False, "summary": f"人工门禁拒绝（{dec.get('note') or dec.get('actor') or 'operator'}）", "error": "rejected"}
        return {"ok": True, "summary": f"人工门禁已放行（{dec.get('note') or dec.get('actor') or 'operator'}）"}

    def _run_worker(self, ctrl: _RunControl) -> None:
        rid = ctrl.run_id
        try:
            while not self._shutdown_event.is_set():
                run = self.get_run(rid)
                if not run or run["status"] in chat_chain_store.TERMINAL_RUN_STATUSES or run["status"] == "paused":
                    break
                if ctrl.run_cancel.is_set():
                    break
                steps = run.get("steps") or []
                cur_idx = int(run.get("currentStepIndex") or 0)
                if cur_idx >= len(steps):
                    chat_chain_store.record_event(self.storage, rid, "completed", "链路全部步骤执行完成")
                    done_run = chat_chain_store.update_run(
                        self.storage, rid, status="completed", finished_at=time.time(), error=""
                    )
                    self._publish_run(done_run, force=True, ctrl=ctrl)
                    break

                step = steps[cur_idx]
                sid = int(step["id"])
                kind = str(step["kind"])
                cfg = dict(step.get("config") or {})
                ctrl.step_cancel.clear()
                ctrl.skip_req.clear()

                if step["status"] in ("succeeded", "skipped"):
                    chat_chain_store.update_run(self.storage, rid, current_step_index=cur_idx + 1)
                    continue

                attempt = int(step.get("attempt") or 0) + 1
                chat_chain_store.update_step(
                    self.storage, sid, status="running", attempt=attempt, started_at=step.get("startedAt") or time.time(), error=""
                )
                run_status = _RUN_STATUS_BY_KIND.get(kind, "running")
                chat_chain_store.update_run(self.storage, rid, status=run_status, error="")
                chat_chain_store.record_event(
                    self.storage, rid, "step_started", f"开始第 {cur_idx + 1}/{len(steps)} 步：{step.get('title') or kind}", step_id=sid
                )
                self._publish_run(self.get_run(rid), force=True, ctrl=ctrl)

                ctx = self._build_ctx(run, cur_idx)

                def _on_progress(ws: dict[str, Any]) -> None:
                    chat_chain_store.update_step(self.storage, sid, status="waiting", wait_state=ws)
                    self._publish_run(self.get_run(rid, include_events=False), force=False, ctrl=ctrl)

                res: dict[str, Any]
                if kind == "ai_turn":
                    raw_prompt = str(cfg.get("prompt") or "").strip()
                    rendered = chat_chain_probes.render_template(raw_prompt, ctx)
                    if cfg.get("injectPrevContext", True) and "{{prev." not in raw_prompt:
                        prefix = chat_chain_probes.build_auto_context_prefix(ctx.get("prevStep"))
                        if prefix:
                            rendered = f"{prefix}\n\n{rendered}".strip()
                    res = self._execute_ai_turn(ctrl, step, rendered)
                elif kind == "human_gate":
                    res = self._execute_human_gate(ctrl, step, run)
                else:
                    # 非 AI 步骤先对配置中的命令/URL/路径做变量插值
                    interp_step = dict(step)
                    interp_cfg = dict(cfg)
                    for ck in ("command", "url", "path", "cwd", "targetId", "roomId", "runId"):
                        if isinstance(interp_cfg.get(ck), str):
                            interp_cfg[ck] = chat_chain_probes.render_template(interp_cfg[ck], ctx)
                    interp_step["config"] = interp_cfg
                    probe_fn = {
                        "shell_exec": chat_chain_probes.exec_shell_command,
                        "wait_project": chat_chain_probes.wait_project_ready,
                        "wait_http": chat_chain_probes.wait_http_probe,
                        "wait_port": chat_chain_probes.wait_port_probe,
                        "wait_file": chat_chain_probes.wait_file_signal,
                        "wait_agent": chat_chain_agent_ops.wait_agent_targets,
                        "dispatch_agent": chat_chain_agent_ops.dispatch_and_wait_agents,
                        "wait_timer": chat_chain_probes.wait_timer_delay,
                    }[kind]
                    res = probe_fn(interp_step, ctx, cancel_event=ctrl.step_cancel, on_progress=_on_progress)

                if self._shutdown_event.is_set():
                    break

                if ctrl.run_cancel.is_set():
                    chat_chain_store.update_step(self.storage, sid, status="cancelled", wait_state={}, finished_at=time.time())
                    break

                if ctrl.pause_req.is_set():
                    ctrl.pause_req.clear()
                    chat_chain_store.update_step(self.storage, sid, status="pending", wait_state={})
                    paused_run = chat_chain_store.update_run(self.storage, rid, status="paused")
                    self._publish_run(paused_run, force=True, ctrl=ctrl)
                    break

                if ctrl.skip_req.is_set():
                    ctrl.skip_req.clear()
                    chat_chain_store.update_step(
                        self.storage,
                        sid,
                        status="skipped",
                        wait_state={},
                        output={"ok": True, "summary": "已手动跳过该步骤"},
                        finished_at=time.time(),
                    )
                    nxt_run = chat_chain_store.update_run(self.storage, rid, current_step_index=cur_idx + 1, status="running")
                    self._publish_run(nxt_run, force=True, ctrl=ctrl)
                    continue

                if res.get("ok"):
                    chat_chain_store.update_step(
                        self.storage,
                        sid,
                        status="succeeded",
                        wait_state={},
                        output=res,
                        error="",
                        finished_at=time.time(),
                    )
                    chat_chain_store.record_event(
                        self.storage, rid, "step_succeeded", str(res.get("summary") or "步骤完成"), step_id=sid
                    )
                    nxt_run = chat_chain_store.update_run(
                        self.storage, rid, current_step_index=cur_idx + 1, status="running", error=""
                    )
                    self._publish_run(nxt_run, force=True, ctrl=ctrl)
                    continue

                if kind == "human_gate" and res.get("error") == "rejected":
                    chat_chain_store.update_step(
                        self.storage, sid, status="cancelled", wait_state={}, output=res, finished_at=time.time()
                    )
                    chat_chain_store.record_event(self.storage, rid, "gate_rejected", str(res.get("summary") or "人工门禁拒绝"), step_id=sid)
                    rej_run = chat_chain_store.update_run(self.storage, rid, status="cancelled", finished_at=time.time())
                    self._publish_run(rej_run, force=True, ctrl=ctrl)
                    break

                on_failure = str(cfg.get("onFailure") or "stop").strip().lower()
                max_repairs = max(1, min(5, int(cfg.get("maxRepairRounds") or 2)))
                repair_round = int(step.get("repairRound") or 0)

                if on_failure == "ai_repair" and kind != "ai_turn" and repair_round < max_repairs:
                    next_round = repair_round + 1
                    chat_chain_store.update_step(
                        self.storage, sid, repair_round=next_round, output=res, error=str(res.get("error") or "")
                    )
                    chat_chain_store.record_event(
                        self.storage,
                        rid,
                        "repair_triggered",
                        f"步骤「{step.get('title') or kind}」失败，触发 AI 自愈修复（第 {next_round}/{max_repairs} 轮）",
                        step_id=sid,
                    )
                    self.storage.add_chat_message(
                        ctrl.chat_id,
                        role="system",
                        kind="notice",
                        content=f"[链路自愈 第 {next_round}/{max_repairs} 轮] 步骤「{step.get('title') or kind}」失败，已自动将错误证据交给 AI 修复并将在修复后重测。",
                        status="complete",
                        meta={"chainRunId": rid, "chainStepId": sid, "repairRound": next_round},
                    )
                    repair_hint = str(cfg.get("repairPrompt") or "请根据以上错误证据定位并修复问题，修复完成后我会立刻重新执行验证。").strip()
                    repair_prompt = (
                        f"### 链路自动修复请求（第 {next_round}/{max_repairs} 轮）\n"
                        f"- 失败步骤: `{step.get('title') or kind}` (`{kind}`)\n"
                        f"- 失败摘要: {res.get('summary') or res.get('error')}\n"
                        + (f"- 退出码: `{res.get('exitCode')}`\n" if res.get("exitCode") is not None else "")
                        + (f"```text\n{str(res.get('tail') or res.get('error') or '')[-3500:]}\n```\n\n" if (res.get("tail") or res.get("error")) else "\n")
                        + repair_hint
                    )
                    rep_res = self._execute_ai_turn(ctrl, step, repair_prompt, is_repair=True)
                    if rep_res.get("ok"):
                        chat_chain_store.record_event(
                            self.storage, rid, "repair_completed", f"第 {next_round} 轮 AI 修复完成，准备重新执行本步", step_id=sid
                        )
                        continue
                    res = rep_res

                if on_failure == "continue":
                    chat_chain_store.update_step(
                        self.storage,
                        sid,
                        status="failed",
                        wait_state={},
                        output=res,
                        error=str(res.get("error") or res.get("summary") or ""),
                        finished_at=time.time(),
                    )
                    chat_chain_store.record_event(
                        self.storage, rid, "step_failed_continue", f"步骤失败但配置为继续下一步：{res.get('summary')}", step_id=sid
                    )
                    nxt_run = chat_chain_store.update_run(self.storage, rid, current_step_index=cur_idx + 1, status="running")
                    self._publish_run(nxt_run, force=True, ctrl=ctrl)
                    continue

                err_msg = str(res.get("error") or res.get("summary") or "步骤执行失败")
                chat_chain_store.update_step(
                    self.storage, sid, status="failed", wait_state={}, output=res, error=err_msg, finished_at=time.time()
                )
                chat_chain_store.record_event(self.storage, rid, "step_failed", err_msg, step_id=sid)
                fail_run = chat_chain_store.update_run(
                    self.storage, rid, status="failed", error=err_msg, finished_at=time.time()
                )
                self._publish_run(fail_run, force=True, ctrl=ctrl)
                break
        finally:
            with self._lock:
                cur_ctrl = self._workers.get(rid)
                if cur_ctrl is ctrl:
                    self._workers.pop(rid, None)
