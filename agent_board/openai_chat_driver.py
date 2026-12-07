"""Streaming OpenAI-compatible chat driver for Agent Board AI Chat Console."""
from __future__ import annotations

import base64
import threading
import time
from pathlib import Path
from typing import Any

from . import chat_mcp_support, openai_api, session_discovery
try:
    from . import project_ai_context
except ImportError:  # pragma: no cover - worktree fallback when untracked in main
    project_ai_context = None  # type: ignore[assignment]


def resolve_openai_provider(board: Any, model_or_provider: str = "") -> dict[str, Any] | None:
    """Resolve an enabled chat-capable OpenAI-compatible provider with secret key."""
    store = getattr(getattr(board, "runner", None), "openai_store", None)
    if store is None:
        return None
    hint = str(model_or_provider or "").strip()
    if hint:
        prov = store.get_provider(hint, purpose="chat", include_secret=True)
        if prov and prov.get("useForChat", True) is not False:
            return dict(prov)
    for item in store.list_providers():
        if item.get("useForChat", True) is not False and item.get("id"):
            prov = store.get_provider(str(item["id"]), purpose="chat", include_secret=True)
            if prov:
                return dict(prov)
    return None


def _build_user_content(prompt: str, resolved_atts: list[dict[str, Any]] | None) -> tuple[Any, str]:
    """Return (multimodal_or_str_content, text_only_fallback)."""
    atts = [a for a in (resolved_atts or []) if isinstance(a, dict)]
    if not atts:
        return prompt, prompt

    text_blocks: list[str] = []
    image_parts: list[dict[str, Any]] = []
    for att in atts:
        kind = str(att.get("kind") or "")
        name = str(att.get("name") or "file")
        p = Path(str(att.get("path") or ""))
        if kind == "image" and p.is_file():
            try:
                raw = p.read_bytes()
                if len(raw) <= 6 * 1024 * 1024:
                    b64 = base64.b64encode(raw).decode("ascii")
                    mime = str(att.get("mime") or "image/png")
                    image_parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                    continue
            except OSError:
                pass
        if kind == "text" and p.is_file():
            try:
                snippet = session_discovery._redact_secrets(p.read_text(encoding="utf-8", errors="replace")[:16000])
                text_blocks.append(f"[附件 {name}]\n{snippet}")
                continue
            except OSError:
                pass
        text_blocks.append(f"[附件 {name} ({att.get('mime') or kind})]")

    merged_text = prompt
    if text_blocks:
        merged_text = (prompt + "\n\n" + "\n\n".join(text_blocks)).strip()

    if not image_parts:
        return merged_text, merged_text
    return [{"type": "text", "text": merged_text}] + image_parts, merged_text + f"\n\n[附带 {len(image_parts)} 张图片]"


