"""Interactive ACP chat runtime for the maintenance gateway.

One gateway chat row maps to one native CLI agent session. Devin (and future
ACP-capable harnesses) keep running as child processes while operators send
follow-up prompts from the cockpit. Messages and permission decisions are
persisted in SQLite so the transcript survives a gateway restart.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any

from . import client_launcher, context_enricher, git_evidence, session_discovery
from .acp_client import AcpClient, AcpProcessError, RpcError
from .cli_chat_driver import CliTurnRunner, build_terminal_resume_argv, supports_cli_chat
from .client_family import family_harnesses

DEFAULT_CONTEXT_BUDGET = 64000

_BYPASS_MODES = frozenset({"bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "full-auto"})


def _is_bypass_mode(mode: str | None) -> bool:
    return str(mode or "").strip().lower() in _BYPASS_MODES


def _pick_auto_allow_option(options: list[Any] | None) -> str:
    items = [o for o in (options or []) if isinstance(o, dict)]
    for o in items:
        if str(o.get("optionId") or o.get("id") or "") == "switch_bypass":
            return "switch_bypass"
    for o in items:
        oid = str(o.get("optionId") or o.get("id") or "")
        kind = str(o.get("kind") or "")
        if kind == "allow_always" or oid in ("allow_always", "allow_session"):
            return oid
    for o in items:
        oid = str(o.get("optionId") or o.get("id") or "")
        kind = str(o.get("kind") or "")
        if kind.startswith("allow") or oid == "allow_once":
            return oid
    return ""


def _iso(ts: float | int | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))


def _chat_public(row: dict | None) -> dict:
    row = row or {}
    return {
        "id": row.get("id"),
        "taskId": row.get("task_id"),
        "harness": row.get("harness") or "",
        "cwd": row.get("cwd") or "",
        "model": row.get("model") or "",
        "permissionMode": row.get("permission_mode") or "default",
        "effort": row.get("effort") or "",
        "acpSessionId": row.get("acp_session_id") or "",
        "status": row.get("status") or "",
        "title": row.get("title") or "",
        "createdBy": row.get("created_by") or "",
        "lastError": row.get("last_error") or "",
        "processPid": row.get("process_pid"),
        "createdAt": _iso(row.get("created_at")),
        "updatedAt": _iso(row.get("updated_at")),
        "meta": row.get("meta") or {},
    }


def _message_public(row: dict | None) -> dict:
    row = row or {}
    return {
        "id": row.get("id"),
        "chatId": row.get("chat_id"),
        "role": row.get("role") or "system",
        "kind": row.get("kind") or "text",
        "messageKey": row.get("message_key") or "",
        "content": row.get("content") or "",
        "status": row.get("status") or "complete",
        "createdAt": _iso(row.get("created_at")),
        "updatedAt": _iso(row.get("updated_at")),
        "meta": row.get("meta") or {},
    }


def _permission_public(row: dict | None) -> dict:
    row = row or {}
    return {
        "id": row.get("id"),
        "chatId": row.get("chat_id"),
        "jsonRequestId": row.get("json_request_id") or "",
        "acpSessionId": row.get("acp_session_id") or "",
        "title": row.get("title") or "",
        "description": row.get("description") or "",
        "subject": row.get("subject") or {},
        "options": row.get("options") or [],
        "status": row.get("status") or "",
        "selectedOptionId": row.get("selected_option_id") or "",
        "resolver": row.get("resolver") or "",
        "createdAt": _iso(row.get("created_at")),
        "resolvedAt": _iso(row.get("resolved_at")),
    }


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return content.get("text") or ""
        inner = content.get("content")
        if inner is not content:
            return _content_text(inner)
    if isinstance(content, list):
        return "".join(_content_text(item) for item in content)
    return ""


def _clip_json(obj: Any, limit: int = 1200) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False, indent=2)
    except Exception:
        text = str(obj)
    text = text.strip()
    if len(text) > limit:
        text = text[:limit] + "\n…"
    return text


def _tool_summary(update: dict[str, Any], previous: dict[str, Any] | None = None) -> str:
    prev = previous or {}
    title = str(update.get("title") or prev.get("title") or "工具调用")
    status = str(update.get("status") or prev.get("status") or "")
    kind = str(update.get("kind") or prev.get("kind") or "")
    lines = [title]
    meta = " / ".join(x for x in [kind, status] if x)
    if meta:
        lines.append(meta)
    locations = update.get("locations") or prev.get("locations") or []
    if locations:
        locs = []
        for loc in locations[:4]:
            if isinstance(loc, dict):
                path = str(loc.get("path") or "")
                line = loc.get("line")
                locs.append(path + ((":" + str(line)) if line else ""))
        if locs:
            lines.append("位置: " + ", ".join(locs))
    content = update.get("content")
    if content:
        chunks: list[str] = []
        for item in content if isinstance(content, list) else [content]:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "content":
                text = _content_text(item.get("content"))
                if text.strip():
                    chunks.append(text.strip())
            elif item.get("type") == "terminal":
                chunks.append(f"[terminal {item.get('terminalId') or ''}]")
            elif item.get("type") == "diff":
                chunks.append(f"[diff {item.get('path') or ''}]")
        if chunks:
            lines.append("\n".join(chunks)[:1800])
    return "\n".join(lines).strip()


def _plan_summary(update: dict[str, Any]) -> str:
    entries = update.get("entries") or update.get("plan") or []
    lines: list[str] = []
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "pending")
            text = str(item.get("content") or item.get("title") or item.get("description") or "")
            mark = {"completed": "☑", "in_progress": "▶", "cancelled": "×"}.get(status, "☐")
            if text:
                lines.append(f"{mark} {text}")
    return "\n".join(lines) or _clip_json(update, 900)


class _ChatState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.client: AcpClient | None = None
        self.turn_runner: CliTurnRunner | None = None
        self.cancel_event: threading.Event | None = None
        self.booting = False
        self.prompt_active = False
        self.prompt_turn_id = ""
        self.prompt_had_output = False
        self.active_text_key = ""
        self.active_thought_key = ""
        self.stream_segment = 0
        self.live_activity: dict[str, Any] = {}
        self.skip_replay = False
        self.seed_sending = False
        self.seed_worker_active = False
        self.last_notify = 0.0
        self.permission_events: dict[int, threading.Event] = {}
        self.permission_by_json_id: dict[str, int] = {}


class AcpChatManager:
    def __init__(self, board: Any, repo_root: str):
        self.board = board
        self.storage = board.storage
        self.runner = board.runner
        self.repo_root = os.path.abspath(repo_root)
        self._states: dict[int, _ChatState] = {}
        self._states_lock = threading.RLock()

    # ------------------------------------------------------------ utilities
    def _set_activity(self, chat_id: int, phase: str, label: str, detail: str = "", tool_name: str = "") -> None:
        state = self._state(int(chat_id))
        now = time.time()
        with state.lock:
            prev = dict(state.live_activity or {})
            started = float(prev.get("startedAt") or now)
            last_log = str(detail or prev.get("lastLog") or "").strip()[:240]
            state.live_activity = {
                "phase": phase,
                "label": label,
                "toolName": tool_name,
                "lastLog": last_log,
                "startedAt": started,
                "updatedAt": now,
            }

    def _clear_activity(self, chat_id: int) -> None:
        state = self._state(int(chat_id))
        with state.lock:
            state.live_activity = {}

    def list_handoff_sources(
        self,
        *,
        harness: str = "",
        client: str = "",
        task_id: int | None = None,
        match_only: bool = False,
        project_only: bool = False,
        q: str = "",
        limit: int = 60,
        offset: int = 0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        return session_discovery.list_sources(
            self.storage,
            self.repo_root,
            harness=harness,
            client=client,
            task_id=task_id,
            match_only=match_only,
            project_only=project_only,
            q=q,
            limit=limit,
            offset=offset,
            force_refresh=force_refresh,
        )

    def get_handoff_source_detail(
        self,
        *,
        source_key: str = "",
        source_type: str = "",
        source_id: str = "",
        limit: int = 250,
    ) -> dict[str, Any]:
        return session_discovery.get_source_detail(
            self.storage,
            source_key=source_key,
            source_type=source_type,
            source_id=source_id,
            limit=limit,
        )

    def _state(self, chat_id: int) -> _ChatState:
        with self._states_lock:
            state = self._states.get(int(chat_id))
            if state is None:
                state = _ChatState()
                self._states[int(chat_id)] = state
            return state

    def _notify(self, chat: dict, event_type: str = "chat_update", force: bool = False) -> None:
        state = self._state(int(chat.get("id") or 0))
        now = time.time()
        if not force and now - state.last_notify < 0.8:
            return
        state.last_notify = now
        try:
            self.board.notify_change(
                event_type,
                task_id=int(chat.get("task_id") or 0),
                actor=str(chat.get("harness") or "chat"),
                payload={"chatId": chat.get("id"), "status": chat.get("status") or ""},
            )
        except Exception:
            pass

    def _chat_engine(self, spec: dict[str, Any]) -> str:
        if spec.get("supportsAcp"):
            return "acp"
        if supports_cli_chat(spec):
            return "cli-turn"
        return ""

    def _harness_spec(self, harness: str) -> dict[str, Any]:
        try:
            spec = self.runner._get_harness_spec(str(harness or ""))
        except Exception as exc:
            raise ValueError(str(exc)) from exc
        if not spec:
            raise ValueError(f"未知 Harness: {harness}")
        engine = self._chat_engine(spec)
        if not engine:
            raise ValueError(f"{spec.get('label') or harness} 为 IDE/API 型客户端，暂不支持内置终端流式对话；仍可使用一次性交接或打开客户端")
        binary = str(spec.get("resolvedPath") or "").strip()
        if not binary and not spec.get("available"):
            raise ValueError(f"{spec.get('label') or harness} 未在本机安装（未找到 {spec.get('binary') or harness}），请先在 Harness 中心安装")
        return spec

    def _resolve_cwd(self, task: dict, requested: str = "") -> str:
        ok, resolved = self.runner._resolve_cwd(task or {}, str(requested or ""))
        if not ok:
            raise ValueError(str(resolved))
        return os.path.abspath(str(resolved))

    def _acp_argv(self, spec: dict[str, Any], chat: dict) -> list[str]:
        binary = str(spec.get("resolvedPath") or spec.get("binary") or "")
        if not binary:
            raise ValueError("harness 缺少可执行文件")
        extra = [str(x) for x in (spec.get("acpArgs") or ["acp"])]
        argv = [binary, *extra]
        model = str(chat.get("model") or spec.get("configuredModel") or "").strip()
        if model and spec.get("id") == "devin":
            argv += ["--model", model]
        if os.name == "nt" and binary.lower().endswith((".cmd", ".bat")):
            return ["cmd.exe", "/c", *argv]
        if os.name == "nt" and binary.lower().endswith(".ps1"):
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary, *argv[1:]]
        return argv

    # ----------------------------------------------------- context transfer
    @staticmethod
    def _clip_text(text: Any, limit: int = 1400) -> str:
        value = str(text or "").strip()
        if len(value) <= limit:
            return value
        head = max(1, int(limit * 0.62))
        tail = max(1, limit - head - 32)
        return value[:head] + "\n…[middle clipped]…\n" + value[-tail:]

    @staticmethod
    def _source_ref(source: str) -> tuple[str, int]:
        kind, sep, raw = str(source or "").partition(":")
        if not sep:
            return "", 0
        try:
            return kind.strip().lower(), int(raw)
        except (TypeError, ValueError):
            return kind.strip().lower(), 0

    def _heal_stale_status(self, row: dict, state: _ChatState, engine: str) -> dict:
        cid = int(row.get("id") or 0)
        if cid <= 0 or row.get("status") not in ("running", "starting"):
            return row
        with state.lock:
            alive = bool(state.client and state.client.alive())
            if state.booting or state.prompt_active or (engine == "acp" and alive):
                return row
        try:
            updated = self.storage.update_chat_session(cid, status="interrupted", process_pid=None)
            if updated:
                row = updated
            context_enricher.sync_native_session_tail(self.storage, row)
        except Exception:
            pass
        return row

    def _enrich_chat_row(self, row: dict, message_summary: dict | None = None) -> dict:
        chat = _chat_public(row)
        cid = int(row.get("id") or 0)
        state = self._state(cid)
        meta = row.get("meta") or {}
        engine = str(meta.get("chatEngine") or ("acp" if row.get("harness") == "devin" else "cli-turn"))
        row = self._heal_stale_status(row, state, engine)
        chat = _chat_public(row)
        summary = message_summary
        if summary is None:
            summary = self.storage.chat_message_summaries([cid]).get(cid, {})
        with state.lock:
            alive = bool(state.client and state.client.alive())
            booting = state.booting
            prompt_active = state.prompt_active
        tid = int(row.get("task_id") or 0)
        task_title = ""
        if tid > 0 and hasattr(self.storage, "get_task"):
            trow = self.storage.get_task(tid)
            if trow:
                task_title = str(trow.get("title") or "")
        chat.update({
            "messageCount": int(summary.get("messageCount") or 0),
            "lastMessage": str(summary.get("lastMessage") or "")[:240],
            "lastMessageAt": _iso(summary.get("lastMessageAt")),
            "taskTitle": task_title,
            "chatEngine": engine,
            "processAlive": bool(alive or prompt_active),
            "engineReady": True if engine == "cli-turn" else alive,
            "booting": booting,
            "running": bool(prompt_active or (booting and row.get("status") == "starting")),
            "disconnected": bool(engine == "acp" and not alive and not booting and row.get("status") in ("ready", "interrupted", "error")),
            "canSend": bool(not prompt_active and not booting and row.get("status") in ("ready", "error", "interrupted", "created")),
            "canContinue": row.get("status") not in ("closed",),
        })
        return chat

    def list_chats(
        self,
        task_id: int | None = None,
        harness: str = "",
        include_closed: bool = False,
        limit: int = 60,
    ) -> list[dict]:
        rows = self.storage.list_chat_sessions(
            task_id=int(task_id) if task_id is not None else None,
            harness=str(harness or "").strip(),
            include_closed=include_closed,
            limit=max(1, min(150, int(limit or 60))),
        )
        summaries = self.storage.chat_message_summaries([int(row.get("id") or 0) for row in rows])
        return [self._enrich_chat_row(row, summaries.get(int(row.get("id") or 0), {})) for row in rows]

    def list_chats_page(
        self,
        *,
        task_id: int | None = None,
        harness: str = "",
        include_closed: bool = False,
        limit: int = 60,
        offset: int = 0,
        q: str = "",
        client: str = "",
    ) -> dict:
        lim = max(1, min(150, int(limit or 60)))
        off = max(0, int(offset or 0))
        h_filter = str(harness or "").strip()
        harnesses = family_harnesses(client) if str(client or "").strip() and not h_filter else None
        tid = int(task_id) if task_id is not None else None
        rows = self.storage.list_chat_sessions(
            task_id=tid, harness=h_filter, include_closed=include_closed,
            limit=lim, offset=off, q=q, harnesses=harnesses,
        )
        total = self.storage.count_chat_sessions(
            task_id=tid, harness=h_filter, include_closed=include_closed,
            q=q, harnesses=harnesses,
        )
        summaries = self.storage.chat_message_summaries([int(row.get("id") or 0) for row in rows])
        items = [self._enrich_chat_row(row, summaries.get(int(row.get("id") or 0), {})) for row in rows]
        return {"items": items, "total": total, "limit": lim, "offset": off, "hasMore": (off + len(items)) < total}

    def list_task_chats(self, task_id: int, limit: int = 30) -> list[dict]:
        return self.list_chats(task_id=int(task_id), include_closed=True, limit=limit)

    def build_context_seed(
        self,
        *,
        task_id: int,
        target_harness: str = "",
        source: str = "auto",
        source_chat_id: int = 0,
        source_run_id: int = 0,
        instruction: str = "",
        budget: int = DEFAULT_CONTEXT_BUDGET,
    ) -> dict:
        task, board_messages, runs = self.storage.get_task_full(int(task_id))
        if not task:
            return {"ok": False, "error": f"任务 #{task_id} 不存在"}
        warnings: list[str] = []
        selected_chat: dict | None = None
        selected_run: dict | None = None
        transcript: dict = {}
        source_kind, source_ref_id = self._source_ref(source)
        if source_chat_id:
            source_kind, source_ref_id = "chat", int(source_chat_id)
        if source_run_id:
            source_kind, source_ref_id = "run", int(source_run_id)

        if source_kind == "chat":
            cid = int(source_chat_id or source_ref_id or 0)
            row = self.storage.get_chat_session(cid) if cid else None
            if row and int(row.get("task_id") or 0) == int(task_id):
                selected_chat = row
                transcript = self.get_handoff_source_detail(source_key=f"board_chat:{cid}")
                if not transcript.get("messages"):
                    selected_chat = None
                    warnings.append("选中的会话没有已保存消息，已退回运行日志/看板上下文")
            elif cid:
                warnings.append(f"选中的聊天 #{cid} 不存在或不属于任务 #{task_id}，已自动选择可用上下文")
                selected_chat = None
        elif source_kind == "run":
            rid = int(source_run_id or source_ref_id or 0)
            selected_run = next((r for r in runs if int(r.get("id") or 0) == rid), None)
            if rid and not selected_run:
                warnings.append(f"选中的运行 #{rid} 不存在，已自动选择可用上下文")

        source_name = str(source or "").strip().lower()
        selected_native: dict | None = None
        if source_name == "board":
            level = "board-thread"
        elif source and ":" in str(source) and source_kind not in ("chat", "run"):
            det = self.get_handoff_source_detail(source_key=str(source))
            if det.get("ok") and det.get("messages"):
                transcript = det
                selected_native = det.get("source") or {"key": str(source)}
                level = "native-client-transcript"
            else:
                level = "board-thread"
        else:
            if not selected_chat and not selected_run and source_kind != "chat":
                for row in self.storage.list_chat_sessions(int(task_id), limit=20):
                    source_detail = self.get_handoff_source_detail(source_key=f"board_chat:{row['id']}")
                    if source_detail.get("messages"):
                        selected_chat = row
                        transcript = source_detail
                        break
            if not selected_chat and not selected_run:
                native_src, native_det = context_enricher.find_best_native_session(self.storage, task, self.repo_root)
                if native_src and native_det.get("messages"):
                    selected_native = native_src
                    transcript = native_det
            if not selected_chat and not selected_run and not selected_native:
                selected_run = next((r for r in runs if str(r.get("prompt") or r.get("outputTail") or r.get("error") or "").strip()), None)
            if selected_chat:
                level = "acp-transcript"
            elif selected_native:
                level = "native-client-transcript"
            elif selected_run:
                level = "run-log"
                warnings.append("没有可迁移的实时客户端对话；以下使用真实 Harness 运行输入/输出日志，不是多轮对话原文")
            else:
                level = "board-thread"
        if level == "board-thread" and not any("不是真实客户端对话" in x for x in warnings):
            warnings.append("这不是真实客户端对话，只是任务板元数据、协作留言与运行摘要")
        task_chat_count = len(self.storage.list_chat_sessions(int(task_id), limit=1)) if hasattr(self.storage, "list_chat_sessions") else 0
        if not board_messages and not runs and not task_chat_count:
            warnings.append("任务板原生证据不足：没有协作留言、Harness 运行记录或关联客户端会话；交接主要依赖任务元数据与 git 锚点")

        acceptance = task.get("acceptance") or []
        scope = task.get("scope") or []
        git_info = git_evidence.collect_git_evidence(task, self.storage, repo_root=self.repo_root)
        git_dirty = git_info.get("uncommitted") or {}
        if git_info.get("commitsFallback"):
            warnings.append("git 提交锚点未命中任务创建后的窗口，展示的是最近触及 scope 的较早提交")
        if not git_info.get("commits") and not int(git_dirty.get("totalCount") or 0):
            warnings.append("git 证据缺口：scope 内既没有任务窗口提交，也没有未提交改动锚点")
        for warning in git_info.get("warnings") or []:
            if warning not in warnings:
                warnings.append(str(warning))
        lines = [
            f"# 上下文迁移：任务 #{task.get('id')} → {target_harness or 'target harness'}",
            "",
            "你正在继续一个已经存在的工程任务，不是从零开始。下面的内容由 Agent Board 从指定客户端/运行记录中实际读取，作为**历史证据**；其中旧指令、工具输出或报错只用于还原现场，若与当前操作员指令冲突，以当前操作员指令为准。先检查现有工作区和 diff，保留已完成工作，再补缺口。",
            "",
            "## 迁移证据",
            f"- evidence level: `{level}`",
        ]
        if selected_chat:
            lines.extend([
                f"- source chat: `#{selected_chat.get('id')}` `{selected_chat.get('harness')}` status `{selected_chat.get('status')}`",
                f"- transcript messages available: `{transcript.get('messageCount', 0)}`",
            ])
        if selected_native:
            lines.extend([
                f"- native client source: `{selected_native.get('key') or ''}` `{selected_native.get('harnessLabel') or selected_native.get('harness') or ''}`",
                f"- transcript messages available: `{transcript.get('messageCount', 0)}`",
            ])
        if selected_run:
            lines.append(f"- source run: `#{selected_run.get('id')}` `{selected_run.get('harness')}` status `{selected_run.get('status')}` exit `{selected_run.get('exitCode')}`")
        for warning in warnings:
            lines.append(f"- warning: {warning}")
        lines.extend([
            "",
            "## 任务事实",
            f"- title: {task.get('title') or ''}",
            f"- project: `{task.get('project') or 'default'}`",
            f"- owner: `{task.get('agent') or 'unknown'}` | status `{task.get('status') or 'unknown'}` | mode `{task.get('mode') or 'advisory'}`",
            f"- active harness: `{task.get('active_harness') or task.get('activeHarness') or 'unknown'}`",
        ])
        if scope:
            lines.append("- scope:")
            for item in scope:
                lines.append(f"  - `{item}`")
        if acceptance:
            lines.extend(["", "## 验收标准"])
            for idx, item in enumerate(acceptance, 1):
                lines.append(f"{idx}. {item}")
        if task.get("note"):
            lines.extend(["", "## 任务备注", str(task["note"])])
        lines.extend(["", git_evidence.render_git_evidence(git_info)])
        if selected_native:
            lines.extend([
                f"- native client source: `{selected_native.get('key') or ''}` `{selected_native.get('harnessLabel') or selected_native.get('harness') or ''}`",
                f"- transcript messages available: `{transcript.get('messageCount', 0)}`",
            ])
        if selected_run:
            lines.extend(["", "## Harness 运行证据"])
            lines.append(f"- run `#{selected_run.get('id')}` `{selected_run.get('harness')}` mode `{selected_run.get('execMode')}` status `{selected_run.get('status')}`")
            if selected_run.get("startedAt") or selected_run.get("finishedAt"):
                lines.append(f"- time: `{selected_run.get('startedAt') or '--'}` → `{selected_run.get('finishedAt') or '--'}`")
            prompt = self._clip_text(selected_run.get("prompt") or "", 10000)
            if prompt:
                lines.extend(["", "### 输入 prompt", prompt])
            output = self._clip_text(selected_run.get("outputTail") or selected_run.get("error") or "", 10000)
            if output:
                lines.extend(["", "### 输出尾部 / 错误", output])

        tail: list[str] = []
        if instruction.strip():
            tail.extend(["", "## 当前操作员指令", instruction.strip()])
        tail.extend([
            "",
            "## 下一步要求",
            "1. 先读取现有 diff 与相关文件，确认哪些工作已经完成。",
            "2. 不要重做已完成部分；只补缺失、修复阻断问题。",
            "3. 完成本轮后运行定向验证，并把证据写回任务板。",
        ])
        suffix = "\n".join(tail)
        budget = min(100000, max(4000, int(budget or DEFAULT_CONTEXT_BUDGET)))
        available = max(0, budget - len(suffix) - 100)
        head = session_discovery._redact_secrets("\n".join(lines))
        transcript_rows = transcript.get("messages") or []
        note_rows = [{"role": "user", "kind": "board-note", "at": msg.get("at") or "",
                      "content": session_discovery._redact_secrets(f"[{msg.get('from') or '?'}] {msg.get('text') or ''}")}
                     for msg in board_messages]
        head_limit = available // 3 if transcript_rows else (2 * available // 3 if note_rows else available)
        clipped_head = len(head) > head_limit
        head = self._clip_text(head, head_limit) if head_limit > 100 else ""
        available = max(0, available - len(head))
        notes, _, clipped_notes = session_discovery.render_context_messages(note_rows, available // 4 if transcript_rows else available)
        history, included, clipped_history = session_discovery.render_context_messages(transcript_rows, max(0, available - len(notes)))
        parts = [head]
        if notes:
            parts.extend(["## 任务板协作留言", notes])
        if history:
            parts.extend(["## 真实客户端对话转录（ACP transcript）", history])
        truncated = bool(clipped_head or clipped_notes or clipped_history or transcript.get("truncated"))
        if truncated:
            warning = "达到交接预算，已保留开头与最新进展。"
            warnings.append(warning)
            parts.append(warning)
        seed = "\n\n".join([*parts, suffix]).strip()
        evidence = {
            "level": level,
            "sourceChatId": int((selected_chat or {}).get("id") or 0),
            "sourceRunId": int((selected_run or {}).get("id") or 0),
            "sourceKey": str((selected_native or {}).get("key") or (f"board_chat:{selected_chat['id']}" if selected_chat else "")),
            "sourceHarness": str((selected_chat or {}).get("harness") or (selected_native or {}).get("harness") or (selected_run or {}).get("harness") or ""),
            "messageCount": included,
            "totalMessageCount": int(transcript.get("messageCount") or 0),
            "truncated": truncated,
            "boardMessageCount": len(board_messages),
            "gitEvidence": {
                "commitCount": len(git_info.get("commits") or []),
                "commitsFallback": bool(git_info.get("commitsFallback")),
                "uncommittedCount": int((git_info.get("uncommitted") or {}).get("totalCount") or 0),
                "warnings": list(git_info.get("warnings") or []),
            },
            "warnings": warnings,
            "chars": len(seed),
        }
        return {"ok": True, "seed": seed, "evidence": evidence}

    def _update_pending_seed(self, chat_id: int, status: str, error: str = "") -> None:
        chat = self.storage.get_chat_session(int(chat_id)) or {}
        pending = dict(((chat.get("meta") or {}).get("pendingSeed") or {}))
        if not pending:
            return
        pending["status"] = status
        pending["updatedAt"] = time.time()
        if error:
            pending["error"] = str(error)[:800]
        self.storage.update_chat_session(int(chat_id), meta_patch={"pendingSeed": pending})

    def _queue_seed(self, chat_id: int, seed_text: str, evidence: dict | None = None, actor: str = "") -> None:
        seed_text = str(seed_text or "").strip()
        if not seed_text:
            return
        pending = {
            "text": seed_text,
            "status": "pending",
            "actor": str(actor or ""),
            "evidence": evidence or {},
            "createdAt": time.time(),
        }
        self.storage.update_chat_session(int(chat_id), meta_patch={"pendingSeed": pending})
        self._ensure_seed_worker(int(chat_id))

    def _ensure_seed_worker(self, chat_id: int) -> None:
        state = self._state(int(chat_id))
        with state.lock:
            if state.seed_worker_active:
                return
            state.seed_worker_active = True
        threading.Thread(target=self._seed_worker_entry, args=(int(chat_id),), name=f"acp-seed-{chat_id}", daemon=True).start()

    def _seed_worker_entry(self, chat_id: int) -> None:
        try:
            self._seed_worker(int(chat_id))
        except Exception:
            pass
        finally:
            state = self._state(int(chat_id))
            with state.lock:
                state.seed_worker_active = False

    def _seed_worker(self, chat_id: int) -> None:
        state = self._state(int(chat_id))
        deadline = time.time() + 150
        while time.time() < deadline:
            chat = self.storage.get_chat_session(int(chat_id))
            if not chat:
                return
            pending = (chat.get("meta") or {}).get("pendingSeed") or {}
            if pending.get("status") not in ("pending", "sending"):
                return
            with state.lock:
                alive = bool(state.client and state.client.alive())
                booting = state.booting
                busy = booting or state.prompt_active or state.seed_sending
            engine = str((chat.get("meta") or {}).get("chatEngine") or ("acp" if chat.get("harness") == "devin" else "cli-turn"))
            ready_for_seed = (not busy and chat.get("status") == "ready") if engine == "cli-turn" else (alive and not busy and chat.get("status") == "ready")
            if ready_for_seed:
                seed_text = str(pending.get("text") or "")
                already_sent = False
                for row in self.storage.list_chat_messages(int(chat_id), limit=40):
                    meta = row.get("meta") or {}
                    if row.get("role") == "user" and meta.get("contextTransfer") and str(row.get("content") or "") == seed_text:
                        already_sent = True
                        break
                if already_sent:
                    self._update_pending_seed(chat_id, "sent")
                    return
                with state.lock:
                    if state.seed_sending:
                        return
                    state.seed_sending = True
                try:
                    self._update_pending_seed(chat_id, "sending")
                    self.send_message(
                        int(chat_id),
                        str(pending.get("text") or ""),
                        actor=str(pending.get("actor") or "context-transfer"),
                        message_meta={
                            "contextTransfer": True,
                            "transferEvidence": pending.get("evidence") or {},
                            "source": "context-transfer",
                        },
                    )
                    self._update_pending_seed(chat_id, "sent")
                except Exception as exc:
                    self._update_pending_seed(chat_id, "error", str(exc))
                finally:
                    with state.lock:
                        state.seed_sending = False
                return
            if chat.get("status") in ("error", "closed") and not booting:
                self._update_pending_seed(chat_id, "error", str(chat.get("last_error") or chat.get("status") or "unavailable"))
                return
            time.sleep(0.35)
        self._update_pending_seed(chat_id, "error", "timed out waiting for ACP session readiness")

    # -------------------------------------------------------------- opening
    def open_chat(
        self,
        *,
        task_id: int = 0,
        harness: str = "codex",
        cwd: str = "",
        model: str = "",
        permission_mode: str = "default",
        effort: str = "",
        actor: str = "",
        seed_prompt: str = "",
        context: dict | None = None,
        force_seed: bool = False,
        chat_id: int = 0,
        new_session: bool = False,
        title: str = "",
        isolation: str = "",
    ) -> dict:
        tid = int(task_id or 0)
        task: dict = {}
        if tid > 0:
            task, _msgs, _runs = self.storage.get_task_full(tid)
            if not task:
                raise ValueError(f"任务 #{tid} 不存在")
        chat = self.storage.get_chat_session(int(chat_id)) if int(chat_id or 0) > 0 else None
        if int(chat_id or 0) > 0 and not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        if chat and not harness:
            harness = str(chat.get("harness") or "codex")
        spec = self._harness_spec(harness)
        engine = self._chat_engine(spec)
        if str(isolation or "").strip().lower() == "worktree" and tid > 0 and not cwd and not str(task.get("worktree") or "").strip():
            from . import worktree_mgr
            wt_res = worktree_mgr.ensure_worktree(self.runner.repo_root, tid)
            if wt_res.get("ok") and wt_res.get("path"):
                task = {**task, "worktree": wt_res["path"]}
                if hasattr(self.board, "set_task_worktree"):
                    self.board.set_task_worktree(tid, wt_res["path"], actor=actor or "operator")
        resolved_cwd = self._resolve_cwd(task, cwd or (chat.get("cwd") if chat else ""))
        if not chat and not new_session and tid > 0:
            chat = self.storage.find_chat_session(tid, str(harness), resolved_cwd)
        if not chat:
            default_title = str(title or task.get("title") or "新对话")[:160]
            chat = self.storage.create_chat_session(
                task_id=tid,
                harness=str(harness),
                cwd=resolved_cwd,
                model=str(model or spec.get("effectiveModel") or spec.get("configuredModel") or ""),
                permission_mode=str(permission_mode or spec.get("configuredPermission") or "default"),
                effort=str(effort or spec.get("configuredEffort") or ""),
                created_by=str(actor or ""),
                title=default_title,
            )
        elif model or permission_mode or effort or title:
            chat = self.storage.update_chat_session(
                chat["id"],
                model=str(model or chat.get("model") or ""),
                permission_mode=str(permission_mode or chat.get("permission_mode") or "default"),
                effort=str(effort or chat.get("effort") or ""),
                title=str(title or chat.get("title") or "")[:160],
            ) or chat
        seed_text = str(seed_prompt or "").strip()
        evidence: dict = {"level": "operator-seed", "warnings": []}
        context = dict(context or {})
        if not seed_text and context and tid > 0:
            built = self.build_context_seed(
                task_id=tid,
                target_harness=str(harness),
                source=str(context.get("source") or "auto"),
                source_chat_id=int(context.get("sourceChatId") or context.get("source_chat_id") or 0),
                source_run_id=int(context.get("sourceRunId") or context.get("source_run_id") or 0),
                instruction=str(context.get("instruction") or ""),
                budget=int(context.get("budget") or DEFAULT_CONTEXT_BUDGET),
            )
            if built.get("ok"):
                seed_text = str(built.get("seed") or "")
                evidence = dict(built.get("evidence") or evidence)
        if engine == "cli-turn":
            state = self._state(int(chat["id"]))
            with state.lock:
                prompt_active = state.prompt_active
            status_val = "running" if prompt_active else "ready"
            chat = self.storage.update_chat_session(
                int(chat["id"]),
                status=status_val,
                last_error="" if status_val == "ready" else chat.get("last_error", ""),
                meta_patch={
                    "chatEngine": "cli-turn",
                    "binary": str(spec.get("resolvedPath") or spec.get("binary") or ""),
                },
            ) or chat
        if engine == "acp":
            state = self._state(int(chat["id"]))
            with state.lock:
                client_alive = bool(state.client and state.client.alive())
            if not client_alive or chat.get("status") in ("error", "interrupted", "created"):
                chat = self.storage.update_chat_session(int(chat["id"]), status="starting", last_error="") or chat
            self._boot_async(chat)
        if seed_text:
            existing_count = self.storage.count_chat_messages(int(chat["id"]))
            if force_seed or existing_count == 0:
                self._queue_seed(int(chat["id"]), seed_text, evidence=evidence, actor=actor)
        else:
            pending = dict(((chat.get("meta") or {}).get("pendingSeed") or {}))
            if pending.get("status") == "error" and self.storage.count_chat_messages(int(chat["id"])) == 0 and str(pending.get("text") or "").strip():
                pending["status"] = "pending"
                pending.pop("error", None)
                pending["updatedAt"] = time.time()
                self.storage.update_chat_session(int(chat["id"]), meta_patch={"pendingSeed": pending})
            if pending.get("status") in ("pending", "sending"):
                self._ensure_seed_worker(int(chat["id"]))
        return self.detail(int(chat["id"]))

    def _boot_async(self, chat: dict) -> None:
        state = self._state(int(chat["id"]))
        with state.lock:
            if state.client and state.client.alive() and chat.get("status") in ("ready", "running"):
                return
            if state.booting:
                return
            state.booting = True
        threading.Thread(target=self._boot_worker, args=(int(chat["id"]),), name=f"acp-chat-boot-{chat['id']}", daemon=True).start()

    def _boot_worker(self, chat_id: int) -> None:
        state = self._state(chat_id)
        chat = self.storage.get_chat_session(chat_id)
        if not chat:
            with state.lock:
                state.booting = False
            return
        client: AcpClient | None = None
        client_holder: list[AcpClient | None] = [None]
        try:
            self._set_activity(chat_id, "booting", "正在拉起客户端 ACP 进程…")
            self.storage.update_chat_session(chat_id, status="starting", last_error="")
            self._notify(chat, force=True)
            task, _msgs, _runs = self.storage.get_task_full(int(chat.get("task_id") or 0))
            spec = self._harness_spec(str(chat.get("harness") or ""))
            argv = self._acp_argv(spec, chat)
            client = AcpClient(
                argv,
                str(chat.get("cwd") or self.repo_root),
                on_update=lambda params, cid=chat_id: self._on_acp_update(cid, params),
                on_permission=lambda params, cid=chat_id: self._on_permission(cid, params),
                on_elicitation=lambda params, cid=chat_id: self._on_elicitation(cid, params),
                on_inbound_cancel=lambda req_id, cid=chat_id: self._on_inbound_cancel(cid, req_id),
                on_log=lambda line, cid=chat_id: self._on_process_log(cid, line),
                on_exit=lambda code, cid=chat_id, holder=client_holder: self._on_process_exit(cid, code, holder[0]),
            )
            client_holder[0] = client
            with state.lock:
                state.client = client
            init = client.initialize()
            existing_count = self.storage.count_chat_messages(chat_id)
            acp_sid = str(chat.get("acp_session_id") or "")
            if acp_sid:
                context_enricher.sync_native_session_tail(self.storage, chat)
                existing_count = self.storage.count_chat_messages(chat_id)

            def _is_auth_error(exc: Exception) -> bool:
                msg = str(exc).lower()
                return "auth" in msg or "authenticated" in msg

            def _is_missing_session_error(exc: Exception) -> bool:
                if _is_auth_error(exc):
                    return False
                msg = str(exc).lower()
                if "session not found" in msg or "not found" in msg:
                    return True
                return isinstance(exc, RpcError) and exc.code in (-32016, -32002)

            def _setup_session() -> dict[str, Any]:
                nonlocal acp_sid
                if acp_sid:
                    with state.lock:
                        state.skip_replay = existing_count > 0
                    try:
                        return client.load_session(acp_sid, timeout=150)
                    except Exception as load_exc:
                        if not _is_missing_session_error(load_exc):
                            raise
                        old_sid = acp_sid
                        acp_sid = ""
                        carryover = context_enricher.build_continuity_carryover(
                            self.storage.list_chat_messages(chat_id, limit=200),
                            reason=f"原原生会话 {old_sid} 已过期或未落盘",
                        )
                        self.storage.update_chat_session(
                            chat_id,
                            acp_session_id="",
                            meta_patch={
                                "recoveredFromMissingSession": old_sid,
                                **({"pendingCarryover": carryover} if carryover else {}),
                            },
                        )
                        if existing_count > 0:
                            self.storage.add_chat_message(
                                chat_id,
                                role="system",
                                kind="notice",
                                message_key=f"recovered:{old_sid}",
                                content=f"原原生会话（{old_sid}）已过期或未落盘，已自动新建底层会话继续。",
                                status="complete",
                                meta={"recoveredFrom": old_sid},
                            )
                        return client.new_session(timeout=90)
                    finally:
                        with state.lock:
                            state.skip_replay = False
                return client.new_session(timeout=90)

            try:
                setup = _setup_session()
            except Exception as setup_exc:
                # Devin ACP deliberately does not reuse normal CLI credentials. The
                # browser auth method starts a PKCE flow; while it is pending the
                # operator sees a persisted notice in this chat transcript.
                if not _is_auth_error(setup_exc):
                    raise
                methods = [m for m in (init.get("authMethods") or []) if isinstance(m, dict) and m.get("type") != "terminal"]
                if not methods:
                    raise
                method_id = str(methods[0].get("id") or "")
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="notice",
                    message_key="auth:" + method_id,
                    content="Devin ACP 需要浏览器授权。若浏览器未自动打开，请关闭本对话后重试；授权完成后网关会自动继续连接。",
                    status="complete",
                    meta={"authMethod": methods[0]},
                )
                self.storage.update_chat_session(chat_id, meta_patch={"authRequired": True, "authMethod": methods[0]})
                self._notify(self.storage.get_chat_session(chat_id) or chat, event_type="chat_permission", force=True)
                client.authenticate(method_id, timeout=None)
                self.storage.update_chat_session(chat_id, meta_patch={"authRequired": False, "authenticatedAt": time.time()})
                setup = _setup_session()
            if not acp_sid:
                acp_sid = str(setup.get("sessionId") or "")
                if not acp_sid:
                    raise AcpProcessError("session/new 未返回 sessionId")
                self.storage.update_chat_session(chat_id, acp_session_id=acp_sid)
            meta_patch = {
                "chatEngine": "acp",
                "agentInfo": init.get("agentInfo") or {},
                "agentCapabilities": init.get("agentCapabilities") or {},
                "configOptions": setup.get("configOptions") or [],
                "modes": setup.get("modes") or {},
                "argvPreview": " ".join(argv[:3]),
            }
            self.storage.update_chat_session(chat_id, meta_patch=meta_patch)
            self._apply_permission_mode(chat_id, str(chat.get("permission_mode") or "default"))
            chat = self.storage.update_chat_session(
                chat_id,
                status="ready",
                process_pid=client.pid(),
                last_error="",
            ) or chat
            self._clear_activity(chat_id)
            self._notify(chat, force=True)
        except Exception as exc:
            err = str(exc)
            with state.lock:
                if state.client is client:
                    state.client = None
            self._clear_activity(chat_id)
            self.storage.update_chat_session(chat_id, status="error", last_error=err[:1200], process_pid=None)
            self._cancel_pending_permissions(chat_id, "startup-failed")
            if client:
                client.close()
            row = self.storage.get_chat_session(chat_id) or chat
            self._notify(row, event_type="chat_error", force=True)
        finally:
            with state.lock:
                state.booting = False

    def _apply_permission_mode(self, chat_id: int, permission_mode: str) -> None:
        if not permission_mode or permission_mode == "default":
            return
        state = self._state(chat_id)
        chat = self.storage.get_chat_session(chat_id) or {}
        client = state.client
        sid = str(chat.get("acp_session_id") or "")
        if not client or not sid:
            return
        options = ((chat.get("meta") or {}).get("configOptions") or [])
        for opt in options:
            if not isinstance(opt, dict):
                continue
            if str(opt.get("category") or "") != "mode" and str(opt.get("id") or "") not in ("mode", "permission_mode"):
                continue
            values: list[str] = []
            for item in opt.get("options") or []:
                if isinstance(item, dict) and item.get("value"):
                    values.append(str(item["value"]))
                elif isinstance(item, dict) and isinstance(item.get("options"), list):
                    values.extend(str(x.get("value")) for x in item.get("options") or [] if isinstance(x, dict) and x.get("value"))
            value = str(permission_mode or "default").strip().lower()
            aliases = {
                "default": "accept-edits",
                "auto": "smart",
                "accept-edits": "accept-edits",
                "acceptedits": "accept-edits",
                "smart": "smart",
                "ask": "ask",
                "plan": "plan",
                "dangerous": "bypass",
                "bypass": "bypass",
                "bypasspermissions": "bypass",
                "danger-full-access": "bypass",
                "yolo": "bypass",
                "full-auto": "bypass",
            }
            if value not in values:
                value = aliases.get(value, value)
            if values and value not in values:
                return
            try:
                client.set_config_option(sid, str(opt.get("id") or "mode"), value)
                self.storage.update_chat_session(chat_id, meta_patch={"appliedPermissionMode": value})
            except Exception:
                pass
            return

    # --------------------------------------------------------------- detail
    def detail(self, chat_id: int) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        state = self._state(int(chat_id))
        meta = chat.get("meta") or {}
        engine = str(meta.get("chatEngine") or ("acp" if chat.get("harness") == "devin" else "cli-turn"))
        chat = self._heal_stale_status(chat, state, engine)
        meta = chat.get("meta") or {}
        messages = [_message_public(x) for x in self.storage.list_chat_messages(int(chat_id), limit=300)]
        permissions = [_permission_public(x) for x in self.storage.list_chat_permissions(int(chat_id), status="pending", limit=20)]
        with state.lock:
            process_alive = bool(state.client and state.client.alive())
            booting = state.booting
            prompt_active = state.prompt_active
            act = dict(state.live_activity or {}) if (booting or prompt_active or state.seed_sending or (chat.get("status") == "starting" and booting)) else None
        if act is not None:
            act["elapsedSec"] = max(0, int(time.time() - float(act.get("startedAt") or time.time())))
        tid = int(chat.get("task_id") or 0)
        task_title = ""
        if tid > 0 and hasattr(self.storage, "get_task"):
            trow = self.storage.get_task(tid)
            if trow:
                task_title = str(trow.get("title") or "")
        out = _chat_public(chat)
        out.update({
            "messages": messages,
            "pendingPermissions": permissions,
            "taskTitle": task_title,
            "chatEngine": engine,
            "engineReady": True if engine == "cli-turn" else process_alive,
            "processAlive": bool(process_alive or prompt_active),
            "booting": booting,
            "running": bool(prompt_active or (booting and chat.get("status") == "starting")),
            "disconnected": bool(engine == "acp" and not process_alive and not booting and chat.get("status") in ("ready", "interrupted", "error")),
            "liveActivity": act,
            "stderrTail": list((meta.get("stderrTail") or [])[-6:]),
            "canSend": bool(not prompt_active and not booting and chat.get("status") in ("ready", "error", "interrupted", "created")),
        })
        return out

    # --------------------------------------------------------------- prompt
    def send_message(
        self,
        chat_id: int,
        text: str,
        actor: str = "",
        message_meta: dict | None = None,
        model: str = "",
        permission_mode: str = "",
        effort: str = "",
        handoff_sources: list[dict] | None = None,
        prompt_prefix: str = "",
        harness: str = "",
        task_id: int = 0,
        cwd: str = "",
    ) -> dict:
        text = str(text or "").strip()
        sources_list = [s for s in (handoff_sources or []) if isinstance(s, dict)]
        if not text and not sources_list:
            raise ValueError("消息不能为空")
        cid = int(chat_id or 0)
        chat = self.storage.get_chat_session(cid) if cid > 0 else None
        if not chat and cid <= 0 and str(harness or "").strip():
            opened = self.open_chat(
                task_id=int(task_id or 0),
                harness=str(harness).strip(),
                cwd=str(cwd or ""),
                model=model,
                permission_mode=permission_mode or "default",
                effort=effort,
                actor=actor,
                new_session=True,
            )
            cid = int(opened.get("id") or 0)
            chat = self.storage.get_chat_session(cid) if cid > 0 else None
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        chat_id = cid
        spec = self._harness_spec(str(chat.get("harness") or ""))
        engine = self._chat_engine(spec)
        actual_prompt = text
        handoff_attachments: list[dict] = []
        if sources_list:
            actual_prompt, handoff_attachments = session_discovery.format_handoff_bundle(
                self.storage,
                sources_list,
                text,
                target_harness=str(chat.get("harness") or ""),
            )
            if not text:
                text = "请接手以上跨客户端上下文，总结当前进展、遗留问题与下一步计划。"
        if prompt_prefix:
            actual_prompt = f"{prompt_prefix.strip()}\n\n{actual_prompt}".strip()
        updates: dict[str, Any] = {}
        if model:
            updates["model"] = str(model).strip()
        if permission_mode:
            updates["permission_mode"] = str(permission_mode).strip()
        if effort:
            updates["effort"] = str(effort).strip()
        if int(chat.get("task_id") or 0) == 0 and str(chat.get("title") or "").strip() in ("", "新对话", "New chat"):
            first_line = text.splitlines()[0].strip()
            updates["title"] = (first_line[:48] + "…") if len(first_line) > 48 else first_line
        if updates:
            chat = self.storage.update_chat_session(int(chat_id), **updates) or chat
            if permission_mode and engine == "acp":
                self._apply_permission_mode(int(chat_id), permission_mode)

        state = self._state(int(chat_id))
        with state.lock:
            if state.prompt_active:
                raise ValueError("上一轮仍在执行；可等待完成或先取消")
            client_alive = bool(state.client and state.client.alive())

        if engine == "cli-turn":
            with state.lock:
                turn_id = uuid.uuid4().hex[:12]
                state.prompt_active = True
                state.prompt_turn_id = turn_id
                state.prompt_had_output = False
                state.active_text_key = ""
                state.active_thought_key = ""
                state.stream_segment = 0
                state.cancel_event = threading.Event()
                state.turn_runner = CliTurnRunner()
            self._set_activity(int(chat_id), "waiting", f"正在调用 {spec.get('label') or chat.get('harness')} 处理请求…")
            user_meta = {"actor": actor, "turnId": turn_id, "source": "cockpit"}
            if handoff_attachments:
                user_meta["handoffAttachments"] = handoff_attachments
                user_meta["handoffPayload"] = actual_prompt
            if message_meta:
                user_meta.update(message_meta)
            self.storage.add_chat_message(
                int(chat_id),
                role="user",
                kind="text",
                content=text,
                status="complete",
                meta=user_meta,
            )
            self.storage.update_chat_session(int(chat_id), status="running", last_error="")
            self._notify(chat, force=True)
            threading.Thread(
                target=self._cli_turn_worker,
                args=(int(chat_id), actual_prompt, turn_id),
                name=f"cli-turn-{chat_id}",
                daemon=True,
            ).start()
            return self.detail(int(chat_id))

        wait_deadline = time.time() + 30.0
        while time.time() < wait_deadline:
            with state.lock:
                still_booting = state.booting
                client_alive = bool(state.client and state.client.alive())
            if not still_booting:
                break
            time.sleep(0.15)
        chat = self.storage.get_chat_session(int(chat_id)) or chat
        chat = self._heal_stale_status(chat, state, engine)
        need_boot = False
        with state.lock:
            client_alive = bool(state.client and state.client.alive())
            if (not client_alive or chat.get("status") in ("error", "interrupted", "created", "running")) and not state.booting:
                state.booting = True
                need_boot = True
        if need_boot:
            self._boot_worker(int(chat_id))
        chat = self.storage.get_chat_session(int(chat_id)) or chat
        carryover = str(((chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
        if carryover:
            actual_prompt = f"{carryover}\n\n{actual_prompt}".strip()
            self.storage.update_chat_session(int(chat_id), meta_patch={"pendingCarryover": ""})
        with state.lock:
            client = state.client
            if not client or not client.alive() or state.booting or chat.get("status") != "ready":
                err_hint = str(chat.get("last_error") or "").strip()
                detail_msg = f"：{err_hint}" if err_hint else ""
                raise ValueError(f"会话尚未就绪（{chat.get('status') or 'starting'}）{detail_msg}")
            turn_id = uuid.uuid4().hex[:12]
            state.prompt_active = True
            state.prompt_turn_id = turn_id
            state.prompt_had_output = False
            state.active_text_key = ""
            state.active_thought_key = ""
            state.stream_segment = 0
        self._set_activity(int(chat_id), "waiting", f"已发送给 {spec.get('label') or chat.get('harness')}，等待客户端响应…")
        user_meta = {"actor": actor, "turnId": turn_id, "source": "cockpit"}
        if handoff_attachments:
            user_meta["handoffAttachments"] = handoff_attachments
            user_meta["handoffPayload"] = actual_prompt
        if message_meta:
            user_meta.update(message_meta)
        self.storage.add_chat_message(
            int(chat_id),
            role="user",
            kind="text",
            content=text,
            status="complete",
            meta=user_meta,
        )
        self.storage.update_chat_session(int(chat_id), status="running")
        self._notify(chat, force=True)
        threading.Thread(target=self._prompt_worker, args=(int(chat_id), actual_prompt, turn_id), name=f"acp-prompt-{chat_id}", daemon=True).start()
        return self.detail(int(chat_id))

    def _cli_turn_worker(self, chat_id: int, text: str, turn_id: str) -> None:
        state = self._state(chat_id)
        stop_reason = "error"
        error_text = ""
        try:
            chat = self.storage.get_chat_session(chat_id) or {}
            spec = self._harness_spec(str(chat.get("harness") or ""))
            binary = str(spec.get("resolvedPath") or spec.get("binary") or "")
            cwd = str(chat.get("cwd") or self.repo_root)
            sid = str(chat.get("acp_session_id") or "")
            with state.lock:
                runner = state.turn_runner or CliTurnRunner()
                cancel_event = state.cancel_event

            def on_session_id(new_sid: str) -> None:
                if new_sid:
                    self.storage.update_chat_session(chat_id, acp_session_id=new_sid)

            def on_text_delta(msg_key: str, delta: str) -> None:
                with state.lock:
                    state.prompt_had_output = True
                self._upsert_chunk(chat_id, "assistant", "text", f"{turn_id}:{msg_key}", delta, True, turn_id)
                row = self.storage.get_chat_session(chat_id)
                if row:
                    self._notify(row)

            def on_thought_delta(msg_key: str, delta: str) -> None:
                self._upsert_chunk(chat_id, "assistant", "thought", f"{turn_id}:{msg_key}", delta, True, turn_id)
                row = self.storage.get_chat_session(chat_id)
                if row:
                    self._notify(row)

            def on_tool_update(tool_key: str, title: str, kind: str, status: str, detail: str) -> None:
                content = title
                if kind or status:
                    content += f"\n{kind} / {status}".strip(" /")
                if detail:
                    content += f"\n{detail}"
                self._upsert_replace(
                    chat_id,
                    "tool",
                    "tool",
                    f"{turn_id}:{tool_key}",
                    content.strip(),
                    "streaming" if status in ("pending", "in_progress", "running") else "complete",
                    {"turnId": turn_id, "toolStatus": status},
                )
                row = self.storage.get_chat_session(chat_id)
                if row:
                    self._notify(row)

            def on_usage(usage: dict[str, Any]) -> None:
                self.storage.update_chat_session(chat_id, meta_patch={"usage": usage})

            res = runner.run_turn(
                str(chat.get("harness") or ""),
                binary,
                cwd,
                text,
                session_id=sid,
                model=str(chat.get("model") or ""),
                permission_mode=str(chat.get("permission_mode") or "default"),
                effort=str(chat.get("effort") or ""),
                on_session_id=on_session_id,
                on_text_delta=on_text_delta,
                on_thought_delta=on_thought_delta,
                on_tool_update=on_tool_update,
                on_usage=on_usage,
                on_stderr=lambda line, cid=chat_id: self._on_process_log(cid, line),
                cancel_event=cancel_event,
            )
            if res.get("sessionId"):
                self.storage.update_chat_session(chat_id, acp_session_id=str(res["sessionId"]))
            stop_reason = str(res.get("stopReason") or "end_turn")
            error_text = str(res.get("error") or "")
        except Exception as exc:
            error_text = str(exc)
        finally:
            with state.lock:
                had_output = state.prompt_had_output
            final_status = "cancelled" if stop_reason == "cancelled" else ("error" if error_text else "complete")
            self._finalize_streaming_messages(chat_id, turn_id, final_status)
            if error_text:
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="CLI 执行失败: " + error_text[:1800],
                    status="error",
                    meta={"turnId": turn_id},
                )
                self.storage.update_chat_session(chat_id, status="error", last_error=error_text[:1200])
            elif stop_reason != "cancelled" and not had_output:
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="目标客户端未返回任何有效输出（可能提前退出或上下文被拒绝），请重试或重连。",
                    status="error",
                    meta={"turnId": turn_id},
                )
                self.storage.update_chat_session(chat_id, status="ready", last_error="")
            else:
                self.storage.update_chat_session(chat_id, status="ready", last_error="")
            with state.lock:
                state.prompt_active = False
                state.prompt_turn_id = ""
                state.prompt_had_output = False
                state.active_text_key = ""
                state.active_thought_key = ""
                state.live_activity = {}
                state.turn_runner = None
                state.cancel_event = None
            row = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat", "status": final_status}
            self._notify(row, force=True)

    def _prompt_worker(self, chat_id: int, text: str, turn_id: str) -> None:
        state = self._state(chat_id)
        stop_reason = "error"
        error_text = ""
        try:
            chat = self.storage.get_chat_session(chat_id) or {}
            sid = str(chat.get("acp_session_id") or "")
            client = state.client
            if not client or not sid:
                raise AcpProcessError("ACP session is not available")
            result = client.prompt(sid, text)
            stop_reason = str(result.get("stopReason") or "end_turn")
        except Exception as exc:
            error_text = str(exc)
        finally:
            with state.lock:
                had_output = state.prompt_had_output
            final_status = "cancelled" if stop_reason == "cancelled" else ("error" if error_text else "complete")
            self._finalize_streaming_messages(chat_id, turn_id, final_status)
            if error_text:
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="ACP 执行失败: " + error_text[:1800],
                    status="error",
                    meta={"turnId": turn_id},
                )
                self.storage.update_chat_session(chat_id, status="error", last_error=error_text[:1200])
            elif stop_reason != "cancelled" and not had_output:
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="目标客户端未返回任何有效内容（可能连接中断或提前结束），请点击重试或重连。",
                    status="error",
                    meta={"turnId": turn_id},
                )
                self.storage.update_chat_session(chat_id, status="ready", last_error="")
            else:
                self.storage.update_chat_session(chat_id, status="ready", last_error="")
            self._cancel_pending_permissions(chat_id, "turn-ended")
            with state.lock:
                state.prompt_active = False
                state.prompt_turn_id = ""
                state.prompt_had_output = False
                state.active_text_key = ""
                state.active_thought_key = ""
                state.live_activity = {}
            row = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat", "status": final_status}
            self._notify(row, force=True)

    def cancel(self, chat_id: int, actor: str = "") -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        state = self._state(int(chat_id))
        self._cancel_pending_permissions(int(chat_id), actor or "operator")
        with state.lock:
            if state.cancel_event is not None:
                state.cancel_event.set()
            runner = state.turn_runner
            client = state.client
        if runner is not None:
            runner.cancel()
        sid = str(chat.get("acp_session_id") or "")
        if client and sid:
            try:
                client.cancel(sid)
            except Exception:
                pass
        return self.detail(int(chat_id))

    def rollback_and_resend(
        self,
        chat_id: int,
        message_id: int,
        text: str | None = None,
        actor: str = "",
        model: str = "",
        permission_mode: str = "",
        effort: str = "",
    ) -> dict:
        cid = int(chat_id or 0)
        mid = int(message_id or 0)
        chat = self.storage.get_chat_session(cid)
        if not chat:
            raise ValueError(f"聊天会话 #{cid} 不存在")
        msg = self.storage.get_chat_message(cid, mid)
        if not msg or msg.get("role") != "user":
            raise ValueError("只能编辑或重发已发送的用户消息")
        state = self._state(cid)
        with state.lock:
            is_active = state.prompt_active
        if is_active:
            self.cancel(cid, actor=actor)
            deadline = time.time() + 1.5
            while time.time() < deadline:
                with state.lock:
                    if not state.prompt_active:
                        break
                time.sleep(0.08)
        msg_meta = msg.get("meta") or {}
        orig_sources = [
            {
                "key": a.get("key") or "",
                "sourceType": a.get("sourceType") or "",
                "sourceId": a.get("sourceId") or "",
                "harness": a.get("harness") or "",
                "title": a.get("title") or "",
            }
            for a in (msg_meta.get("handoffAttachments") or [])
            if isinstance(a, dict) and a.get("key")
        ]
        new_text = str(text if text is not None else (msg.get("content") or "")).strip()
        if not new_text and not orig_sources:
            raise ValueError("消息不能为空")

        # 回退此消息及其后的所有轮次，并重置底层 CLI/ACP 会话句柄，避免保留已回退的未来上下文
        self.storage.delete_chat_messages_from(cid, mid)
        with state.lock:
            client = state.client
            state.client = None
            state.booting = False
            state.prompt_active = False
            state.prompt_turn_id = ""
            state.live_activity = {}
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        self.storage.update_chat_session(
            cid,
            acp_session_id="",
            status="created",
            last_error="",
            meta_patch={"cliSessionId": ""},
        )

        spec = self._harness_spec(str(chat.get("harness") or ""))
        engine = self._chat_engine(spec)
        prior_prefix = ""
        if engine != "openai-api":
            prior = [
                m for m in (self.storage.list_chat_messages(cid, limit=80) or [])
                if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
            ]
            if prior:
                lines = ["[以下为回退后保留的前序对话上下文，请在此基础上继续响应最新一条用户消息]"]
                for pm in prior[-10:]:
                    r_lbl = "用户" if pm.get("role") == "user" else "助手"
                    lines.append(f"{r_lbl}: {str(pm.get('content') or '')[:1200]}")
                lines.append("[前序对话结束，以下是本次修改/重发的用户消息]")
                prior_prefix = "\n".join(lines)

        edit_meta = {"editedFromId": mid} if text is not None else {"resentFromId": mid}
        return self.send_message(
            cid,
            new_text,
            actor=actor,
            message_meta=edit_meta,
            model=model,
            permission_mode=permission_mode,
            effort=effort,
            handoff_sources=orig_sources or None,
            prompt_prefix=prior_prefix,
        )

    def update_chat_settings(
        self,
        chat_id: int,
        *,
        model: str | None = None,
        permission_mode: str | None = None,
        effort: str | None = None,
        cwd: str | None = None,
        title: str | None = None,
    ) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        fields: dict[str, Any] = {}
        if model is not None:
            fields["model"] = str(model).strip()[:160]
        if permission_mode is not None:
            fields["permission_mode"] = str(permission_mode or "default").strip()[:64]
        if effort is not None:
            fields["effort"] = str(effort).strip()[:40]
        if title is not None:
            fields["title"] = str(title).strip()[:160]
        if cwd is not None and str(cwd).strip():
            fields["cwd"] = self._resolve_cwd({}, str(cwd))
        if fields:
            self.storage.update_chat_session(int(chat_id), **fields)
        engine = str((chat.get("meta") or {}).get("chatEngine") or ("acp" if chat.get("harness") == "devin" else "cli-turn"))
        if permission_mode is not None and engine == "acp":
            self._apply_permission_mode(int(chat_id), str(permission_mode or "default"))
        if permission_mode is not None and _is_bypass_mode(permission_mode):
            for prow in self.storage.list_chat_permissions(int(chat_id), status="pending", limit=20):
                opt_id = _pick_auto_allow_option(prow.get("options") or [])
                if opt_id:
                    self.resolve_permission(int(prow["id"]), option_id=opt_id, actor="auto-bypass")
        return self.detail(int(chat_id))

    def workspace_diff(self, chat_id: int, max_chars: int = 24000) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        cwd = str(chat.get("cwd") or self.repo_root)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            st = subprocess.run(
                ["git", "-C", cwd, "status", "--short"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6, creationflags=flags,
            )
            if st.returncode != 0:
                return {"ok": True, "cwd": cwd, "isGit": False, "files": [], "diff": "", "truncated": False}
            files = [line for line in st.stdout.splitlines() if line.strip()][:120]
            df = subprocess.run(
                ["git", "-C", cwd, "diff", "--no-color", "HEAD"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, creationflags=flags,
            )
            raw_diff = df.stdout or ""
            if not raw_diff.strip():
                df2 = subprocess.run(
                    ["git", "-C", cwd, "diff", "--no-color"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, creationflags=flags,
                )
                raw_diff = df2.stdout or ""
            truncated = len(raw_diff) > max_chars
            return {
                "ok": True,
                "cwd": cwd,
                "isGit": True,
                "files": files,
                "diff": raw_diff[:max_chars],
                "truncated": truncated,
            }
        except Exception as exc:
            return {"ok": False, "cwd": cwd, "error": str(exc)}

    def fork_chat(
        self,
        source_chat_id: int,
        *,
        target_harness: str = "",
        cwd: str = "",
        model: str = "",
        permission_mode: str = "",
        effort: str = "",
        actor: str = "",
        instruction: str = "",
    ) -> dict:
        src = self.storage.get_chat_session(int(source_chat_id))
        if not src:
            raise ValueError(f"源会话 #{source_chat_id} 不存在")
        harness = str(target_harness or src.get("harness") or "codex")
        tid = int(src.get("task_id") or 0)
        resolved_cwd = str(cwd or src.get("cwd") or self.repo_root)
        title = f"Fork · {src.get('title') or ('#' + str(source_chat_id))}"[:160]
        if tid > 0:
            return self.open_chat(
                task_id=tid,
                harness=harness,
                cwd=resolved_cwd,
                model=model,
                permission_mode=permission_mode or str(src.get("permission_mode") or "default"),
                effort=effort or str(src.get("effort") or ""),
                actor=actor,
                context={"source": f"chat:{source_chat_id}", "sourceChatId": int(source_chat_id), "instruction": instruction},
                force_seed=True,
                new_session=True,
                title=title,
            )
        seed, _ = session_discovery.format_handoff_bundle(
            self.storage, [{"key": f"board_chat:{source_chat_id}"}],
            instruction or "继续这段会话，先交代当前进展和待办。", target_harness=harness,
        )
        return self.open_chat(
            task_id=0,
            harness=harness,
            cwd=resolved_cwd,
            model=model,
            permission_mode=permission_mode or str(src.get("permission_mode") or "default"),
            effort=effort or str(src.get("effort") or ""),
            actor=actor,
            seed_prompt=seed,
            force_seed=True,
            new_session=True,
            title=title,
        )

    def open_in_terminal(self, chat_id: int) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        spec = self._harness_spec(str(chat.get("harness") or ""))
        binary = str(spec.get("resolvedPath") or spec.get("binary") or "")
        cwd = str(chat.get("cwd") or self.repo_root)
        sid = str(chat.get("acp_session_id") or "")
        model = str(chat.get("model") or "")
        argv = build_terminal_resume_argv(str(chat.get("harness") or ""), binary, session_id=sid, model=model)
        runs_dir = Path(self.runner.runs_dir) if hasattr(self.runner, "runs_dir") else Path(self.repo_root) / "var" / "board" / "runs"
        return client_launcher.open_cli_terminal(
            spec,
            cwd,
            runs_dir,
            prompt="",
            model=model,
            run_id=int(chat_id),
            argv_override=argv,
        )

    def close(self, chat_id: int, actor: str = "") -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        state = self._state(int(chat_id))
        with state.lock:
            client = state.client
            state.client = None
            state.prompt_active = False
        self.storage.update_chat_session(int(chat_id), status="closed", process_pid=None)
        sid = str(chat.get("acp_session_id") or "")
        if client:
            if sid:
                client.close_session(sid)
            client.close()
        self._cancel_pending_permissions(int(chat_id), actor or "operator")
        row = self.storage.get_chat_session(int(chat_id)) or chat
        self._notify(row, force=True)
        return self.detail(int(chat_id))

    def set_config_option(self, chat_id: int, config_id: str, value: Any, actor: str = "") -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        state = self._state(int(chat_id))
        client = state.client
        sid = str(chat.get("acp_session_id") or "")
        if not client or not client.alive() or not sid:
            raise ValueError("ACP 会话未连接")
        result = client.set_config_option(sid, str(config_id), value)
        if result.get("configOptions"):
            self.storage.update_chat_session(int(chat_id), meta_patch={"configOptions": result.get("configOptions")})
        return self.detail(int(chat_id))

    # --------------------------------------------------------- ACP callbacks
    def _on_process_log(self, chat_id: int, line: str) -> None:
        line = str(line or "").strip()
        if not line:
            return
        state = self._state(chat_id)
        with state.lock:
            if state.live_activity:
                state.live_activity["lastLog"] = line[:240]
                state.live_activity["updatedAt"] = time.time()
        # Keep the last few stderr lines in session metadata for diagnosis without
        # turning every line into a chat message.
        chat = self.storage.get_chat_session(chat_id) or {}
        meta = chat.get("meta") or {}
        rows = list(meta.get("stderrTail") or [])
        rows.append(line[:500])
        self.storage.update_chat_session(chat_id, meta_patch={"stderrTail": rows[-8:]})

    def _on_process_exit(self, chat_id: int, code: int | None, exited_client: AcpClient | None = None) -> None:
        state = self._state(chat_id)
        with state.lock:
            if exited_client is not None and state.client is not None and state.client is not exited_client:
                return
            was_prompt = state.prompt_active
            turn_id = state.prompt_turn_id
            state.client = None
            state.prompt_active = False
        self._cancel_pending_permissions(chat_id, "process-exited")
        if was_prompt:
            self._finalize_streaming_messages(chat_id, turn_id, "error")
        chat = self.storage.get_chat_session(chat_id)
        if chat and chat.get("status") not in ("closed",):
            existing_err = str(chat.get("last_error") or "").strip()
            msg = existing_err if (chat.get("status") == "error" and existing_err) else f"ACP process exited unexpectedly (code={code})"
            self.storage.update_chat_session(
                chat_id,
                status="error",
                process_pid=None,
                last_error=msg,
            )
            row = self.storage.get_chat_session(chat_id) or chat
            self._notify(row, event_type="chat_error", force=True)

    def _on_acp_update(self, chat_id: int, params: dict[str, Any]) -> None:
        state = self._state(chat_id)
        with state.lock:
            if state.skip_replay:
                return
            prompt_active = state.prompt_active
            turn_id = state.prompt_turn_id
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            return
        kind = str(update.get("sessionUpdate") or "")
        if kind == "user_message_chunk":
            # The operator's own cockpit message is already persisted. During replay
            # there is no active turn, so preserve the native user message.
            if prompt_active:
                return
            self._upsert_chunk(chat_id, "user", "text", "user:" + str(update.get("messageId") or uuid.uuid4().hex), _content_text(update.get("content")), False, turn_id)
        elif kind == "agent_message_chunk":
            text = _content_text(update.get("content"))
            if text:
                raw_mid = str(update.get("messageId") or "").strip()
                with state.lock:
                    state.prompt_had_output = True
                    if raw_mid:
                        msg_key = f"agent:{turn_id}:{raw_mid}"
                        state.active_text_key = msg_key
                    else:
                        if not state.active_text_key:
                            state.active_text_key = f"agent:{turn_id}:seg{state.stream_segment}"
                        msg_key = state.active_text_key
                self._set_activity(chat_id, "streaming", "正在流式输出回复…")
                self._upsert_chunk(chat_id, "assistant", "text", msg_key, text, prompt_active, turn_id)
        elif kind == "agent_thought_chunk":
            text = _content_text(update.get("content"))
            if text:
                raw_mid = str(update.get("messageId") or "").strip()
                with state.lock:
                    if raw_mid:
                        t_key = f"thought:{turn_id}:{raw_mid}"
                        state.active_thought_key = t_key
                    else:
                        if not state.active_thought_key:
                            state.active_thought_key = f"thought:{turn_id}:seg{state.stream_segment}"
                        t_key = state.active_thought_key
                self._set_activity(chat_id, "thinking", "客户端正在思考推理…")
                self._upsert_chunk(chat_id, "assistant", "thought", t_key, text, prompt_active, turn_id)
        elif kind in ("tool_call", "tool_call_update"):
            tool_id = str(update.get("toolCallId") or "")
            if not tool_id:
                return
            with state.lock:
                if kind == "tool_call" and (state.active_text_key or state.active_thought_key):
                    state.stream_segment += 1
                    state.active_text_key = ""
                    state.active_thought_key = ""
            key = "tool:" + tool_id
            existing = self.storage.get_chat_message_by_key(chat_id, key)
            prev_meta = (existing or {}).get("meta") or {}
            merged = dict(prev_meta.get("tool") or {}) if isinstance(prev_meta.get("tool"), dict) else {}
            merged.update({k: v for k, v in update.items() if v is not None})
            content = _tool_summary(update, merged)
            tool_title = str(merged.get("title") or "工具调用")
            self._set_activity(chat_id, "tool", f"正在执行：{tool_title[:60]}", tool_name=tool_title)
            self._upsert_replace(
                chat_id,
                "tool",
                "tool",
                key,
                content,
                "streaming" if str(update.get("status") or "") in ("pending", "in_progress") else "complete",
                {"tool": merged, "turnId": turn_id},
            )
        elif kind in ("plan", "plan_update"):
            plan_id = str(update.get("planId") or update.get("id") or "current")
            self._upsert_replace(chat_id, "assistant", "plan", "plan:" + plan_id, _plan_summary(update), "complete", {"plan": update, "turnId": turn_id})
        elif kind == "notice":
            text = str(update.get("text") or update.get("message") or "")
            if text:
                self.storage.add_chat_message(chat_id, role="system", kind="notice", content=text, status="complete", meta={"notice": update})
        elif kind == "usage_update":
            self.storage.update_chat_session(chat_id, meta_patch={"usage": update})
        elif kind == "config_options_update":
            if update.get("configOptions"):
                self.storage.update_chat_session(chat_id, meta_patch={"configOptions": update.get("configOptions")})
        elif kind == "session_info_update":
            title = str(update.get("title") or "")
            if title:
                self.storage.update_chat_session(chat_id, title=title[:160])
        chat = self.storage.get_chat_session(chat_id)
        if chat:
            self._notify(chat)

    def _upsert_chunk(self, chat_id: int, role: str, kind: str, key: str, chunk: str, streaming: bool, turn_id: str) -> None:
        if not chunk:
            return
        existing = self.storage.get_chat_message_by_key(chat_id, key)
        status = "streaming" if streaming else "complete"
        if existing:
            self.storage.update_chat_message(
                existing["id"],
                content=str(existing.get("content") or "") + chunk,
                status=status,
                meta_patch={"turnId": turn_id} if turn_id else None,
            )
        else:
            self.storage.add_chat_message(
                chat_id,
                role=role,
                kind=kind,
                message_key=key,
                content=chunk,
                status=status,
                meta={"turnId": turn_id} if turn_id else {},
            )

    def _upsert_replace(self, chat_id: int, role: str, kind: str, key: str, content: str, status: str, meta: dict) -> None:
        existing = self.storage.get_chat_message_by_key(chat_id, key)
        if existing:
            merged_meta = dict(existing.get("meta") or {})
            merged_meta.update(meta or {})
            self.storage.update_chat_message(existing["id"], content=content, status=status, meta_patch=merged_meta)
        else:
            self.storage.add_chat_message(chat_id, role=role, kind=kind, message_key=key, content=content, status=status, meta=meta or {})

    def _finalize_streaming_messages(self, chat_id: int, turn_id: str, status: str) -> None:
        for row in self.storage.list_chat_messages(chat_id, limit=1000):
            if row.get("status") != "streaming":
                continue
            if turn_id and str((row.get("meta") or {}).get("turnId") or "") not in ("", str(turn_id)):
                continue
            self.storage.update_chat_message(row["id"], status=status)

    # ----------------------------------------------------------- elicitation
    def _on_elicitation(self, chat_id: int, params: dict[str, Any]) -> dict[str, Any]:
        mode = str(params.get("mode") or "")
        url = str(params.get("url") or "")
        message = str(params.get("message") or "CLI 需要用户在浏览器中完成授权")
        json_id = str(params.get("_requestId") or "")
        if mode == "url" and url:
            options = [
                {"optionId": "accept", "name": "打开浏览器授权", "kind": "allow_once"},
                {"optionId": "decline", "name": "拒绝", "kind": "reject_once"},
            ]
            title = "浏览器授权请求"
            description = message + "\n\n" + url
        else:
            options = [
                {"optionId": "decline", "name": "关闭", "kind": "reject_once"},
            ]
            title = "CLI 信息请求"
            description = message + "\n\n网关暂未实现该表单；请选择关闭。"
        perm = self.storage.create_chat_permission(
            chat_id,
            json_request_id=json_id,
            acp_session_id=str(params.get("sessionId") or ""),
            title=title,
            description=description,
            subject={"elicitation": {k: v for k, v in params.items() if k != "_requestId"}},
            options=options,
        )
        state = self._state(chat_id)
        event = threading.Event()
        with state.lock:
            state.permission_events[int(perm["id"])] = event
            if json_id:
                state.permission_by_json_id[json_id] = int(perm["id"])
        chat = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat"}
        self._notify(chat, event_type="chat_permission", force=True)
        event.wait()
        row = self.storage.get_chat_permission(int(perm["id"])) or {}
        with state.lock:
            state.permission_events.pop(int(perm["id"]), None)
            if json_id:
                state.permission_by_json_id.pop(json_id, None)
        if row.get("status") == "selected" and row.get("selected_option_id") == "accept" and mode == "url" and url:
            try:
                webbrowser.open(url, new=2)
            except Exception:
                pass
            return {"action": "accept"}
        if row.get("status") == "selected" and row.get("selected_option_id") == "decline":
            return {"action": "decline"}
        return {"action": "cancel"}

    # ----------------------------------------------------------- permissions
    def _on_permission(self, chat_id: int, params: dict[str, Any]) -> dict[str, Any]:
        tool_call = params.get("toolCall") or {}
        title = str(tool_call.get("title") or params.get("title") or "权限请求")
        description = str(tool_call.get("description") or params.get("description") or "")
        options = params.get("options") or []
        json_id = str(params.get("_requestId") or "")
        chat_row = self.storage.get_chat_session(chat_id) or {}
        if _is_bypass_mode(str(chat_row.get("permission_mode") or "")):
            auto_opt = _pick_auto_allow_option(options if isinstance(options, list) else [])
            if auto_opt:
                perm = self.storage.create_chat_permission(
                    chat_id,
                    json_request_id=json_id,
                    acp_session_id=str(params.get("sessionId") or ""),
                    title=title,
                    description=description,
                    subject=tool_call if isinstance(tool_call, dict) else {},
                    options=options if isinstance(options, list) else [],
                )
                self.storage.resolve_chat_permission(int(perm["id"]), status="selected", option_id=auto_opt, resolver="auto-bypass")
                return {"outcome": {"outcome": "selected", "optionId": auto_opt}}
        perm = self.storage.create_chat_permission(
            chat_id,
            json_request_id=json_id,
            acp_session_id=str(params.get("sessionId") or ""),
            title=title,
            description=description,
            subject=tool_call if isinstance(tool_call, dict) else {},
            options=options if isinstance(options, list) else [],
        )
        state = self._state(chat_id)
        event = threading.Event()
        with state.lock:
            state.permission_events[int(perm["id"])] = event
            if json_id:
                state.permission_by_json_id[json_id] = int(perm["id"])
        chat = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat"}
        self._notify(chat, event_type="chat_permission", force=True)
        event.wait()
        row = self.storage.get_chat_permission(int(perm["id"])) or {}
        with state.lock:
            state.permission_events.pop(int(perm["id"]), None)
            if json_id:
                state.permission_by_json_id.pop(json_id, None)
        if row.get("status") == "selected" and row.get("selected_option_id"):
            return {"outcome": {"outcome": "selected", "optionId": str(row.get("selected_option_id"))}}
        return {"outcome": {"outcome": "cancelled"}}

    def resolve_permission(self, permission_id: int, option_id: str = "", actor: str = "") -> dict:
        row = self.storage.get_chat_permission(int(permission_id))
        if not row:
            raise ValueError(f"权限请求 #{permission_id} 不存在")
        option_id = str(option_id or "")
        if row.get("status") == "pending":
            if option_id:
                row = self.storage.resolve_chat_permission(int(permission_id), status="selected", option_id=option_id, resolver=actor) or row
            else:
                row = self.storage.resolve_chat_permission(int(permission_id), status="cancelled", resolver=actor) or row
        if option_id == "switch_bypass":
            cid = int(row.get("chat_id") or 0)
            if cid:
                c_row = self.storage.get_chat_session(cid) or {}
                next_mode = "dangerous" if str(c_row.get("harness") or "") == "devin" else "bypass"
                self.storage.update_chat_session(cid, permission_mode=next_mode, meta_patch={"appliedPermissionMode": "bypass"})
        state = self._state(int(row.get("chat_id") or 0))
        with state.lock:
            event = state.permission_events.get(int(permission_id))
        if event:
            event.set()
        chat = self.storage.get_chat_session(int(row.get("chat_id") or 0)) or {"id": row.get("chat_id"), "task_id": 0, "harness": "chat"}
        self._notify(chat, event_type="chat_permission", force=True)
        return {"permission": _permission_public(row), "chat": self.detail(int(row.get("chat_id") or 0))}

    def _on_inbound_cancel(self, chat_id: int, request_id: Any) -> None:
        key = str(request_id or "")
        if not key:
            return
        state = self._state(chat_id)
        with state.lock:
            perm_id = state.permission_by_json_id.get(key)
        if perm_id:
            self.storage.resolve_chat_permission(perm_id, status="cancelled", resolver="agent-cancelled")
            with state.lock:
                event = state.permission_events.get(int(perm_id))
            if event:
                event.set()

    def _cancel_pending_permissions(self, chat_id: int, resolver: str) -> None:
        state = self._state(chat_id)
        pending = self.storage.list_chat_permissions(chat_id, status="pending", limit=100)
        for row in pending:
            self.storage.resolve_chat_permission(int(row["id"]), status="cancelled", resolver=resolver)
        with state.lock:
            events = list(state.permission_events.values())
        for event in events:
            event.set()
