"""Interactive ACP chat runtime for the maintenance gateway.

One gateway chat row maps to one native CLI agent session. Devin (and future
ACP-capable harnesses) keep running as child processes while operators send
follow-up prompts from the cockpit. Messages and permission decisions are
persisted in SQLite so the transcript survives a gateway restart.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Callable

from . import acp_config, acp_engine, context_enricher, session_discovery
from .acp_client import AcpClient, AcpProcessError, RpcError
from .chat_runtime_support import (
    DEFAULT_CONTEXT_BUDGET,
    ChatRuntimeSupportMixin,
    _ATTACHMENT_INLINE_TEXT_MAX,
    _ATTACHMENT_KINDS,
    _ATTACHMENT_MAX_BYTES,
    _BYPASS_MODES,
    _ChatState,
    _STDERR_FLUSH_SEC,
    _chat_public,
    _clip_json,
    _content_text,
    _extract_root_error_summary,
    _is_auth_error_text,
    _is_bypass_mode,
    _is_rate_limit_error_text,
    _is_recoverable_acp_error,
    _is_recoverable_session_error,
    _is_session_locked_error,
    _iso,
    _message_public,
    _permission_public,
    _pick_auto_allow_option,
    _plan_summary,
    _tool_summary,
)
from .cli_chat_driver import CliTurnRunner, supports_cli_chat
from .client_family import family_harnesses

_LOG = logging.getLogger(__name__)

# 权限/表单等待上限（秒）：ACP 的 session/request_permission 会同步阻塞整轮会话，
# 若权限卡片一直无人处理，曾表现为"一直在执行但无任何进度"。超时自动取消，让回合能收尾。
_PERMISSION_WAIT_SEC = float(os.environ.get("FLOWOPS_PERMISSION_WAIT_SEC") or 900)
_STALL_HINT_SEC = int(os.environ.get("FLOWOPS_STALL_HINT_SEC") or 120)
# ACP 会话事件空闲上限（秒）：超过则自动 session/cancel，若无响应再升级强杀进程树。
_ACP_IDLE_CANCEL_SEC = float(os.environ.get("FLOWOPS_ACP_IDLE_CANCEL_SEC") or 900)
# cli-turn（codex/claude 等单次 exec）同款空闲上限；缺省沿用 ACP 值。
_CLI_IDLE_CANCEL_SEC = float(os.environ.get("FLOWOPS_CLI_IDLE_CANCEL_SEC") or _ACP_IDLE_CANCEL_SEC)
# 首包超时（秒）：发送后一直无任何协议输出/工具事件则判假死收尾，防止死线程长期挂起。
_FIRST_EVENT_TIMEOUT_SEC = float(os.environ.get("FLOWOPS_FIRST_EVENT_TIMEOUT_SEC") or 300)
# ACP 冷启动超时（秒，非浏览器授权等待阶段）。
_BOOT_TIMEOUT_SEC = float(os.environ.get("FLOWOPS_ACP_BOOT_TIMEOUT_SEC") or 240)
# 巡检周期：发现 running/starting 但进程/线程已死、掉线后未重踢的 seed 等异常并自愈。
_SUPERVISOR_INTERVAL_SEC = float(os.environ.get("FLOWOPS_CHAT_SUPERVISOR_SEC") or 25)


class AcpChatManager(ChatRuntimeSupportMixin):
    def __init__(self, board: Any, repo_root: str):
        self.board = board
        self.storage = board.storage
        self.runner = board.runner
        self.repo_root = os.path.abspath(repo_root)
        self._states: dict[int, _ChatState] = {}
        self._states_lock = threading.RLock()
        self._chunk_buf = acp_engine.StreamingChunkBuffer()
        self._stop = threading.Event()
        threading.Thread(target=self._supervisor_loop, name="acp-chat-supervisor", daemon=True).start()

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
                "lastProgressAt": now,
            }

    def _clear_activity(self, chat_id: int) -> None:
        state = self._state(int(chat_id))
        with state.lock:
            state.live_activity = {}

    def _state(self, chat_id: int) -> _ChatState:
        with self._states_lock:
            state = self._states.get(int(chat_id))
            if state is None:
                state = _ChatState()
                self._states[int(chat_id)] = state
            return state

    # ------------------------------------------------------------ supervisor
    def _supervisor_loop(self) -> None:
        """后台巡检：网关重启或漏收 exit 事件后，把永远挂着的 running/starting 会话
        标为 interrupted，并重新拉起掉线时没发出去的 pending seed。"""
        while not self._stop.wait(_SUPERVISOR_INTERVAL_SEC):
            try:
                self._supervisor_sweep()
            except Exception:
                pass

    def _supervisor_sweep(self) -> None:
        try:
            rows = self.storage.list_chat_sessions(include_closed=False, limit=200)
        except Exception:
            return
        for row in rows or []:
            cid = int(row.get("id") or 0)
            if cid <= 0:
                continue
            status = str(row.get("status") or "")
            meta = row.get("meta") or {}
            engine = str(meta.get("chatEngine") or ("acp" if row.get("harness") == "devin" else "cli-turn"))
            state = self._state(cid)
            if status in ("running", "starting"):
                healed = self._heal_stale_status(row, state, engine)
                if str(healed.get("status") or "") != status:
                    try:
                        self.storage.add_chat_message(
                            cid,
                            role="system",
                            kind="notice",
                            message_key=f"sweep-heal:{cid}:{healed.get('status')}:{int(time.time())}",
                            content="检测到客户端进程已退出，本轮已标记中断；点击「重连」后可继续发送。",
                            status="complete",
                        )
                    except Exception:
                        pass
                    self._notify(healed, event_type="chat_error", force=True)
            pending = meta.get("pendingSeed") or {}
            if str(pending.get("status") or "") in ("pending", "sending"):
                try:
                    self._ensure_seed_worker(cid)
                except Exception:
                    pass

    def _notify(self, chat: dict, event_type: str = "chat_update", force: bool = False) -> None:
        cid = int(chat.get("id") or 0)
        state = self._state(cid)
        state.notify_meta = {
            "id": cid,
            "task_id": int(chat.get("task_id") or 0),
            "harness": str(chat.get("harness") or "chat"),
            "status": str(chat.get("status") or ""),
        }
        now = time.time()
        if not force and now - state.last_notify < 0.12:
            return
        state.last_notify = now
        try:
            self.board.notify_change(
                event_type,
                task_id=state.notify_meta["task_id"],
                actor=state.notify_meta["harness"],
                payload={"chatId": chat.get("id"), "status": state.notify_meta["status"]},
            )
        except Exception:
            pass

    def _notify_cached(self, chat_id: int) -> None:
        state = self._state(int(chat_id))
        if time.time() - state.last_notify < 0.12:
            return
        meta = state.notify_meta
        if not meta:
            row = self.storage.get_chat_session(int(chat_id))
            if row:
                self._notify(row)
            return
        self._notify(meta)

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

    def _heal_stale_status(self, row: dict, state: _ChatState, engine: str) -> dict:
        cid = int(row.get("id") or 0)
        if cid <= 0:
            return row
        now = time.time()
        stale_client = None
        turn_to_finalize = ""
        with state.lock:
            alive = bool(state.client and state.client.alive())
            # 1. 识破已退出却未清理标记的僵尸工作线程（刚启动 0.5s 内不误判，避免与异步启动返回值竞态）
            if (
                state.prompt_active
                and state.worker_thread is not None
                and not state.worker_thread.is_alive()
                and (now - state.prompt_started_at) >= 0.5
            ):
                turn_to_finalize = state.prompt_turn_id
                state.prompt_active = False
                state.prompt_turn_id = ""
                state.prompt_had_output = False
                state.live_activity = {}
                state.worker_thread = None
                state.cancel_event = None
                state.turn_runner = None
            # 2. 识破已死亡或非授权阶段超时卡死的启动线程
            if state.booting:
                boot_dead = state.boot_thread is not None and not state.boot_thread.is_alive()
                boot_hung = (not state.waiting_auth) and state.boot_started_at > 0 and (now - state.boot_started_at > _BOOT_TIMEOUT_SEC + 30)
                if boot_dead or boot_hung:
                    state.booting = False
                    state.boot_thread = None
                    if boot_hung and state.client is not None:
                        stale_client = state.client
                        state.client = None
                    state.live_activity = {}
            prompt_active = state.prompt_active
            booting = state.booting
            alive = bool(state.client and state.client.alive())

        if stale_client is not None:
            try:
                stale_client.close()
            except Exception:
                pass
        if turn_to_finalize:
            try:
                self._finalize_streaming_messages(cid, turn_to_finalize, "interrupted")
            except Exception:
                pass

        if row.get("status") not in ("running", "starting"):
            return row
        if booting or prompt_active:
            return row
        if row.get("status") == "starting" and engine == "acp" and alive:
            target_status = "ready"
        elif row.get("status") == "running" and engine == "acp" and alive:
            # 关键修复：ACP 常驻进程仍活着但当前并无活跃回合，DB 却卡在 running（假执行）→ 立刻自愈为 ready
            target_status = "ready"
        else:
            target_status = "interrupted"
        try:
            self._finalize_streaming_messages(cid, "", "interrupted")
            updated = self.storage.update_chat_session(
                cid,
                status=target_status,
                process_pid=(state.client.pid() if (target_status == "ready" and state.client) else None),
            )
            if updated:
                row = updated
            if target_status == "interrupted":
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
        project_key: str = "",
    ) -> dict:
        lim = max(1, min(150, int(limit or 60)))
        off = max(0, int(offset or 0))
        h_filter = str(harness or "").strip()
        harnesses = family_harnesses(client) if str(client or "").strip() and not h_filter else None
        tid = int(task_id) if task_id is not None else None
        pk = str(project_key or "").strip()
        rows = self.storage.list_chat_sessions(
            task_id=tid, harness=h_filter, include_closed=include_closed,
            limit=lim, offset=off, q=q, harnesses=harnesses, project_key=pk,
        )
        total = self.storage.count_chat_sessions(
            task_id=tid, harness=h_filter, include_closed=include_closed,
            q=q, harnesses=harnesses, project_key=pk,
        )
        summaries = self.storage.chat_message_summaries([int(row.get("id") or 0) for row in rows])
        items = [self._enrich_chat_row(row, summaries.get(int(row.get("id") or 0), {})) for row in rows]
        return {"items": items, "total": total, "limit": lim, "offset": off, "hasMore": (off + len(items)) < total}

    def list_task_chats(self, task_id: int, limit: int = 30) -> list[dict]:
        return self.list_chats(task_id=int(task_id), include_closed=True, limit=limit)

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
        project_key: str | None = None,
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
        iso = str(isolation or "shared").strip().lower()
        if iso == "auto":
            iso = "worktree" if os.environ.get("FLOWOPS_AUTO_WORKTREE", "1").lower() not in ("0", "false", "off") else "shared"
        if iso not in ("shared", "worktree"):
            raise ValueError("isolation 必须为 shared / worktree / auto")
        if iso == "worktree":
            from . import worktree_mgr
            if tid <= 0 or cwd or chat:
                raise ValueError("Worktree 隔离需有效任务且不能覆盖 cwd 或复用已有会话")
            existing = str(task.get("worktree") or "")
            registered = worktree_mgr.list_worktrees(self.runner.repo_root, include_stats=False)
            match = next((w for w in registered if not w.get("isMain") and existing and Path(w["path"]).resolve() == Path(existing).resolve()), None)
            if match:
                task = {**task, "worktree": match["path"]}
            else:
                wt_res = worktree_mgr.ensure_worktree(self.runner.repo_root, tid, run_setup=False)
                if not wt_res.get("ok") or not wt_res.get("path"):
                    raise ValueError(wt_res.get("error") or "创建 Worktree 失败，拒绝在共享目录执行")
                task = {**task, "worktree": wt_res["path"]}
                if hasattr(self.board, "set_task_worktree"):
                    self.board.set_task_worktree(tid, wt_res["path"], actor=actor or "operator")
        selected_key = str(((chat or {}).get("meta") or {}).get("projectKey") or "") if project_key is None else str(project_key or "").strip()
        if selected_key:
            selected_key, resolved_cwd = self._registered_project(selected_key)
            task_project = str(task.get("project") or "")
            if task_project and task_project != selected_key:
                raise ValueError(f"任务 #{tid} 属于 {task_project}，不能绑定 {selected_key}")
        else:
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
                meta={"projectKey": selected_key} if selected_key else None,
            )
        elif model or permission_mode or effort or title:
            chat = self.storage.update_chat_session(
                chat["id"],
                model=str(model or chat.get("model") or ""),
                permission_mode=str(permission_mode or chat.get("permission_mode") or "default"),
                effort=str(effort or chat.get("effort") or ""),
                title=str(title or chat.get("title") or "")[:160],
            ) or chat
        if chat and (project_key is not None or (chat.get("meta") or {}).get("projectKey")):
            chat = self._bind_project(chat, project_key)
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
            reused = self._reuse_live_client_if_healthy(int(chat["id"]), chat, state)
            if reused is not None:
                chat = reused
            else:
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
        if tid > 0:
            self._notify(chat, event_type="task_handoff_exec", force=True)
        return self.detail(int(chat["id"]))

    def _boot_async(self, chat: dict) -> None:
        state = self._state(int(chat["id"]))
        with state.lock:
            if state.client and state.client.alive() and chat.get("status") in ("ready", "running"):
                return
            if state.booting and state.boot_thread is not None and state.boot_thread.is_alive():
                return
            state.booting = True
            state.boot_started_at = time.time()
            t = threading.Thread(target=self._boot_worker, args=(int(chat["id"]),), name=f"acp-chat-boot-{chat['id']}", daemon=True)
            state.boot_thread = t
        t.start()

    def _boot_worker(self, chat_id: int) -> None:
        state = self._state(chat_id)
        with state.lock:
            if state.boot_started_at <= 0:
                state.boot_started_at = time.time()
            if state.boot_thread is None:
                state.boot_thread = threading.current_thread()
        chat = self.storage.get_chat_session(chat_id)
        if not chat:
            with state.lock:
                state.booting = False
                state.boot_thread = None
                state.boot_started_at = 0.0
            return
        client: AcpClient | None = None
        client_holder: list[AcpClient | None] = [None]
        try:
            # 先彻底关闭旧 ACP 子进程再拉起新进程，避免自锁 ("already open in another process")。
            with state.lock:
                prev_client = state.client
                state.client = None
            prev_pid = prev_client.pid() if (prev_client and callable(getattr(prev_client, "pid", None))) else None
            if prev_client is not None:
                try:
                    prev_client.close()
                except Exception:
                    pass
            orphan_pid = chat.get("process_pid")
            if orphan_pid and orphan_pid != prev_pid:
                acp_engine.terminate_owned_acp_pid(orphan_pid, str(chat.get("harness") or ""))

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
                env_overlay={str(k): str(v) for k, v in (spec.get("acpEnv") or {}).items()},
            )
            client_holder[0] = client
            with state.lock:
                state.client = client
            init = client.initialize()
            caps = init.get("agentCapabilities") if isinstance(init.get("agentCapabilities"), dict) else {}
            sess_caps = caps.get("sessionCapabilities") if isinstance(caps.get("sessionCapabilities"), dict) else {}
            can_load = bool(caps.get("loadSession"))
            can_resume = isinstance(sess_caps.get("resume"), dict) or bool(sess_caps.get("resume"))
            existing_count = self.storage.count_chat_messages(chat_id)
            acp_sid = str(chat.get("acp_session_id") or "")
            if acp_sid:
                context_enricher.sync_native_session_tail(self.storage, chat)
                existing_count = self.storage.count_chat_messages(chat_id)

            def _is_auth_error(exc: Exception) -> bool:
                return acp_engine.classify_runtime_error(exc)["kind"] == "auth"

            def _is_unimplemented_error(exc: Exception) -> bool:
                return isinstance(exc, RpcError) and exc.code == -32601

            def _open_existing_session(sid: str) -> dict[str, Any]:
                if can_load or not can_resume:
                    try:
                        return client.load_session(sid, timeout=150)
                    except Exception as load_exc:
                        if _is_unimplemented_error(load_exc) and can_resume:
                            return client.resume_session(sid, timeout=150)
                        raise
                return client.resume_session(sid, timeout=150)

            def _recover_new_session(old_sid: str, reason: str) -> dict[str, Any]:
                nonlocal acp_sid
                acp_sid = ""
                self._record_runtime_error(
                    chat_id, "acp-session-recover", reason, recovered=True, detail=f"old_sid={old_sid}",
                    harness=str(chat.get("harness") or ""), engine="acp",
                )
                carryover = context_enricher.build_continuity_carryover(
                    self.storage.list_chat_messages(chat_id, limit=200),
                    reason=reason,
                )
                self.storage.update_chat_session(
                    chat_id,
                    acp_session_id="",
                    meta_patch={
                        "recoveredFromMissingSession": old_sid,
                        "projectPromptedKey": "",
                        **({"pendingCarryover": carryover} if carryover else {}),
                    },
                )
                if existing_count > 0:
                    self.storage.add_chat_message(
                        chat_id,
                        role="system",
                        kind="notice",
                        message_key=f"recovered:{old_sid}",
                        content=f"{reason}，已自动新建底层会话并携带上下文继续。",
                        status="complete",
                        meta={"recoveredFrom": old_sid},
                    )
                return client.new_session(timeout=90)

            def _setup_session() -> dict[str, Any]:
                nonlocal acp_sid
                if acp_sid:
                    with state.lock:
                        state.skip_replay = existing_count > 0
                    try:
                        try:
                            return _open_existing_session(acp_sid)
                        except Exception as load_exc:
                            err_info = acp_engine.classify_runtime_error(load_exc)
                            kind = err_info["kind"]
                            if kind in ("auth", "rate_limit"):
                                raise
                            if kind == "session_locked":
                                # Tier 1: polite jittered backoff retries for transient lock release
                                for attempt in range(len(acp_engine.SESSION_LOCK_RETRY_DELAYS)):
                                    self._set_activity(chat_id, "booting", "检测到原会话锁正在释放，自动等待重连…")
                                    time.sleep(acp_engine.backoff_delay(attempt))
                                    try:
                                        return _open_existing_session(acp_sid)
                                    except Exception as retry_exc:
                                        if acp_engine.classify_runtime_error(retry_exc)["kind"] != "session_locked":
                                            load_exc = retry_exc
                                            break
                                        load_exc = retry_exc
                                # Tier 2: official force-close capability if advertised by agent
                                close_cap = (sess_caps.get("close") or {}) if isinstance(sess_caps.get("close"), dict) else {}
                                close_meta = close_cap.get("_meta") if isinstance(close_cap.get("_meta"), dict) else {}
                                if close_meta.get("cognition.ai/force") and acp_engine.classify_runtime_error(load_exc)["kind"] == "session_locked":
                                    self._set_activity(chat_id, "booting", "正在按官方协议接管已锁定会话…")
                                    client.close_session(acp_sid, timeout=6.0, force=True)
                                    time.sleep(0.4)
                                    try:
                                        return _open_existing_session(acp_sid)
                                    except Exception as force_exc:
                                        load_exc = force_exc
                                # Tier 3: external instance owns lock; seamless new session with carryover
                                if acp_engine.classify_runtime_error(load_exc)["kind"] == "session_locked":
                                    return _recover_new_session(acp_sid, f"原原生会话 {acp_sid} 正被另一进程占用")
                                kind = acp_engine.classify_runtime_error(load_exc)["kind"]
                            if kind == "session_missing" or _is_unimplemented_error(load_exc):
                                return _recover_new_session(acp_sid, f"原原生会话 {acp_sid} 已过期或未落盘")
                            raise load_exc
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
                    content="Devin ACP 需要浏览器授权。若浏览器未自动打开，请关闭本对话后重试；授权完成后网关会自动继续连接（5 分钟内有效）。",
                    status="complete",
                    meta={"authMethod": methods[0]},
                )
                self.storage.update_chat_session(chat_id, meta_patch={"authRequired": True, "authMethod": methods[0]})
                self._notify(self.storage.get_chat_session(chat_id) or chat, event_type="chat_permission", force=True)
                with state.lock:
                    state.waiting_auth = True
                try:
                    client.authenticate(method_id, timeout=300)
                finally:
                    with state.lock:
                        state.waiting_auth = False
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
                "agentCapabilities": caps,
                "configOptions": setup.get("configOptions") or [],
                "modes": setup.get("modes") or {},
                "argvPreview": " ".join(argv[:3]),
            }
            chat = self.storage.update_chat_session(chat_id, meta_patch=meta_patch) or chat
            self._apply_acp_config(chat_id, chat=chat, spec=spec)
            chat = self.storage.update_chat_session(
                chat_id,
                status="ready",
                process_pid=client.pid(),
                last_error="",
            ) or chat
            self._clear_activity(chat_id)
            self._notify(chat, force=True)
        except Exception as exc:
            err = self._record_runtime_error(
                chat_id, "acp-boot", exc, harness=str(chat.get("harness") or ""), engine="acp",
            )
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
                state.waiting_auth = False
                state.boot_started_at = 0.0
                if state.boot_thread is threading.current_thread():
                    state.boot_thread = None

    def _apply_acp_config(self, chat_id: int, chat: dict | None = None, spec: dict[str, Any] | None = None) -> None:
        """把面板选定的模式、强模型与高推理档位统一同步到活跃 ACP 会话。"""
        state = self._state(chat_id)
        chat = chat or self.storage.get_chat_session(chat_id) or {}
        client = state.client
        sid = str(chat.get("acp_session_id") or "")
        if not client or not client.alive() or not sid:
            return
        meta = chat.get("meta") or {}
        default_effort = str((spec or {}).get("configuredEffort") or "").strip()
        applied = acp_config.apply_session_config(
            client,
            sid,
            meta.get("configOptions") or [],
            meta.get("modes") or {},
            model=str(chat.get("model") or ""),
            effort=str(chat.get("effort") or ""),
            permission_mode=str(chat.get("permission_mode") or "default"),
            default_effort=default_effort,
        )
        patch = {k: v for k, v in applied.items() if k != "configOptions" or v}
        if patch:
            self.storage.update_chat_session(chat_id, meta_patch=patch)

    def _apply_permission_mode(self, chat_id: int, permission_mode: str) -> None:
        chat = self.storage.get_chat_session(chat_id) or {}
        if permission_mode:
            chat = {**chat, "permission_mode": permission_mode}
        self._apply_acp_config(chat_id, chat=chat)

    # --------------------------------------------------------------- detail
    def detail(self, chat_id: int) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        state = self._state(int(chat_id))
        meta = chat.get("meta") or {}
        engine = str(meta.get("chatEngine") or ("acp" if chat.get("harness") == "devin" else "cli-turn"))
        chat = self._heal_stale_status(chat, state, engine)
        self._flush_stream_chunks(int(chat_id))
        meta = chat.get("meta") or {}
        messages = [_message_public(x) for x in self.storage.list_chat_messages(int(chat_id), limit=300)]
        permissions = [_permission_public(x) for x in self.storage.list_chat_permissions(int(chat_id), status="pending", limit=20)]
        with state.lock:
            process_alive = bool(state.client and state.client.alive())
            booting = state.booting
            prompt_active = state.prompt_active
            act = dict(state.live_activity or {}) if (booting or prompt_active or state.seed_sending or (chat.get("status") == "starting" and booting)) else None
        if act is not None:
            now = time.time()
            act["elapsedSec"] = max(0, int(now - float(act.get("startedAt") or now)))
            # 距上一次真实协议事件的间隔（仅 stderr 心跳不刷新 lastProgressAt，确保卡死可被识别）。
            progress_at = float(act.get("lastProgressAt") or act.get("startedAt") or now)
            act["idleSec"] = max(0, int(now - progress_at))
            act["stalled"] = act["idleSec"] >= _STALL_HINT_SEC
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
        file_attachments: list[dict] | None = None,
        prompt_prefix: str = "",
        harness: str = "",
        task_id: int = 0,
        cwd: str = "",
        project_key: str | None = None,
    ) -> dict:
        text = str(text or "").strip()
        sources_list = [s for s in (handoff_sources or []) if isinstance(s, dict)]
        file_atts = [a for a in (file_attachments or []) if isinstance(a, dict) and a.get("id")]
        resolved_atts = [self.get_attachment(str(a["id"])) for a in file_atts]
        resolved_atts = [a for a in resolved_atts if a]
        if not text and not sources_list and not resolved_atts:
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
                project_key=project_key,
            )
            cid = int(opened.get("id") or 0)
            chat = self.storage.get_chat_session(cid) if cid > 0 else None
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        chat = self._bind_project(chat, project_key)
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
        att_blocks: list[dict[str, Any]] = []
        att_manifest = ""
        if resolved_atts:
            att_blocks, att_manifest = self._attachment_prompt_blocks(resolved_atts)
            if not text:
                text = "请查看随消息附带的文件/图片并按意图处理。"
        if prompt_prefix:
            actual_prompt = f"{prompt_prefix.strip()}\n\n{actual_prompt}".strip()
        project_prompt, prompted_key = self._project_prompt(chat, text)
        if project_prompt:
            actual_prompt = f"{project_prompt}\n\n{actual_prompt}"
        try:
            from . import notices_store
            active_notices = notices_store.list_active_notices(
                self.storage,
                project=prompted_key or str(chat.get("project_key") or ""),
            )
            notice_block = notices_store.format_notices_prompt(active_notices)
            if notice_block:
                actual_prompt = f"{notice_block}\n\n{actual_prompt}"
        except Exception:
            pass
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
            if engine == "acp" and (model or permission_mode or effort):
                self._apply_acp_config(int(chat_id), chat=chat, spec=spec)

        state = self._state(int(chat_id))
        with state.lock:
            if state.prompt_active:
                if state.worker_thread is not None and not state.worker_thread.is_alive():
                    state.prompt_active = False
                    state.worker_thread = None
                else:
                    raise ValueError("上一轮仍在执行；可等待完成或先取消")
            client_alive = bool(state.client and state.client.alive())

        if engine == "cli-turn":
            with state.lock:
                turn_id = uuid.uuid4().hex[:12]
                state.prompt_active = True
                state.prompt_turn_id = turn_id
                state.prompt_had_output = False
                state.prompt_started_at = time.time()
                state.active_text_key = ""
                state.active_thought_key = ""
                state.stream_segment = 0
                state.cancel_event = threading.Event()
                state.turn_runner = CliTurnRunner()
            self._set_activity(int(chat_id), "waiting", f"正在调用 {spec.get('label') or chat.get('harness')} 处理请求…")
            carryover = str(((chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
            user_meta = {"actor": actor, "turnId": turn_id, "source": "cockpit"}
            if handoff_attachments:
                user_meta["handoffAttachments"] = handoff_attachments
                user_meta["handoffPayload"] = actual_prompt
            if carryover:
                user_meta["carryoverContext"] = self._build_carryover_meta(carryover, reason="会话过期或中断自动补全")
            if resolved_atts:
                user_meta["fileAttachments"] = [{k: a[k] for k in ("id", "name", "mime", "kind", "size", "sha256")} for a in resolved_atts]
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
            meta_patch: dict[str, Any] = {}
            if carryover:
                actual_prompt = f"{carryover}\n\n{actual_prompt}".strip()
                meta_patch["pendingCarryover"] = ""
            if prompted_key:
                meta_patch["projectPromptedKey"] = prompted_key
            self.storage.update_chat_session(int(chat_id), status="running", last_error="", meta_patch=meta_patch or None)
            self._notify(chat, force=True)
            cli_prompt = actual_prompt + (f"\n\n用户附带文件：\n{att_manifest}" if att_manifest else "")
            t = threading.Thread(
                target=self._cli_turn_worker,
                args=(int(chat_id), cli_prompt, turn_id),
                name=f"cli-turn-{chat_id}",
                daemon=True,
            )
            with state.lock:
                state.worker_thread = t
            t.start()
            return self.detail(int(chat_id))

        chat = self.storage.get_chat_session(int(chat_id)) or chat
        chat = self._heal_stale_status(chat, state, engine)
        healed_live = self._reuse_live_client_if_healthy(int(chat_id), chat, state)
        if healed_live is not None:
            chat = healed_live
        with state.lock:
            client = state.client
            client_alive = bool(client and client.alive())
            already_ready = client_alive and (not state.booting) and (chat.get("status") == "ready")
            turn_id = uuid.uuid4().hex[:12]
            cancel_evt = threading.Event()
            state.prompt_active = True
            state.prompt_turn_id = turn_id
            state.prompt_had_output = False
            state.prompt_started_at = time.time()
            state.active_text_key = ""
            state.active_thought_key = ""
            state.stream_segment = 0
            state.cancel_event = cancel_evt

        carryover = str(((chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
        user_meta = {"actor": actor, "turnId": turn_id, "source": "cockpit"}
        if handoff_attachments:
            user_meta["handoffAttachments"] = handoff_attachments
            user_meta["handoffPayload"] = actual_prompt
        if already_ready and carryover:
            user_meta["carryoverContext"] = self._build_carryover_meta(carryover, reason="会话过期或中断自动补全")
        if resolved_atts:
            user_meta["fileAttachments"] = [{k: a[k] for k in ("id", "name", "mime", "kind", "size", "sha256")} for a in resolved_atts]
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
        label = spec.get("label") or chat.get("harness") or "ACP"
        if already_ready:
            carryover = str(((chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
            acp_meta_patch: dict[str, Any] = {}
            if carryover:
                actual_prompt = f"{carryover}\n\n{actual_prompt}".strip()
                acp_meta_patch["pendingCarryover"] = ""
            if prompted_key:
                acp_meta_patch["projectPromptedKey"] = prompted_key
            if att_manifest:
                actual_prompt = f"{actual_prompt}\n\n用户附带文件：\n{att_manifest}"
            self._set_activity(int(chat_id), "waiting", f"已发送给 {label}，等待客户端响应…")
            self.storage.update_chat_session(int(chat_id), status="running", last_error="", meta_patch=acp_meta_patch or None)
            self._notify(chat, force=True)
            t = threading.Thread(
                target=self._prompt_worker,
                args=(int(chat_id), actual_prompt, turn_id, att_blocks),
                name=f"acp-prompt-{chat_id}",
                daemon=True,
            )
            with state.lock:
                state.worker_thread = t
            t.start()
        else:
            if prompted_key:
                self.storage.update_chat_session(int(chat_id), meta_patch={"projectPromptedKey": prompted_key})
            self._set_activity(int(chat_id), "booting", f"正在启动 {label} 会话并准备发送…")
            self.storage.update_chat_session(int(chat_id), status="running", last_error="")
            self._notify(chat, force=True)
            t = threading.Thread(
                target=self._boot_and_prompt_worker,
                args=(int(chat_id), actual_prompt, turn_id, att_blocks, att_manifest, label, cancel_evt),
                name=f"acp-boot-prompt-{chat_id}",
                daemon=True,
            )
            with state.lock:
                state.worker_thread = t
            t.start()
        return self.detail(int(chat_id))

    def _boot_and_prompt_worker(
        self,
        chat_id: int,
        actual_prompt: str,
        turn_id: str,
        att_blocks: list[dict[str, Any]] | None,
        att_manifest: str,
        label: str,
        cancel_evt: threading.Event,
    ) -> None:
        """异步拉起或等待 ACP 会话就绪后再发送，避免 HTTP 发送/重发请求阻塞超时。"""
        state = self._state(chat_id)
        try:
            wait_deadline = time.time() + 120.0
            while time.time() < wait_deadline and not cancel_evt.is_set():
                with state.lock:
                    still_booting = state.booting
                if not still_booting:
                    break
                time.sleep(0.12)
            if cancel_evt.is_set():
                self.storage.update_chat_session(chat_id, status="ready" if (state.client and state.client.alive()) else "interrupted")
                with state.lock:
                    if state.prompt_turn_id == turn_id:
                        state.prompt_active = False
                        state.prompt_turn_id = ""
                        state.cancel_event = None
                        state.live_activity = {}
                        state.worker_thread = None
                row = self.storage.get_chat_session(chat_id)
                if row:
                    self._notify(row, force=True)
                return
            chat = self.storage.get_chat_session(chat_id) or {}
            healed_live = self._reuse_live_client_if_healthy(chat_id, chat, state)
            if healed_live is not None:
                chat = healed_live
            need_boot = False
            with state.lock:
                client_alive = bool(state.client and state.client.alive())
                if (not client_alive or chat.get("status") != "ready") and not state.booting:
                    state.booting = True
                    state.boot_started_at = time.time()
                    need_boot = True
            if need_boot:
                self._boot_worker(chat_id)
            chat = self.storage.get_chat_session(chat_id) or {}
            with state.lock:
                client = state.client
                ready = bool(client and client.alive() and not state.booting and chat.get("status") == "ready")
            if not ready or cancel_evt.is_set():
                err_hint = str(chat.get("last_error") or "").strip()
                msg = "已取消发送。" if cancel_evt.is_set() else f"ACP 会话启动失败（{chat.get('status') or 'error'}）" + (f"：{err_hint}" if err_hint else "")
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error" if not cancel_evt.is_set() else "notice",
                    content=msg[:1800],
                    status="error" if not cancel_evt.is_set() else "complete",
                    meta={"turnId": turn_id},
                )
                with state.lock:
                    if state.prompt_turn_id == turn_id:
                        state.prompt_active = False
                        state.prompt_turn_id = ""
                        state.cancel_event = None
                        state.live_activity = {}
                        state.worker_thread = None
                row = self.storage.get_chat_session(chat_id) or chat
                self._notify(row, event_type="chat_error" if not cancel_evt.is_set() else "chat_update", force=True)
                return
            carryover = str(((chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
            if carryover:
                actual_prompt = f"{carryover}\n\n{actual_prompt}".strip()
                self.storage.update_chat_session(chat_id, meta_patch={"pendingCarryover": ""})
                self._attach_carryover_to_turn_user_msg(chat_id, turn_id, carryover, reason="会话过期/重建自动续接")
            if att_manifest:
                actual_prompt = f"{actual_prompt}\n\n用户附带文件：\n{att_manifest}"
            self._set_activity(chat_id, "waiting", f"已发送给 {label}，等待客户端响应…")
            self.storage.update_chat_session(chat_id, status="running", last_error="")
            self._notify(chat, force=True)
            self._prompt_worker(chat_id, actual_prompt, turn_id, att_blocks)
        except Exception as exc:
            err = self._record_runtime_error(chat_id, "acp-boot-prompt", exc, engine="acp")
            with state.lock:
                if state.prompt_turn_id == turn_id:
                    state.prompt_active = False
                    state.prompt_turn_id = ""
                    state.cancel_event = None
                    state.live_activity = {}
                    state.worker_thread = None
            self.storage.add_chat_message(
                chat_id,
                role="system",
                kind="error",
                content="ACP 异步发送失败: " + err[:1800],
                status="error",
                meta={"turnId": turn_id},
            )
            self.storage.update_chat_session(chat_id, status="error", last_error=err[:1200])
            row = self.storage.get_chat_session(chat_id)
            if row:
                self._notify(row, event_type="chat_error", force=True)

    def _cli_turn_worker(self, chat_id: int, text: str, turn_id: str) -> None:
        state = self._state(chat_id)
        stop_reason = "error"
        error_text = ""
        watchdog_stop = threading.Event()
        try:
            chat = self.storage.get_chat_session(chat_id) or {}
            spec = self._harness_spec(str(chat.get("harness") or ""))
            binary = str(spec.get("resolvedPath") or spec.get("binary") or "")
            cwd = str(chat.get("cwd") or self.repo_root)
            sid = str(chat.get("acp_session_id") or "")
            with state.lock:
                runner = state.turn_runner or CliTurnRunner()
                cancel_event = state.cancel_event
            self._arm_idle_watchdog(chat_id, state, runner.cancel, watchdog_stop, _CLI_IDLE_CANCEL_SEC, "cli")

            def on_session_id(new_sid: str) -> None:
                if new_sid:
                    self.storage.update_chat_session(chat_id, acp_session_id=new_sid)

            def on_text_delta(msg_key: str, delta: str) -> None:
                now = time.time()
                with state.lock:
                    state.prompt_had_output = True
                    if state.live_activity:
                        state.live_activity["updatedAt"] = now
                        state.live_activity["lastProgressAt"] = now
                self._upsert_chunk(chat_id, "assistant", "text", f"{turn_id}:{msg_key}", delta, True, turn_id)
                self._notify_cached(chat_id)

            def on_thought_delta(msg_key: str, delta: str) -> None:
                now = time.time()
                with state.lock:
                    state.prompt_had_output = True
                    if state.live_activity:
                        state.live_activity["updatedAt"] = now
                        state.live_activity["lastProgressAt"] = now
                self._upsert_chunk(chat_id, "assistant", "thought", f"{turn_id}:{msg_key}", delta, True, turn_id)
                self._notify_cached(chat_id)

            def on_tool_update(tool_key: str, title: str, kind: str, status: str, detail: str) -> None:
                now = time.time()
                with state.lock:
                    if state.live_activity:
                        state.live_activity["updatedAt"] = now
                        state.live_activity["lastProgressAt"] = now
                self._flush_stream_chunks(chat_id)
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
                self._notify_cached(chat_id)

            def on_usage(usage: dict[str, Any]) -> None:
                self.storage.update_chat_session(chat_id, meta_patch={"usage": usage})

            def on_init(init_meta: dict[str, Any]) -> None:
                patch = {k: v for k, v in init_meta.items() if v not in (None, "")}
                if patch:
                    self.storage.update_chat_session(chat_id, meta_patch=patch)
                    self._notify_cached(chat_id)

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
                on_init=on_init,
                on_stderr=lambda line, cid=chat_id: self._on_process_log(cid, line),
                cancel_event=cancel_event,
            )
            if res.get("sessionId"):
                self.storage.update_chat_session(chat_id, acp_session_id=str(res["sessionId"]))
            stop_reason = str(res.get("stopReason") or "end_turn")
            error_text = str(res.get("error") or "")
            with state.lock:
                had_output_first = state.prompt_had_output
            # 原生 CLI 会话过期/损坏且尚未产出输出时自动清理 session_id 并带上下文摘要重试一次。
            if (
                error_text
                and sid
                and stop_reason != "cancelled"
                and not (cancel_event and cancel_event.is_set())
                and not had_output_first
                and _is_recoverable_session_error(error_text)
            ):
                self._record_runtime_error(
                    chat_id, "cli-session-recover", error_text, recovered=True, detail=f"old_sid={sid}",
                    harness=str(chat.get("harness") or ""), engine="cli-turn",
                )
                history = self.storage.list_chat_messages(chat_id, limit=80)
                carry = context_enricher.build_continuity_carryover(history[:-1], max_chars=2400, reason=f"原 CLI 会话 {sid} 失效") if len(history) > 1 else ""
                if carry:
                    self._attach_carryover_to_turn_user_msg(chat_id, turn_id, carry, reason=f"原 CLI 会话 {sid} 失效自动续接")
                self.storage.update_chat_session(chat_id, acp_session_id="", meta_patch={"recoveredFromMissingSession": sid, "projectPromptedKey": ""})
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="notice",
                    message_key=f"cli-recovered:{turn_id}",
                    content=f"原原生会话（{sid}）已失效，已自动重建底层会话并重试。",
                    status="complete",
                    meta={"turnId": turn_id, "recoveredFrom": sid},
                )
                retry_prompt = f"{carry}\n\n{text}".strip() if carry else text
                self._set_activity(chat_id, "waiting", f"原会话失效，正在为 {spec.get('label') or chat.get('harness')} 重建会话重试…")
                res = runner.run_turn(
                    str(chat.get("harness") or ""),
                    binary,
                    cwd,
                    retry_prompt,
                    session_id="",
                    model=str(chat.get("model") or ""),
                    permission_mode=str(chat.get("permission_mode") or "default"),
                    effort=str(chat.get("effort") or ""),
                    on_session_id=on_session_id,
                    on_text_delta=on_text_delta,
                    on_thought_delta=on_thought_delta,
                    on_tool_update=on_tool_update,
                    on_usage=on_usage,
                    on_init=on_init,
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
                summary = self._record_runtime_error(chat_id, "cli-turn", error_text, engine="cli-turn")
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="CLI 执行失败: " + summary[:1800],
                    status="error",
                    meta={"turnId": turn_id},
                )
                self.storage.update_chat_session(chat_id, status="error", last_error=summary[:1200])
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
                if state.prompt_turn_id == turn_id:
                    state.prompt_active = False
                    state.prompt_turn_id = ""
                    state.prompt_had_output = False
                    state.active_text_key = ""
                    state.active_thought_key = ""
                    state.live_activity = {}
                    state.turn_runner = None
                    state.cancel_event = None
                    state.worker_thread = None
            watchdog_stop.set()
            self._flush_stderr_tail(chat_id)
            row = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat", "status": final_status}
            self._notify(row, force=True)

    def _arm_idle_watchdog(
        self,
        chat_id: int,
        state: _ChatState,
        cancel_fn: Callable[[], None] | None,
        stop_evt: threading.Event,
        idle_sec: float,
        tag: str,
        *,
        force_kill_fn: Callable[[], None] | None = None,
        first_event_sec: float = _FIRST_EVENT_TIMEOUT_SEC,
        grace_sec: float = 15.0,
    ) -> None:
        """分级空闲看门狗：先发 cancel，若假死不退再升级强杀进程树，杜绝永久死线程。"""
        if idle_sec <= 0 or cancel_fn is None:
            return
        poll_sec = min(15.0, max(0.2, min(idle_sec, first_event_sec if first_event_sec > 0 else idle_sec) / 3.0))

        def _watch() -> None:
            while not stop_evt.wait(poll_sec):
                now = time.time()
                with state.lock:
                    act = state.live_activity or {}
                    last = float(act.get("lastProgressAt") or act.get("startedAt") or 0)
                    had_progress = bool(state.prompt_had_output or act.get("phase") in ("tool", "streaming", "thinking", "permission"))
                limit = idle_sec if had_progress or first_event_sec <= 0 else min(idle_sec, first_event_sec)
                if last and (now - last) > limit:
                    try:
                        cancel_fn()
                    except Exception:
                        pass
                    if force_kill_fn is not None and not stop_evt.wait(grace_sec):
                        try:
                            force_kill_fn()
                        except Exception:
                            pass
                    return

        threading.Thread(target=_watch, name=f"{tag}-idle-watch-{chat_id}", daemon=True).start()

    def _prompt_worker(self, chat_id: int, text: str, turn_id: str, prompt_blocks: list[dict[str, Any]] | None = None) -> None:
        state = self._state(chat_id)
        stop_reason = "error"
        error_text = ""
        watchdog_stop = threading.Event()
        client: AcpClient | None = None
        try:
            chat = self.storage.get_chat_session(chat_id) or {}
            sid = str(chat.get("acp_session_id") or "")
            client = state.client
            if not client or not sid:
                raise AcpProcessError("ACP session is not available")
            caps = ((chat.get("meta") or {}).get("agentCapabilities") or {})
            prompt_caps = caps.get("promptCapabilities") if isinstance(caps.get("promptCapabilities"), dict) else {}
            filtered_blocks = list(prompt_blocks or [])
            if filtered_blocks and prompt_caps.get("image") is False:
                filtered_blocks = [b for b in filtered_blocks if b.get("type") != "image"]

            def _force_kill_acp() -> None:
                if client is not None:
                    client.force_abort_pending("ACP 回合空闲超时无响应，已强制终止")
                    client.close()

            self._arm_idle_watchdog(
                chat_id,
                state,
                lambda: client.cancel(sid),
                watchdog_stop,
                _ACP_IDLE_CANCEL_SEC,
                "acp",
                force_kill_fn=_force_kill_acp,
            )
            result = client.prompt(sid, text, filtered_blocks or None)
            stop_reason = str(result.get("stopReason") or "end_turn")
        except Exception as exc:
            error_text = str(exc)
            with state.lock:
                had_output_so_far = state.prompt_had_output
                cancelled_now = bool(state.cancel_event and state.cancel_event.is_set())
            # 首包前 ACP 管道断开/会话丢失时自动原地重启自愈并重发一次，避免用户手动重连再重发。
            if not had_output_so_far and not cancelled_now and _is_recoverable_acp_error(error_text):
                self._record_runtime_error(chat_id, "acp-prompt-recover", error_text, recovered=True, engine="acp")
                with state.lock:
                    old_client = state.client
                    state.client = None
                    state.booting = True
                    state.boot_started_at = time.time()
                if old_client is not None:
                    try:
                        old_client.close()
                    except Exception:
                        pass
                self._set_activity(chat_id, "booting", "检测到 ACP 连接断开，正在自动自愈重连并重试…")
                self._boot_worker(chat_id)
                re_chat = self.storage.get_chat_session(chat_id) or {}
                with state.lock:
                    client = state.client
                    re_ready = bool(client and client.alive() and re_chat.get("status") == "ready")
                re_sid = str(re_chat.get("acp_session_id") or "")
                if re_ready and re_sid:
                    try:
                        retry_text = text
                        carry = str(((re_chat.get("meta") or {}).get("pendingCarryover")) or "").strip()
                        if carry:
                            retry_text = f"{carry}\n\n{retry_text}".strip()
                            self.storage.update_chat_session(chat_id, meta_patch={"pendingCarryover": ""})
                            self._attach_carryover_to_turn_user_msg(chat_id, turn_id, carry, reason="连接断开重连自动续接")
                        self._set_activity(chat_id, "waiting", "已自动恢复连接，正在重试本轮请求…")
                        self.storage.update_chat_session(chat_id, status="running", last_error="")
                        result = client.prompt(re_sid, retry_text, filtered_blocks or None)
                        stop_reason = str(result.get("stopReason") or "end_turn")
                        error_text = ""
                    except Exception as retry_exc:
                        error_text = str(retry_exc)
        finally:
            with state.lock:
                had_output = state.prompt_had_output
                is_owner = (state.prompt_turn_id == turn_id)
            final_status = "cancelled" if stop_reason == "cancelled" else ("error" if error_text else "complete")
            self._finalize_streaming_messages(chat_id, turn_id, final_status)
            if error_text:
                summary = self._record_runtime_error(chat_id, "acp-prompt", error_text, engine="acp")
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="ACP 执行失败: " + summary[:1800],
                    status="error",
                    meta={"turnId": turn_id},
                )
                if is_owner:
                    self.storage.update_chat_session(chat_id, status="error", last_error=summary[:1200])
                # 进程已死：立刻自愈拉起新 ACP 进程并 resume 原会话，下一轮发送不用先手动重连。
                with state.lock:
                    dead_client = not (state.client and state.client.alive())
                if dead_client and is_owner:
                    try:
                        row2 = self.storage.get_chat_session(chat_id)
                        if row2:
                            self._boot_async(row2)
                    except Exception:
                        _LOG.exception("chat #%s background acp self-heal boot failed", chat_id)
            elif stop_reason != "cancelled" and not had_output:
                self.storage.add_chat_message(
                    chat_id,
                    role="system",
                    kind="error",
                    content="目标客户端未返回任何有效内容（可能连接中断或提前结束），请点击重试或重连。",
                    status="error",
                    meta={"turnId": turn_id},
                )
                if is_owner:
                    self.storage.update_chat_session(chat_id, status="ready", last_error="")
            elif is_owner:
                self.storage.update_chat_session(chat_id, status="ready", last_error="")
            self._cancel_pending_permissions(chat_id, "turn-ended")
            with state.lock:
                if state.prompt_turn_id == turn_id:
                    state.prompt_active = False
                    state.prompt_turn_id = ""
                    state.prompt_had_output = False
                    state.active_text_key = ""
                    state.active_thought_key = ""
                    state.live_activity = {}
                    state.worker_thread = None
                    state.cancel_event = None
            row = self.storage.get_chat_session(chat_id) or {"id": chat_id, "task_id": 0, "harness": "chat", "status": final_status}
            self._notify(row, force=True)
            watchdog_stop.set()
            self._flush_stderr_tail(chat_id)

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
            turn_id = state.prompt_turn_id
            was_booting = state.booting
            if was_booting and client is not None:
                state.client = None
        if runner is not None:
            runner.cancel()
        sid = str(chat.get("acp_session_id") or "")
        if was_booting and client is not None:
            try:
                client.force_abort_pending("用户已取消连接")
                client.close()
            except Exception:
                _LOG.debug("chat #%s cancel-during-boot close ignored", chat_id)
            self.storage.update_chat_session(int(chat_id), status="interrupted", process_pid=None, last_error="")
            self._clear_activity(int(chat_id))
            row = self.storage.get_chat_session(int(chat_id))
            if row:
                self._notify(row, force=True)
            return self.detail(int(chat_id))
        if client and sid:
            try:
                client.cancel(sid)
            except Exception:
                _LOG.debug("chat #%s client.cancel failed", chat_id)
            if turn_id:
                def _escalate_cancel() -> None:
                    with state.lock:
                        still_stuck = state.prompt_active and state.prompt_turn_id == turn_id and state.client is client
                    if still_stuck:
                        try:
                            client.force_abort_pending("用户取消后客户端未响应，已强制断开")
                            client.close()
                        except Exception:
                            pass
                t = threading.Timer(12.0, _escalate_cancel)
                t.daemon = True
                t.start()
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
        orig_file_atts = [
            {"id": a.get("id")}
            for a in (msg_meta.get("fileAttachments") or [])
            if isinstance(a, dict) and a.get("id")
        ]
        new_text = str(text if text is not None else (msg.get("content") or "")).strip()
        if not new_text and not orig_sources and not orig_file_atts:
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
            file_attachments=orig_file_atts or None,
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
        project_key: str | None = None,
    ) -> dict:
        chat = self.storage.get_chat_session(int(chat_id))
        if not chat:
            raise ValueError(f"聊天会话 #{chat_id} 不存在")
        chat = self._bind_project(chat, project_key)
        fields: dict[str, Any] = {}
        if model is not None:
            fields["model"] = str(model).strip()[:160]
        if permission_mode is not None:
            next_pm = str(permission_mode or "default").strip()[:64]
            fields["permission_mode"] = next_pm
            if next_pm != str(chat.get("permission_mode") or "default") and str((chat.get("meta") or {}).get("chatEngine") or "") != "acp":
                fields["meta_patch"] = {"appliedPermissionMode": ""}
        if effort is not None:
            fields["effort"] = str(effort).strip()[:40]
        if title is not None:
            fields["title"] = str(title).strip()[:160]
        if cwd is not None and str(cwd).strip() and not (chat.get("meta") or {}).get("projectKey"):
            chat = self._retarget_chat(chat, self._resolve_cwd({}, str(cwd)), "")
        if fields:
            chat = self.storage.update_chat_session(int(chat_id), **fields) or chat
        engine = str((chat.get("meta") or {}).get("chatEngine") or ("acp" if chat.get("harness") == "devin" else "cli-turn"))
        if engine == "acp" and (model is not None or permission_mode is not None or effort is not None):
            try:
                spec = self._harness_spec(str(chat.get("harness") or ""))
            except Exception:
                spec = {}
            self._apply_acp_config(int(chat_id), chat=chat, spec=spec)
        if permission_mode is not None and _is_bypass_mode(permission_mode):
            for prow in self.storage.list_chat_permissions(int(chat_id), status="pending", limit=20):
                opt_id = _pick_auto_allow_option(prow.get("options") or [])
                if opt_id:
                    self.resolve_permission(int(prow["id"]), option_id=opt_id, actor="auto-bypass")
        return self.detail(int(chat_id))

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
        project_key: str | None = None,
    ) -> dict:
        src = self.storage.get_chat_session(int(source_chat_id))
        if not src:
            raise ValueError(f"源会话 #{source_chat_id} 不存在")
        harness = str(target_harness or src.get("harness") or "codex")
        tid = int(src.get("task_id") or 0)
        resolved_cwd = str(cwd or src.get("cwd") or self.repo_root)
        inherited_project = str((src.get("meta") or {}).get("projectKey") or "") if project_key is None else str(project_key or "").strip()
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
                project_key=inherited_project or None,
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
            project_key=inherited_project or None,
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

    def shutdown_all(self, timeout: float = 3.0) -> None:
        """网关退出时统一关闭所有活跃 ACP/CLI 子进程，防止孤儿进程死占会话锁。"""
        self._stop.set()
        with self._states_lock:
            items = list(self._states.items())
        threads: list[threading.Thread] = []
        for cid, st in items:
            with st.lock:
                client = st.client
                runner = st.turn_runner
                cancel_evt = st.cancel_event
                st.client = None
                st.prompt_active = False
            if cancel_evt is not None:
                cancel_evt.set()
            if runner is not None:
                try:
                    runner.cancel()
                except Exception:
                    pass
            if client is not None:
                def _close_one(cl=client, chat_id=cid) -> None:
                    try:
                        cl.close()
                    except Exception:
                        pass
                    try:
                        self.storage.update_chat_session(chat_id, status="interrupted", process_pid=None)
                    except Exception:
                        pass
                t = threading.Thread(target=_close_one, daemon=True)
                t.start()
                threads.append(t)
        deadline = time.time() + max(0.2, float(timeout))
        for t in threads:
            rem = deadline - time.time()
            if rem <= 0:
                break
            t.join(timeout=rem)

    # --------------------------------------------------------- ACP callbacks
    def _on_process_exit(self, chat_id: int, code: int | None, exited_client: AcpClient | None = None) -> None:
        state = self._state(chat_id)
        with state.lock:
            # 切换项目/关闭会话时会先清空 state.client 再 close 旧进程，此时不得把新状态误覆盖为 error。
            if exited_client is not None and state.client is not exited_client:
                return
            was_prompt = state.prompt_active
            turn_id = state.prompt_turn_id
            state.client = None
            state.prompt_active = False
            state.prompt_turn_id = ""
            state.live_activity = {}
            state.worker_thread = None
        self._cancel_pending_permissions(chat_id, "process-exited")
        if was_prompt:
            self._finalize_streaming_messages(chat_id, turn_id, "error")
        chat = self.storage.get_chat_session(chat_id)
        if chat and chat.get("status") not in ("closed",):
            existing_err = str(chat.get("last_error") or "").strip()
            msg = existing_err if (chat.get("status") == "error" and existing_err) else f"ACP process exited unexpectedly (code={code})"
            summary = self._record_runtime_error(chat_id, "acp-exit", msg, engine="acp")
            self.storage.update_chat_session(
                chat_id,
                status="error",
                process_pid=None,
                last_error=summary[:1200],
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
            chunk_text = _content_text(update.get("content"))
            msg_key = "user:" + str(update.get("messageId") or uuid.uuid4().hex)
            detected = context_enricher.detect_auto_context_payload(chunk_text)
            if detected:
                self._upsert_replace(
                    chat_id,
                    "user",
                    "text",
                    msg_key,
                    detected["userText"],
                    "complete",
                    {
                        "carryoverContext": {
                            "content": detected["context"],
                            "kind": detected["kind"],
                            "title": detected["title"],
                            "reason": detected["reason"],
                            "charCount": detected["charCount"],
                            "source": "acp-replay",
                        }
                    },
                )
            else:
                self._upsert_chunk(chat_id, "user", "text", msg_key, chunk_text, False, turn_id)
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
            tool_id = str(update.get("toolCallId") or update.get("tool_call_id") or "")
            if not tool_id:
                return
            self._flush_stream_chunks(chat_id)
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
            self._flush_stream_chunks(chat_id)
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
        elif kind == "current_mode_update":
            mode_id = str(update.get("currentModeId") or update.get("modeId") or "")
            if mode_id:
                self.storage.update_chat_session(chat_id, meta_patch={"appliedPermissionMode": mode_id})
        elif kind == "session_info_update":
            title = str(update.get("title") or "")
            if title:
                self.storage.update_chat_session(chat_id, title=title[:160])
        self._notify_cached(chat_id)

    def _write_chunk_to_db(self, chat_id: int, role: str, kind: str, key: str, chunk: str, streaming: bool, turn_id: str) -> None:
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

    def _flush_stream_chunks(self, chat_id: int) -> None:
        self._chunk_buf.flush_chat(int(chat_id), self._write_chunk_to_db)

    def _upsert_chunk(self, chat_id: int, role: str, kind: str, key: str, chunk: str, streaming: bool, turn_id: str) -> None:
        if not chunk:
            return
        if not streaming:
            self._flush_stream_chunks(chat_id)
            self._write_chunk_to_db(chat_id, role, kind, key, chunk, False, turn_id)
            return
        if self._chunk_buf.append(chat_id, role, kind, key, chunk, True, turn_id):
            self._flush_stream_chunks(chat_id)

    def _upsert_replace(self, chat_id: int, role: str, kind: str, key: str, content: str, status: str, meta: dict) -> None:
        existing = self.storage.get_chat_message_by_key(chat_id, key)
        if existing:
            merged_meta = dict(existing.get("meta") or {})
            merged_meta.update(meta or {})
            self.storage.update_chat_message(existing["id"], content=content, status=status, meta_patch=merged_meta)
        else:
            self.storage.add_chat_message(chat_id, role=role, kind=kind, message_key=key, content=content, status=status, meta=meta or {})

    def _finalize_streaming_messages(self, chat_id: int, turn_id: str, status: str) -> None:
        self._flush_stream_chunks(chat_id)
        for row in self.storage.list_chat_messages(chat_id, limit=1000):
            if row.get("status") != "streaming":
                continue
            if turn_id and str((row.get("meta") or {}).get("turnId") or "") not in ("", str(turn_id)):
                continue
            self.storage.update_chat_message(row["id"], status=status)

    @staticmethod
    def _build_carryover_meta(carryover: str, *, reason: str = "", source: str = "session-recovery") -> dict[str, Any]:
        return {
            "content": carryover,
            "kind": "recovery",
            "title": "会话续接上下文",
            "reason": reason or "会话过期或中断自动补全",
            "charCount": len(carryover),
            "source": source,
        }

    def _attach_carryover_to_turn_user_msg(self, chat_id: int, turn_id: str, carryover: str, *, reason: str = "") -> None:
        if not carryover:
            return
        rows = self.storage.list_chat_messages(chat_id, limit=80)
        target = None
        for row in reversed(rows):
            if row.get("role") != "user":
                continue
            meta = row.get("meta") or {}
            if turn_id and str(meta.get("turnId") or "") == str(turn_id):
                target = row
                break
            if target is None:
                target = row
        if target is None:
            return
        self.storage.update_chat_message(
            int(target["id"]),
            meta_patch={"carryoverContext": self._build_carryover_meta(carryover, reason=reason)},
        )
        self._notify_cached(chat_id)
