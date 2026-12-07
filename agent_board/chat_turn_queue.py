"""Live Turn Steering queue & StreamBus delta publisher for AI Chat Console."""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any


def publish_chat_delta(
    manager: Any,
    chat_id: int,
    *,
    kind: str,
    msg_key: str,
    delta: str = "",
    status: str = "streaming",
    turn_id: str = "",
    activity: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Publish a chat_delta frame onto board.stream_bus without bumping board.revision."""
    bus = getattr(getattr(manager, "board", None), "stream_bus", None)
    if bus is None:
        return
    cid = int(chat_id)
    payload: dict[str, Any] = {
        "chatId": cid,
        "kind": str(kind or "text"),
        "messageKey": str(msg_key or ""),
        "status": str(status or "streaming"),
        "turnId": str(turn_id or ""),
    }
    if delta:
        payload["delta"] = str(delta)
    if activity is not None:
        payload["activity"] = dict(activity)
    if extra:
        payload.update(extra)
    coalesce = f"{turn_id}:{msg_key}" if (delta and kind in ("text", "thought") and msg_key) else ""
    bus.publish("chat_delta", f"chat:{cid}", payload, coalesce_key=coalesce, delta_field="delta")
    if kind == "state" and isinstance(extra, dict) and extra.get("running") is False:
        try:
            chains = getattr(getattr(manager, "board", None), "chains", None)
            if chains is not None:
                chains.on_chat_turn_finished(cid, status=str(status or "complete"), turn_id=str(turn_id or ""))
        except Exception:
            pass


def publish_chat_queue(manager: Any, chat_id: int, queued: list[dict[str, Any]]) -> None:
    publish_chat_delta(
        manager,
        chat_id,
        kind="queue",
        msg_key="queue",
        status="complete",
        extra={"queuedMessages": list(queued or [])},
    )


def get_queued_messages(storage: Any, chat_id: int) -> list[dict[str, Any]]:
    row = storage.get_chat_session(int(chat_id))
    if not row:
        return []
    meta = row.get("meta") or {}
    q = meta.get("queuedMessages")
    return list(q) if isinstance(q, list) else []


def _save_queued(storage: Any, chat_id: int, queued: list[dict[str, Any]]) -> None:
    storage.update_chat_session(int(chat_id), meta_patch={"queuedMessages": list(queued)})


def steer_chat(
    manager: Any,
    chat_id: int,
    *,
    mode: str = "queue",
    text: str = "",
    queue_id: str = "",
    actor: str = "",
    model: str = "",
    permission_mode: str = "",
    effort: str | None = None,
) -> dict[str, Any]:
    """Queue follow-ups while streaming, or interrupt mid-turn and steer immediately."""
    cid = int(chat_id)
    chat = manager.storage.get_chat_session(cid)
    if not chat:
        raise ValueError(f"聊天会话 #{cid} 不存在")
    m = str(mode or "queue").strip().lower()
    clean_text = str(text or "").strip()

    if m == "remove":
        qid = str(queue_id or "").strip()
        queued = [x for x in get_queued_messages(manager.storage, cid) if str(x.get("id") or "") != qid]
        _save_queued(manager.storage, cid, queued)
        publish_chat_queue(manager, cid, queued)
        return manager.detail(cid)

    if m == "clear":
        _save_queued(manager.storage, cid, [])
        publish_chat_queue(manager, cid, [])
        return manager.detail(cid)

    if not clean_text:
        raise ValueError("追问或纠偏内容不能为空")

    state = manager._state(cid)
    with state.lock:
        is_busy = bool(state.prompt_active or state.booting or chat.get("status") in ("running", "starting"))

    if m == "queue":
        if not is_busy:
            return manager.send_message(
                cid,
                clean_text,
                actor=actor,
                model=model,
                permission_mode=permission_mode,
                effort=effort,
            )
        item = {
            "id": uuid.uuid4().hex[:10],
            "text": clean_text,
            "actor": str(actor or "operator")[:80],
            "model": str(model or ""),
            "permissionMode": str(permission_mode or ""),
            "effort": None if effort is None else str(effort or ""),
            "createdAt": round(time.time(), 3),
        }
        with state.lock:
            queued = get_queued_messages(manager.storage, cid)
            if len(queued) >= 20:
                raise ValueError("排队追问已达上限（20 条）")
            queued.append(item)
            _save_queued(manager.storage, cid, queued)
        publish_chat_queue(manager, cid, queued)
        return manager.detail(cid)

    if m == "interrupt":
        if not is_busy:
            return manager.send_message(
                cid,
                clean_text,
                actor=actor,
                model=model,
                permission_mode=permission_mode,
                effort=effort,
            )
        with state.lock:
            state.interrupt_pending = True
        try:
            manager.cancel(cid, actor=actor or "steer")
        except Exception:
            pass
        manager.storage.add_chat_message(
            cid,
            role="system",
            kind="notice",
            content="[已按用户新指令打断纠偏]",
            status="complete",
            meta={"steerInterrupt": True},
        )

        def _wait_and_send() -> None:
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    with state.lock:
                        if not state.prompt_active and not state.booting:
                            break
                    time.sleep(0.04)
                with state.lock:
                    state.interrupt_pending = False
                manager.send_message(
                    cid,
                    clean_text,
                    actor=actor,
                    model=model,
                    permission_mode=permission_mode,
                    effort=effort,
                )
            except Exception:
                with state.lock:
                    state.interrupt_pending = False

        threading.Thread(target=_wait_and_send, name=f"chat-steer-{cid}", daemon=True).start()
        return manager.detail(cid)

    raise ValueError(f"不支持的 steer 模式: {mode}")


def drain_next_queued_turn(manager: Any, chat_id: int) -> None:
    """If a queued follow-up exists and the session is idle, pop and send it."""
    cid = int(chat_id)
    try:
        chains = getattr(getattr(manager, "board", None), "chains", None)
        if chains is not None and chains.has_active_run(cid):
            return
    except Exception:
        pass
    state = manager._state(cid)
    with state.lock:
        if getattr(state, "interrupt_pending", False) or state.prompt_active or state.booting:
            return
        queued = get_queued_messages(manager.storage, cid)
        if not queued:
            return
        nxt = queued.pop(0)
        _save_queued(manager.storage, cid, queued)
    publish_chat_queue(manager, cid, queued)

    def _run_next() -> None:
        try:
            manager.send_message(
                cid,
                str(nxt.get("text") or ""),
                actor=str(nxt.get("actor") or "queue"),
                model=str(nxt.get("model") or ""),
                permission_mode=str(nxt.get("permissionMode") or ""),
                effort=nxt.get("effort") if "effort" in nxt else None,
            )
        except Exception:
            pass

    threading.Thread(target=_run_next, name=f"chat-queue-next-{cid}", daemon=True).start()
