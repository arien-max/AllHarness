"""Streaming, idle-watchdog, rollback/resend, and fork mixin for AcpChatManager.

Extracted from ``chat_runtime.py`` to keep ``chat_runtime.py`` well below the
2200-line module ceiling with zero behavioral changes.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

from . import chat_mcp_support, chat_turn_queue, context_enricher, session_discovery
from .acp_client import AcpClient
from .chat_runtime_support import (
    _ChatState,
    _content_text,
    _plan_summary,
    _tool_display_title,
    _tool_input_hint,
    _tool_summary,
)


class AcpChatStreamMixin:
    """Mixin providing idle watchdog, rollback/fork, and ACP streaming callbacks."""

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
        first_event_sec: float = 300.0,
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

    def rollback_and_resend(
        self,
        chat_id: int,
        message_id: int,
        text: str | None = None,
        actor: str = "",
        model: str = "",
        permission_mode: str = "",
        effort: str | None = None,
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

    def fork_chat(
        self,
        source_chat_id: int,
        *,
        target_harness: str = "",
        cwd: str = "",
        model: str = "",
        permission_mode: str = "",
        effort: str | None = None,
        actor: str = "",
        instruction: str = "",
        project_key: str | None = None,
        mcp_config: dict[str, Any] | None = None,
    ) -> dict:
        src = self.storage.get_chat_session(int(source_chat_id))
        if not src:
            raise ValueError(f"源会话 #{source_chat_id} 不存在")
        harness = str(target_harness or src.get("harness") or "codex")
        tid = int(src.get("task_id") or 0)
        resolved_cwd = str(cwd or src.get("cwd") or self.repo_root)
        inherited_project = str((src.get("meta") or {}).get("projectKey") or "") if project_key is None else str(project_key or "").strip()
        inherited_mcp = mcp_config if mcp_config is not None else chat_mcp_support.resolve_chat_mcp_config(src)
        title = f"Fork · {src.get('title') or ('#' + str(source_chat_id))}"[:160]
        same_harness = harness == str(src.get("harness") or "")
        next_effort = effort if (effort is not None and effort != "") else (str(src.get("effort") or "") if same_harness else None)
        if tid > 0:
            return self.open_chat(
                task_id=tid,
                harness=harness,
                cwd=resolved_cwd,
                model=model,
                permission_mode=permission_mode or str(src.get("permission_mode") or "default"),
                effort=next_effort,
                actor=actor,
                context={"source": f"chat:{source_chat_id}", "sourceChatId": int(source_chat_id), "instruction": instruction},
                force_seed=True,
                new_session=True,
                title=title,
                project_key=inherited_project or None,
                mcp_config=inherited_mcp,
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
            effort=next_effort,
            actor=actor,
            seed_prompt=seed,
            force_seed=True,
            new_session=True,
            title=title,
            project_key=inherited_project or None,
            mcp_config=inherited_mcp,
        )

    def _on_process_exit(self, chat_id: int, code: int | None, exited_client: AcpClient | None = None) -> None:
        state = self._state(chat_id)
        with state.lock:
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
            display_title = _tool_display_title(update, merged)
            args_preview, _ = _tool_input_hint(
                merged.get("rawInput") or merged.get("raw_input") or merged.get("input"),
                merged.get("locations"),
            )
            merged["displayTitle"] = display_title
            if args_preview:
                merged["argsPreview"] = args_preview[:240]
            content = _tool_summary(update, merged)
            self._set_activity(chat_id, "tool", f"正在执行：{display_title[:80]}", tool_name=display_title)
            eff_tool_status = str(update.get("status") or merged.get("status") or "").strip().lower()
            msg_status = "streaming" if eff_tool_status in ("", "pending", "in_progress", "running") else "complete"
            self._upsert_replace(
                chat_id,
                "tool",
                "tool",
                key,
                content,
                msg_status,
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
        from .chat_runtime_support import write_chunk_to_db
        write_chunk_to_db(self, chat_id, role, kind, key, chunk, streaming, turn_id)

    def _flush_stream_chunks(self, chat_id: int) -> None:
        self._chunk_buf.flush_chat(int(chat_id), self._write_chunk_to_db)

    def _upsert_chunk(self, chat_id: int, role: str, kind: str, key: str, chunk: str, streaming: bool, turn_id: str) -> None:
        if not chunk:
            return
        if role == "assistant":
            chat_turn_queue.publish_chat_delta(
                self, chat_id, kind=kind, msg_key=key, delta=chunk,
                status=("streaming" if streaming else "complete"), turn_id=turn_id,
            )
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
        if kind in ("tool", "plan"):
            chat_turn_queue.publish_chat_delta(
                self, chat_id, kind=kind, msg_key=key, status=status,
                turn_id=str((meta or {}).get("turnId") or ""),
                extra={"content": content, "role": role},
            )

    def _finalize_streaming_messages(self, chat_id: int, turn_id: str, status: str) -> None:
        self._flush_stream_chunks(chat_id)
        for row in self.storage.list_chat_messages(chat_id, limit=1000):
            if row.get("status") != "streaming":
                continue
            meta = row.get("meta") or {}
            if turn_id and str(meta.get("turnId") or "") not in ("", str(turn_id)):
                continue
            if row.get("role") == "tool" or str(meta.get("toolStatus") or "") in ("pending", "in_progress", "running"):
                content = str(row.get("content") or "").replace("/ in_progress", f"/ {status}").replace("/ running", f"/ {status}")
                self.storage.update_chat_message(row["id"], content=content, status=status, meta_patch={"toolStatus": status})
            else:
                self.storage.update_chat_message(row["id"], status=status)

    @staticmethod
    def _build_carryover_meta(carryover: str, *, reason: str = "", source: str = "session-recovery") -> dict[str, Any]:
        from .chat_runtime_support import build_carryover_meta
        return build_carryover_meta(carryover, reason=reason, source=source)

    def _attach_carryover_to_turn_user_msg(self, chat_id: int, turn_id: str, carryover: str, *, reason: str = "") -> None:
        from .chat_runtime_support import attach_carryover_to_turn_user_msg
        attach_carryover_to_turn_user_msg(self, chat_id, turn_id, carryover, reason=reason)
