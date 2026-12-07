"""Universal multi-client engine registry and GUI Bridge chat driver.

Unifies engine resolution (`acp`, `cli-turn`, `openai-api`, `gui-bridge`) so
every client family — CLI, ACP, API, and Desktop GUI (WorkBuddy, Antigravity,
Cursor, Windsurf, Trae, IDEA) — participates in the same `#view-chat` workspace
and can be switched seamlessly.
"""
from __future__ import annotations

import threading
import time
from typing import Any
import uuid

from . import cli_chat_driver, client_family, client_launcher, gui_client_bridge

GUI_BRIDGE_HARNESSES = frozenset({"workbuddy", "antigravity", "cursor", "windsurf", "trae", "idea"})

_SYNC_THROTTLE_SEC = 2.0
_SYNC_LOCK = threading.Lock()
_LAST_SYNC_AT: dict[int, float] = {}


def resolve_engine(spec: dict[str, Any] | None) -> str:
    """Resolve the execution engine id for a harness spec."""
    if not isinstance(spec, dict):
        return ""
    hid = str(spec.get("id") or "").strip().lower()
    if spec.get("supportsApiStream") or hid == "openai-api":
        return "openai-api"
    if spec.get("supportsAcp"):
        return "acp"
    if cli_chat_driver.supports_cli_chat(spec):
        return "cli-turn"
    if spec.get("kind") == "ide" or hid in GUI_BRIDGE_HARNESSES:
        return "gui-bridge"
    return ""


def resolve_companion_spec(runner, harness_id: str) -> dict[str, Any] | None:
    """Resolve an installed companion CLI spec for a GUI/IDE harness if available."""
    hid = str(harness_id or "").strip().lower()
    comp_id = gui_client_bridge.COMPANION_CLI_MAP.get(hid, "")
    if not comp_id or runner is None:
        return None
    try:
        comp_spec = runner._get_harness_spec(comp_id)
    except Exception:
        return None
    if not isinstance(comp_spec, dict):
        return None
    if resolve_engine(comp_spec) not in ("acp", "cli-turn"):
        return None
    has_bin = bool(str(comp_spec.get("resolvedPath") or "").strip())
    if not has_bin and not (comp_spec.get("available") and (comp_spec.get("supportsExec") or comp_spec.get("supportsAcp"))):
        return None
    return comp_spec


def effective_bridge_mode(
    chat: dict[str, Any] | None,
    spec: dict[str, Any],
    runner,
) -> tuple[str, dict[str, Any] | None]:
    """Return ('mcp-bridge'|'companion-cli', companion_spec_or_None)."""
    meta = (chat or {}).get("meta") if isinstance(chat, dict) else {}
    requested = str((meta or {}).get("bridgeMode") or "mcp-bridge").strip().lower()
    comp_spec = resolve_companion_spec(runner, str(spec.get("id") or ""))
    if requested == "companion-cli" and comp_spec is not None:
        return "companion-cli", comp_spec
    return "mcp-bridge", comp_spec


def _safe_gui_status(hid: str) -> tuple[dict[str, Any], dict[str, Any]]:
    act: dict[str, Any] = {}
    mcp_info: dict[str, Any] = {}
    try:
        act = gui_client_bridge.gui_activity_for(hid) or {}
    except Exception:
        act = {}
    try:
        mcp_info = gui_client_bridge.inspect_client_mcp(hid) or {}
    except Exception:
        mcp_info = {}
    return act, mcp_info


