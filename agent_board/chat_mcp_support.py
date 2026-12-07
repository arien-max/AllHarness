"""AI 对话交接 · MCP 能力配置、跨客户端挂载与 OpenAI API 工具直调循环。

使 AI 对话交接（#view-chat）与多Agent协作（#view-collaboration）共用同一套外部 MCP 注册中心：
1. normalize_chat_mcp_config / resolve_chat_mcp_config：统一会话级勾选配置。
2. resolve_acp_servers_for_chat：为 ACP 会话（如 Devin）生成 mcpServers 列表。
3. prepare_cli_turn_mcp：为原生 CLI（Claude/CodeBuddy --mcp-config、Codex -c mcp_servers、其他 CLI 提示）挂载勾选的 MCP。
4. run_openai_chat_with_mcp：为全局大模型 API 对话注入并执行勾选的网关内置 + 外部 MCP 工具。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from . import collaboration_mcp, collaboration_tools, mcp_catalog, openai_api

MAX_CHAT_MCP_TOOL_ROUNDS = 12


def default_chat_mcp_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "useGatewayMcp": True,
        "serverIds": ["*"],
    }


def normalize_chat_mcp_config(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(fallback) if isinstance(fallback, dict) else default_chat_mcp_config()
    if not isinstance(raw, dict):
        return base
    out = {
        "enabled": bool(base.get("enabled", True)),
        "useGatewayMcp": bool(base.get("useGatewayMcp", True)),
        "serverIds": list(base.get("serverIds") if isinstance(base.get("serverIds"), list) else ["*"]),
    }
    if "enabled" in raw:
        out["enabled"] = bool(raw["enabled"])
    if "useGatewayMcp" in raw:
        out["useGatewayMcp"] = bool(raw["useGatewayMcp"])
    if "serverIds" in raw:
        sids = raw.get("serverIds")
        if isinstance(sids, str):
            sids = [x.strip() for x in sids.split(",") if x.strip()]
        if isinstance(sids, list):
            out["serverIds"] = [str(x).strip()[:64] for x in sids if str(x or "").strip()][:64]
    return out


def resolve_chat_mcp_config(chat: dict[str, Any] | None) -> dict[str, Any]:
    meta = (chat or {}).get("meta") if isinstance(chat, dict) else None
    raw = meta.get("mcpConfig") if isinstance(meta, dict) else None
    return normalize_chat_mcp_config(raw)


def resolve_acp_servers_for_chat(board: Any, chat: dict[str, Any] | None) -> list[dict[str, Any]]:
    meta = (chat or {}).get("meta") if isinstance(chat, dict) else None
    if isinstance(meta, dict) and isinstance(meta.get("mcpServers"), list):
        return list(meta["mcpServers"])
    cfg = resolve_chat_mcp_config(chat)
    if not cfg.get("enabled", True):
        return []
    reg = collaboration_mcp.get_mcp_registry(board)
    gw_url, gw_token = collaboration_tools.resolve_gateway_mcp_endpoint(board)
    return reg.to_acp_mcp_servers(
        cfg.get("serverIds"),
        gateway_mcp_url=gw_url,
        gateway_token=gw_token,
        include_gateway=bool(cfg.get("useGatewayMcp", True)),
    )


def prepare_cli_turn_mcp(board: Any, chat: dict[str, Any] | None, harness_id: str) -> dict[str, Any]:
    """为单轮 CLI 对话准备 MCP 挂载文件/参数与清理回调。"""
    hid = str(harness_id or "").strip().lower()
    meta = (chat or {}).get("meta") if isinstance(chat, dict) else None
    explicit_path = str(meta.get("mcpConfigPath") or "").strip() if isinstance(meta, dict) else ""
    if explicit_path and Path(explicit_path).is_file():
        return {"mcpConfigPath": explicit_path, "codexArgs": [], "promptHint": "", "cleanup": lambda: None}

    cfg = resolve_chat_mcp_config(chat)
    if not cfg.get("enabled", True):
        return {"mcpConfigPath": "", "codexArgs": [], "promptHint": "", "cleanup": lambda: None}

    reg = collaboration_mcp.get_mcp_registry(board)
    gw_url, gw_token = collaboration_tools.resolve_gateway_mcp_endpoint(board)
    include_gw = bool(cfg.get("useGatewayMcp", True))
    sids = cfg.get("serverIds")

    if hid in ("claude-code", "codebuddy"):
        cfg_obj = reg.to_claude_mcp_config(sids, gateway_mcp_url=gw_url, gateway_token=gw_token, include_gateway=include_gw)
        if cfg_obj.get("mcpServers"):
            fd, tmp = tempfile.mkstemp(prefix="chat-mcp-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(cfg_obj, fh, ensure_ascii=False, indent=2)

            def _cleanup() -> None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

            return {"mcpConfigPath": tmp, "codexArgs": [], "promptHint": "", "cleanup": _cleanup}
        return {"mcpConfigPath": "", "codexArgs": [], "promptHint": "", "cleanup": lambda: None}

    if hid == "codex":
        codex_args = reg.to_codex_mcp_args(sids, gateway_mcp_url=gw_url, gateway_token=gw_token, include_gateway=include_gw)
        return {"mcpConfigPath": "", "codexArgs": codex_args, "promptHint": "", "cleanup": lambda: None}

    return {"mcpConfigPath": "", "codexArgs": [], "promptHint": "", "cleanup": lambda: None}


def build_openai_mcp_policy(mcp_config: dict[str, Any], permission_mode: str = "default") -> dict[str, Any]:
    perm = str(permission_mode or "default").strip().lower()
    is_readonly = perm in ("read-only", "plan")
    can_write = not is_readonly
    return {
        "permissionMode": perm,
        "readonly": is_readonly,
        "canWrite": can_write,
        "isBypass": perm in ("bypass", "yolo", "bypasspermissions", "danger-full-access"),
        "autoApprove": True,
        "mcpEnabled": bool(mcp_config.get("enabled", True)),
        "useGatewayMcp": bool(mcp_config.get("enabled", True) and mcp_config.get("useGatewayMcp", True)),
        "serverIds": list(mcp_config.get("serverIds") if isinstance(mcp_config.get("serverIds"), list) else ["*"]),
        "toolsetProfile": "readonly" if is_readonly else "all",
        "toolsets": sorted(collaboration_tools.TOOLSET_PROFILES["readonly"] if is_readonly else mcp_catalog.ALL_TOOLSETS),
        "externalWriteAllowed": can_write,
        "skillsEnabled": False,
        "skillsScope": "all",
        "pinnedSkills": [],
        "allowSkillScripts": False,
        "allowShell": False,
        "allowPython": False,
        "allowWeb": True,
        "allowKbWrite": can_write,
        "allowProjectWrite": can_write,
        "allowLocalRead": True,
        "maxToolRounds": MAX_CHAT_MCP_TOOL_ROUNDS,
        "toolTimeoutSec": 45,
    }


class _ChatToolService:
    def __init__(self, board: Any):
        self.board = board


def run_openai_chat_with_mcp(
    manager: Any,
    chat_id: int,
    chat: dict[str, Any],
    provider: dict[str, Any],
    messages: list[dict[str, Any]],
    turn_id: str,
    *,
    cancel_event: threading.Event | None = None,
    on_delta: Callable[[str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """在 AI 对话交接（OpenAI API）中执行支持网关内置 + 外部 MCP 的流式工具调用循环。"""
    mcp_cfg = resolve_chat_mcp_config(chat)
    policy = build_openai_mcp_policy(mcp_cfg, str(chat.get("permission_mode") or "default"))
    meta = chat.get("meta") if isinstance(chat.get("meta"), dict) else {}
    proj_key = str(meta.get("projectKey") or "")
    cwd = str(chat.get("cwd") or getattr(manager.board, "repo_root", None) or Path.cwd())

    run_stub = {
        "id": f"chat-{chat_id}-{turn_id}",
        "roomId": f"chat-{chat_id}",
        "project": {"key": proj_key, "rootPath": cwd} if (proj_key or cwd) else None,
    }
    expert_stub = {"id": f"chat-{chat_id}", "name": str(chat.get("harness") or "openai-api")}
    runtime = collaboration_tools.CollabToolRuntime(_ChatToolService(manager.board), run_stub, expert_stub, policy)

    if not runtime.has_tools():
        return openai_api.stream_chat_completion(
            provider,
            messages,
            cancel_event=cancel_event,
            on_delta=on_delta,
            on_thought=on_thought,
            on_usage=on_usage,
        )

    work_msgs = [dict(m) for m in messages]
    last_user_obj = ""
    for wm in reversed(work_msgs):
        if wm.get("role") == "user":
            c = wm.get("content")
            last_user_obj = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)[:400]
            break
    cap_block = runtime.build_prompt_capability_block(last_user_obj)
    if cap_block:
        if work_msgs and work_msgs[0].get("role") == "system":
            work_msgs[0]["content"] = (str(work_msgs[0].get("content") or "") + "\n\n" + cap_block).strip()
        else:
            work_msgs.insert(0, {"role": "system", "content": cap_block})

    tool_idx = 0
    last_res: dict[str, Any] = {}
    for _round in range(MAX_CHAT_MCP_TOOL_ROUNDS):
        if cancel_event is not None and cancel_event.is_set():
            break
        try:
            res = openai_api.stream_chat_completion(
                provider,
                work_msgs,
                tools=runtime.openai_tools,
                cancel_event=cancel_event,
                on_delta=on_delta,
                on_thought=on_thought,
                on_usage=on_usage,
            )
        except Exception as exc:
            if _round == 0 and collaboration_tools._is_tools_unsupported_error(exc):
                res = openai_api.stream_chat_completion(
                    provider,
                    work_msgs,
                    cancel_event=cancel_event,
                    on_delta=on_delta,
                    on_thought=on_thought,
                    on_usage=on_usage,
                )
                return res
            raise

        last_res = res or {}
        tool_calls = last_res.get("tool_calls") or []
        if not tool_calls:
            return last_res

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": str(last_res.get("content") or "") or None,
            "tool_calls": tool_calls,
        }
        work_msgs.append(assistant_msg)

        for tc in tool_calls:
            if cancel_event is not None and cancel_event.is_set():
                break
            tool_idx += 1
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            tname = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                targs = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
            except Exception:
                targs = {}
            tc_id = str(tc.get("id") or f"call_{tool_idx}")
            tool_key = f"{turn_id}:mcp-{tool_idx}"

            manager._set_activity(chat_id, "tool", f"正在调用 MCP 工具 {tname}…")
            manager._upsert_replace(
                chat_id,
                "tool",
                "tool",
                tool_key,
                f"MCP: {tname}\nrunning\n{json.dumps(targs, ensure_ascii=False)[:320]}",
                "streaming",
                {"turnId": turn_id, "toolStatus": "running"},
            )
            manager._notify_cached(chat_id)

            result_text, is_err, _label = runtime.execute_tool_call(tname, targs, cancel_event=cancel_event)
            status_str = "error" if is_err else "completed"
            manager._upsert_replace(
                chat_id,
                "tool",
                "tool",
                tool_key,
                f"MCP: {tname}\n{status_str}\n{str(result_text or '')[:1400]}",
                "complete",
                {"turnId": turn_id, "toolStatus": status_str},
            )
            manager._notify_cached(chat_id)

            work_msgs.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": tname,
                "content": str(result_text or "")[:12000],
            })

    return last_res