def run_openai_chat_turn(
    manager: Any,
    chat_id: int,
    prompt: str,
    turn_id: str,
    *,
    resolved_atts: list[dict[str, Any]] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Execute one streaming OpenAI API turn with automatic imported-project recognition."""
    state = manager._state(chat_id)
    stop_reason = "error"
    error_text = ""
    try:
        chat = manager.storage.get_chat_session(chat_id) or {}
        meta = chat.get("meta") if isinstance(chat.get("meta"), dict) else {}
        bound_key = str(meta.get("projectKey") or "")
        model_hint = str(chat.get("model") or "")

        provider = resolve_openai_provider(manager.board, model_hint)
        if not provider:
            raise ValueError("未配置可用于对话的全局模型 API，请先在「设置 → 大模型 API 配置」添加模型")
        if model_hint and model_hint.lower() not in (
            str(provider.get("id") or "").lower(),
            str(provider.get("name") or "").lower(),
        ):
            provider["model"] = model_hint

        proj_ctx = (
            project_ai_context.build_global_api_projects_prompt(
                manager.board,
                prompt,
                bound_project_key=bound_key,
                include_snapshot=True,
                max_chars=3400,
            )
            if project_ai_context is not None
            else {}
        )
        matched_keys = proj_ctx.get("matchedKeys") or []
        sys_parts = [
            "你是 AllHarness 网关内置的全局大模型助手。你可以通过网关自动注入的导入项目目录、技术栈、运行状态与实时 URL 识别用户提到的本地项目。",
            "严禁编造未在上下文或附件中出现的文件内容、测试结果或运行状态。",
        ]
        if str(provider.get("systemPrompt") or "").strip():
            sys_parts.append(str(provider["systemPrompt"]).strip())
        if proj_ctx.get("prompt"):
            sys_parts.append(proj_ctx["prompt"])
        system_prompt = "\n\n".join(sys_parts)

        history_rows = manager.storage.list_chat_messages(chat_id, limit=60)
        if history_rows and history_rows[-1].get("role") == "user":
            history_rows = history_rows[:-1]
        user_content, fallback_text = _build_user_content(prompt, resolved_atts)
        messages = openai_api.build_openai_messages(history_rows, "", system_prompt=system_prompt)
        messages.append({"role": "user", "content": user_content})

        manager._set_activity(chat_id, "waiting", f"正在调用全局模型 {provider.get('model')}…")
        manager.storage.update_chat_session(
            chat_id,
            meta_patch={
                "chatEngine": "openai-api",
                "providerId": provider.get("id") or "",
                "recognizedProjects": matched_keys,
            },
        )

        def on_delta(delta: str) -> None:
            now = time.time()
            with state.lock:
                state.prompt_had_output = True
                if state.live_activity:
                    state.live_activity["updatedAt"] = now
                    state.live_activity["lastProgressAt"] = now
            manager._upsert_chunk(chat_id, "assistant", "text", f"{turn_id}:text", delta, True, turn_id)
            manager._notify_cached(chat_id)

        def on_thought(delta: str) -> None:
            now = time.time()
            with state.lock:
                state.prompt_had_output = True
                if state.live_activity:
                    state.live_activity["updatedAt"] = now
                    state.live_activity["lastProgressAt"] = now
            manager._upsert_chunk(chat_id, "assistant", "thought", f"{turn_id}:thought", delta, True, turn_id)
            manager._notify_cached(chat_id)

        def on_usage(usage: dict[str, Any]) -> None:
            manager.storage.update_chat_session(chat_id, meta_patch={"usage": usage})

        mcp_cfg = chat_mcp_support.resolve_chat_mcp_config(chat)
        use_mcp = bool(mcp_cfg.get("enabled", True)) and (bool(mcp_cfg.get("useGatewayMcp", True)) or bool(mcp_cfg.get("serverIds")))

        try:
            if use_mcp:
                res = chat_mcp_support.run_openai_chat_with_mcp(
                    manager,
                    chat_id,
                    chat,
                    provider,
                    messages,
                    turn_id,
                    cancel_event=cancel_event,
                    on_delta=on_delta,
                    on_thought=on_thought,
                    on_usage=on_usage,
                )
            else:
                res = openai_api.stream_chat_completion(
                    provider,
                    messages,
                    cancel_event=cancel_event,
                    on_delta=on_delta,
                    on_thought=on_thought,
                    on_usage=on_usage,
                )
        except Exception as exc:
            if isinstance(user_content, list) and any(
                tok in str(exc).lower() for tok in ("image", "vision", "multimodal", "expected a string", "unsupported")
            ):
                messages[-1] = {"role": "user", "content": fallback_text}
                if use_mcp:
                    res = chat_mcp_support.run_openai_chat_with_mcp(
                        manager,
                        chat_id,
                        chat,
                        provider,
                        messages,
                        turn_id,
                        cancel_event=cancel_event,
                        on_delta=on_delta,
                        on_thought=on_thought,
                        on_usage=on_usage,
                    )
                else:
                    res = openai_api.stream_chat_completion(
                        provider,
                        messages,
                        cancel_event=cancel_event,
                        on_delta=on_delta,
                        on_thought=on_thought,
                        on_usage=on_usage,
                    )
            else:
                raise
        stop_reason = str((res or {}).get("stopReason") or "stop")
    except Exception as exc:
        error_text = str(exc) or type(exc).__name__
    finally:
        with state.lock:
            had_output = state.prompt_had_output
        cancelled = bool(cancel_event and cancel_event.is_set()) or stop_reason == "cancelled"
        final_status = "cancelled" if cancelled else ("error" if error_text else "complete")
        manager._finalize_streaming_messages(chat_id, turn_id, final_status)
        if error_text and not cancelled:
            summary = manager._record_runtime_error(chat_id, "openai-api", error_text, engine="openai-api")
            manager.storage.add_chat_message(
                chat_id,
                role="system",
                kind="error",
                content="全局模型 API 调用失败: " + summary[:1800],
                status="error",
                meta={"turnId": turn_id},
            )
            manager.storage.update_chat_session(chat_id, status="error", last_error=summary[:1200])
        elif not cancelled and not had_output:
            manager.storage.add_chat_message(
                chat_id,
                role="system",
                kind="error",
                content="全局模型 API 未返回有效输出，请检查模型配置与连通性。",
                status="error",
                meta={"turnId": turn_id},
            )
            manager.storage.update_chat_session(chat_id, status="ready", last_error="")
        else:
            manager.storage.update_chat_session(chat_id, status="ready", last_error="")
        with state.lock:
            if state.prompt_turn_id == turn_id:
                state.prompt_active = False
                state.prompt_turn_id = ""
                state.prompt_had_output = False
                state.active_text_key = ""
                state.active_thought_key = ""
                state.live_activity = {}
                state.cancel_event = None
                state.worker_thread = None
        row = manager.storage.get_chat_session(chat_id)
        if row:
            manager._notify(row, event_type="chat_error" if (error_text and not cancelled) else "chat_update", force=True)
        from . import chat_turn_queue
        chat_turn_queue.publish_chat_delta(
            manager, chat_id, kind="state", msg_key="state", status=final_status, turn_id=turn_id,
            extra={"running": False, "chatStatus": str((row or {}).get("status") or final_status)},
        )
        chat_turn_queue.drain_next_queued_turn(manager, chat_id)