def open_gui_bridge_session(manager, chat: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Initialize or refresh metadata for a gui-bridge chat session."""
    hid = str(spec.get("id") or "").strip().lower()
    mode, comp_spec = effective_bridge_mode(chat, spec, manager.runner)
    act, mcp_info = _safe_gui_status(hid)
    updated = manager.storage.update_chat_session(
        int(chat["id"]),
        status="ready",
        last_error="",
        meta_patch={
            "chatEngine": "gui-bridge",
            "bridgeMode": mode,
            "companionCli": gui_client_bridge.COMPANION_CLI_MAP.get(hid, ""),
            "companionAvailable": bool(comp_spec),
            "mcpConfigured": bool(mcp_info.get("configured")),
            "guiState": str(act.get("state") or "offline"),
        },
    )
    return updated or chat


def _ensure_bridge_task(
    board,
    *,
    chat: dict[str, Any],
    hid: str,
    label: str,
    actor: str,
    text: str,
    proj_key: str,
) -> int:
    meta = chat.get("meta") or {}
    cand = int(chat.get("task_id") or 0) or int(meta.get("bridgeTaskId") or 0)
    if cand > 0:
        with board.lock:
            existing = board._find(cand)
        if existing and str(existing.get("status") or "") not in ("done", "abandoned"):
            return cand
    first_line = (text.splitlines()[0] if text else "").strip() or "桌面端协作"
    title = f"[{label}] {first_line[:48]}"
    res = board.claim(
        actor or "cockpit",
        title,
        [f"gui-bridge/{hid}"],
        intent="review",
        kind="chat",
        project=proj_key or "",
    )
    if res.get("ok") and isinstance(res.get("task"), dict):
        return int(res["task"]["id"])
    return cand


def dispatch_gui_bridge_turn(
    manager,
    chat: dict[str, Any],
    spec: dict[str, Any],
    *,
    text: str,
    actual_prompt: str,
    actor: str,
    handoff_attachments: list[dict[str, Any]],
    resolved_atts: list[dict[str, Any]],
    message_meta: dict[str, Any] | None,
    prompted_key: str,
) -> dict[str, Any]:
    """Dispatch a turn for a gui-bridge chat: either companion CLI or MCP Inbox + clipboard."""
    mode, comp_spec = effective_bridge_mode(chat, spec, manager.runner)
    if mode == "companion-cli" and comp_spec is not None and resolve_engine(comp_spec) in ("cli-turn", "acp"):
        return {"delegateCompanion": True, "companionSpec": comp_spec}

    chat_id = int(chat["id"])
    hid = str(spec.get("id") or "").strip().lower()
    label = str(spec.get("label") or hid)
    turn_id = uuid.uuid4().hex[:12]

    user_meta: dict[str, Any] = {"actor": actor or "cockpit", "turnId": turn_id, "source": "cockpit"}
    if handoff_attachments:
        user_meta["handoffAttachments"] = handoff_attachments
        user_meta["handoffPayload"] = actual_prompt
    if resolved_atts:
        user_meta["fileAttachments"] = [
            {k: a[k] for k in ("id", "name", "mime", "kind", "size", "sha256") if k in a}
            for a in resolved_atts
        ]
    if message_meta:
        user_meta.update(message_meta)

    manager.storage.add_chat_message(
        chat_id,
        role="user",
        kind="text",
        content=text,
        status="complete",
        meta=user_meta,
    )

    proj_key = prompted_key or str((chat.get("meta") or {}).get("projectKey") or chat.get("project_key") or "")
    tid = _ensure_bridge_task(
        manager.board,
        chat=chat,
        hid=hid,
        label=label,
        actor=actor or "cockpit",
        text=text,
        proj_key=proj_key,
    )

    last_msg_id = 0
    if tid > 0:
        manager.board.assign(tid, actor or "cockpit", hid, note=text[:200])
        if actual_prompt and actual_prompt.strip() != text.strip():
            manager.board.say(tid, actor or "cockpit", actual_prompt[:3800], to=hid)
        with manager.board.lock:
            t_row = manager.board._find(tid)
            t_msgs = (t_row or {}).get("messages") or []
            if t_msgs:
                last_msg_id = max(int(m.get("id") or 0) for m in t_msgs)

    copied = False
    try:
        copied = bool(actual_prompt and client_launcher.copy_to_host_clipboard(actual_prompt))
    except Exception:
        copied = False

    act, mcp_info = _safe_gui_status(hid)
    gui_state = str(act.get("state") or "offline")
    mcp_ok = bool(mcp_info.get("configured"))

    receipt_lines = [
        f"已投递至 **{label} MCP 收件箱**（看板任务 `#{tid}`）",
        f"- 桌面端状态：`{gui_state}` · 官方 MCP：`{'已配置' if mcp_ok else '未配置'}` · 剪贴板：`{'已同步' if copied else '未复制'}`",
        f"- 在 {label} 对话框中调用 `client_inbox_poll(client=\"{hid}\")` 即可拉取本轮完整上下文；对方通过 `task_comment` / `task_handoff` / `client_inbox_ack` 回复后会自动同步回本对话。",
    ]
    manager.storage.add_chat_message(
        chat_id,
        role="assistant",
        kind="text",
        content="\n".join(receipt_lines),
        status="complete",
        meta={
            "bridgeDispatch": True,
            "bridgeTaskId": tid,
            "client": hid,
            "turnId": turn_id,
            "clipboardCopied": copied,
            "mcpConfigured": mcp_ok,
            "guiState": gui_state,
        },
    )

    meta_patch: dict[str, Any] = {
        "chatEngine": "gui-bridge",
        "bridgeMode": "mcp-bridge",
        "bridgeTaskId": tid,
        "bridgeSyncedMsgId": last_msg_id,
        "mcpConfigured": mcp_ok,
        "guiState": gui_state,
    }
    if prompted_key:
        meta_patch["projectPromptedKey"] = prompted_key

    updated = manager.storage.update_chat_session(
        chat_id,
        status="ready",
        last_error="",
        meta_patch=meta_patch,
    ) or chat
    manager._notify(updated, force=True)
    return {"delegateCompanion": False, "detail": manager.detail(chat_id)}


def sync_gui_bridge_state(manager, chat: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Mirror incoming GUI client replies from linked Board task into chat_messages."""
    chat_id = int(chat["id"])
    meta = chat.get("meta") or {}
    hid = str(chat.get("harness") or "").strip().lower()
    tid = int(chat.get("task_id") or 0) or int(meta.get("bridgeTaskId") or 0)
    last_synced = int(meta.get("bridgeSyncedMsgId") or 0)
    fam = client_family.client_family(hid)

    now = time.monotonic()
    should_poll_board = force
    if not force:
        with _SYNC_LOCK:
            prev = _LAST_SYNC_AT.get(chat_id, 0.0)
            if (now - prev) >= _SYNC_THROTTLE_SEC:
                _LAST_SYNC_AT[chat_id] = now
                should_poll_board = True

    if should_poll_board and tid > 0:
        new_msgs: list[dict[str, Any]] = []
        with manager.board.lock:
            t_row = manager.board._find(tid)
            for m in (t_row or {}).get("messages") or []:
                mid = int(m.get("id") or 0)
                if mid <= last_synced:
                    continue
                frm = str(m.get("from") or "").strip().lower()
                if not frm or frm in ("cockpit", "board", "operator", str(chat.get("created_by") or "").strip().lower()):
                    last_synced = max(last_synced, mid)
                    continue
                if frm == hid or (fam != "other" and client_family.client_family(frm, actor=frm) == fam):
                    new_msgs.append(dict(m))
                last_synced = max(last_synced, mid)

        if new_msgs or last_synced > int(meta.get("bridgeSyncedMsgId") or 0):
            existing_board_ids = {
                int((x.get("meta") or {}).get("boardMsgId") or 0)
                for x in manager.storage.list_chat_messages(chat_id, limit=200)
                if isinstance(x.get("meta"), dict) and x["meta"].get("boardMsgId")
            }
            for m in new_msgs:
                mid = int(m.get("id") or 0)
                if mid in existing_board_ids:
                    continue
                manager.storage.add_chat_message(
                    chat_id,
                    role="assistant",
                    kind="text",
                    content=str(m.get("text") or ""),
                    status="complete",
                    meta={
                        "source": "gui-bridge-sync",
                        "boardMsgId": mid,
                        "from": m.get("from") or hid,
                        "taskId": tid,
                    },
                )
            manager.storage.update_chat_session(
                chat_id,
                meta_patch={"bridgeSyncedMsgId": last_synced},
            )

    act, mcp_info = _safe_gui_status(hid)
    comp_spec = resolve_companion_spec(manager.runner, hid)
    return {
        "client": hid,
        "mode": str(meta.get("bridgeMode") or "mcp-bridge"),
        "companionCli": gui_client_bridge.COMPANION_CLI_MAP.get(hid, ""),
        "companionAvailable": bool(comp_spec),
        "mcpConfigured": bool(mcp_info.get("configured")),
        "mcpWritable": bool(mcp_info.get("writable")),
        "guiState": str(act.get("state") or "offline"),
        "activeSession": act.get("activeSession"),
        "bridgeTaskId": tid,
    }


def open_gui_bridge_client(manager, chat: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Launch or focus the desktop GUI client with the latest user prompt copied."""
    msgs = manager.storage.list_chat_messages(int(chat["id"]), limit=30)
    prompt = ""
    for m in reversed(msgs):
        if m.get("role") == "user" and str(m.get("content") or "").strip():
            prompt = str(m["content"])
            break
    return client_launcher.launch_ide(
        str(spec.get("id") or ""),
        str(chat.get("cwd") or manager.repo_root),
        prompt=prompt,
        configured_path=str(spec.get("binaryPath") or ""),
        label=str(spec.get("label") or spec.get("id") or ""),
    )
