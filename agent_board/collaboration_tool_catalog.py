"""多Agent协作 · 分层工具目录（Deferred Tool Loading）与提示词能力块生成。

将工具 Schema 构建、核心直出精简集（默认 <= 28）、联网工具去重、
以及 mcp_search_tools 命中后的按需动态激活从 collaboration_tools.py 解耦。
"""
from __future__ import annotations

import os
import re
from typing import Any

from . import collaboration_mcp, env_compat, mcp_catalog

MAX_DIRECT_OPENAI_TOOLS = 68
DEFAULT_DIRECT_OPENAI_TOOLS = 28

TOOLSET_PROFILES: dict[str, tuple[str, ...]] = {
    "all": mcp_catalog.ALL_TOOLSETS,
    "dev": mcp_catalog.DEV_TOOLSETS,
    "readonly": ("core", "board", "workflow", "context", "quant", "fs"),
}

# 全量高频网关工具列表（保留兼容导出）
_DIRECT_READ_GATEWAY_TOOLS = (
    "fs_list",
    "fs_find",
    "fs_stat",
    "fs_read",
    "fs_read_batch",
    "fs_search",
    "git_status",
    "git_diff",
    "git_log",
    "code_symbols",
    "board_summary",
    "task_list",
    "context_pack",
    "local_http_probe",
    "mesh_status",
    "mesh_wait",
    "wait_agent",
    "mcp_batch",
    "mcp_tool_health",
    "quant_audit_code",
    "quant_audit_metrics",
    "quant_evidence_card",
)
_DIRECT_WRITE_GATEWAY_TOOLS = (
    "fs_edit",
    "fs_multi_edit",
    "fs_write",
    "fs_patch",
    "fs_tx_apply",
    "fs_mkdir",
    "fs_move",
    "fs_delete",
    "code_rename_symbol",
    "git_commit",
    "git_branch",
    "project_check",
    "task_claim",
    "task_close",
    "mesh_dispatch",
    "mesh_send",
    "chain_quick",
)
_DIRECT_BYPASS_GATEWAY_TOOLS = (
    "gateway_api_call",
)

# 默认精简直出核心集（其余 100+ 工具通过 mcp_search_tools 检索并按需动态激活）
_CORE_DIRECT_READ_GATEWAY_TOOLS = (
    "fs_read",
    "fs_read_batch",
    "fs_search",
    "fs_find",
    "code_symbols",
    "git_status",
    "git_diff",
    "git_log",
    "context_pack",
)
_CORE_DIRECT_WRITE_GATEWAY_TOOLS = (
    "fs_edit",
    "fs_multi_edit",
    "fs_write",
    "fs_patch",
    "project_check",
)


def resolve_direct_tool_budget() -> int:
    """解析单轮默认直出的一级 OpenAI 工具上限（默认 28，硬上限 68）。"""
    val = env_compat.env_int(
        "ALLHARNESS_COLLAB_MAX_DIRECT_TOOLS",
        "FLOWOPS_COLLAB_MAX_DIRECT_TOOLS",
        default=DEFAULT_DIRECT_OPENAI_TOOLS,
        minimum=12,
    )
    return max(12, min(MAX_DIRECT_OPENAI_TOOLS, int(val)))


def _to_openai_tool(name: str, description: str, schema: dict[str, Any]) -> dict[str, Any]:
    clean_schema = dict(schema) if isinstance(schema, dict) else {"type": "object", "properties": {}}
    if "type" not in clean_schema:
        clean_schema["type"] = "object"
    if "properties" not in clean_schema and clean_schema.get("type") == "object":
        clean_schema["properties"] = {}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": str(description or name)[:500],
            "parameters": clean_schema,
        },
    }


def _external_tool_alias(server_id: str, tool_name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]", "_", server_id)[:20]
    t = re.sub(r"[^a-zA-Z0-9_-]", "_", tool_name)[:36]
    return f"ext__{s}__{t}"[:64]


def build_tool_catalog(runtime: Any) -> None:
    """为 CollabToolRuntime 构建精简有序的一级工具目录，支持延迟加载与外部 MCP 槽位预留。"""
    tools: list[dict[str, Any]] = []
    policy = runtime.policy
    budget = resolve_direct_tool_budget()

    # 1) 网关全部 Skills 工具
    if policy.get("skillsEnabled", True):
        tools.append(_to_openai_tool(
            "gateway_skills_list",
            "搜索/列出网关中已注册的全部 Skills（不限共享，覆盖全部客户端与自定义导入目录）。",
            {
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "关键词过滤（名称/描述/路径）"},
                    "harness": {"type": "string", "description": "按客户端过滤，如 antigravity/claude-code/codex"},
                    "refresh": {"type": "boolean", "description": "是否强制重新扫描磁盘 Skills"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
            },
        ))
        tools.append(_to_openai_tool(
            "gateway_skill_read",
            "读取任意已注册 Skill 的完整 SKILL.md 指导全文与附属脚本/文档清单（支持传 id 或 name）。",
            {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "Skill 的 ID 或名称（支持模糊匹配）"},
                },
                "required": ["skill"],
            },
        ))
        tools.append(_to_openai_tool(
            "gateway_skill_read_asset",
            "读取指定 Skill 目录内的附属文档或脚本源码（如 references/*.md、scripts/*.py）。",
            {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "Skill ID 或名称"},
                    "path": {"type": "string", "description": "相对 Skill 根目录的文件路径"},
                },
                "required": ["skill", "path"],
            },
        ))
        if policy.get("allowSkillScripts"):
            tools.append(_to_openai_tool(
                "gateway_skill_run_script",
                "在绑定项目工作区运行指定 Skill 自带的脚本（.py/.ps1/.sh/.js/.mjs），获取真实执行输出。",
                {
                    "type": "object",
                    "properties": {
                        "skill": {"type": "string", "description": "Skill ID 或名称"},
                        "path": {"type": "string", "description": "Skill 内脚本相对路径"},
                        "args": {"type": "array", "items": {"type": "string"}, "description": "命令行参数"},
                    },
                    "required": ["skill", "path"],
                },
            ))

    # 2) 通用 MCP 元工具（发现与调用网关全部 119 工具 + 所有外部 MCP 服务器工具）
    if policy.get("mcpEnabled", True):
        tools.append(_to_openai_tool(
            "mcp_list_servers",
            "列出当前已挂载的全部 MCP 服务器（含 AllHarness 网关内置工具与外部 MCP 服务）及其状态。",
            {"type": "object", "properties": {}},
        ))
        tools.append(_to_openai_tool(
            "mcp_search_tools",
            "按关键词、服务器或 toolset 检索所有已挂载 MCP 服务器的工具名称、描述与入参 Schema，命中后会自动激活供直接调用。",
            {
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "搜索关键词（留空列出摘要）"},
                    "server": {"type": "string", "description": "限定服务器 ID（allharness-gateway 或外部 ID）"},
                    "toolset": {"type": "string", "description": "网关内置 toolset（core/board/workflow/runs/chat/mesh/quant/context/worktrees/deploy/fs）"},
                    "refresh": {"type": "boolean", "description": "是否实时探测外部 MCP 工具列表"},
                },
            },
        ))
        tools.append(_to_openai_tool(
            "mcp_call_tool",
            "通用 MCP 调用入口：调用网关内置（allharness-gateway）或任意外部已挂载 MCP 服务器的指定工具。",
            {
                "type": "object",
                "properties": {
                    "server": {"type": "string", "description": "目标 MCP 服务器 ID，默认 allharness-gateway"},
                    "tool": {"type": "string", "description": "目标工具名称"},
                    "arguments": {"type": "object", "description": "工具入参 JSON 对象"},
                },
                "required": ["tool"],
            },
        ))

    # 3) 群聊上下文 / 知识库 / 联网工具（去重：webResearch=True 时只挂 web_search，不重复挂 collab_web_search）
    tools.append(_to_openai_tool(
        "collab_room_context",
        "读取本群未截断的完整消息记录、长期记忆与其它专家/任务的原始产出（弥补提示词摘要截断）。",
        {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["messages", "results", "memory"], "description": "查询类型"},
                "taskId": {"type": "string", "description": "kind=results 时可选指定任务 ID"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 40},
            },
        },
    ))
    tools.append(_to_openai_tool(
        "collab_recall_archive",
        "跨会话检索历史压缩无损归档、已结清结论与沉淀的过程技能（SQLite FTS5 BM25）。",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词"},
                "scope": {"type": "string", "enum": ["room", "all"], "description": "room=本群，all=跨群全局"},
                "kind": {"type": "string", "enum": ["compaction_archive", "run_conclusion", "procedural_skill", ""], "description": "可选过滤类型"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12},
            },
            "required": ["query"],
        },
    ))
    from . import collaboration_supernova
    _sn_room = (runtime.run or {}).get("room") or {}
    if collaboration_supernova.is_supernova_expert(runtime.expert) or str(_sn_room.get("leadId") or "") == collaboration_supernova.SUPERNOVA_EXPERT_ID:
        tools.append(_to_openai_tool(
            "supernova_god_search",
            "【上帝视角】跨所有群聊、长时记忆、压缩归档与历史结论极速检索，只返回高密度命中片段。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词"},
                    "roomId": {"type": "string", "description": "可选限定群聊 ID"},
                    "kind": {"type": "string", "enum": ["message", "room_memory", "run_final", "research_result", "peer_exchange", "memory", ""], "description": "可选内容类型"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15},
                },
                "required": ["query"],
            },
        ))
        tools.append(_to_openai_tool(
            "supernova_room_digest",
            "【上帝视角】列出所有群聊目录与最新结论摘要，或定向读取指定群聊的记忆切片（不倒原始刷屏流水）。",
            {
                "type": "object",
                "properties": {
                    "roomId": {"type": "string", "description": "可选指定群聊 ID（留空列出所有群聊目录摘要）"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
            },
        ))
        tools.append(_to_openai_tool(
            "supernova_memory_manage",
            "管理 Supernova 跨群核心记忆、Honcho 画像字段、长时记忆与排错经验（经 2 级安全门）。",
            {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["view_core", "remember", "update_profile", "search_memory", "record_lesson", "forget"]},
                    "kind": {"type": "string", "enum": ["fact", "preference", "decision", "knowledge", "project_context", "goal"]},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "tags": {"type": "string"},
                    "key": {"type": "string"},
                    "label": {"type": "string"},
                    "value": {"type": "string"},
                    "query": {"type": "string"},
                    "signature": {"type": "string"},
                    "fixAdvice": {"type": "string"},
                    "id": {"type": "string"},
                    "importance": {"type": "number"},
                },
                "required": ["action"],
            },
        ))
    tools.append(_to_openai_tool(
        "collab_kb_search",
        "检索网关知识库（项目文档、历史协作结论、排障经验、压缩归档原文）。",
        {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "搜索关键词"},
                "project": {"type": "string", "description": "项目 key（留空自动查当前绑定项目与全局）"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["q"],
        },
    ))
    if policy.get("allowKbWrite"):
        tools.append(_to_openai_tool(
            "collab_kb_save",
            "把已验证的高价值发现、架构结论或排障方案沉淀写入网关知识库。",
            {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "知识卡标题"},
                    "content": {"type": "string", "description": "知识正文（Markdown）"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "content"],
            },
        ))

    web_research_on = bool((runtime.run or {}).get("webResearch"))
    if policy.get("allowWeb"):
        if web_research_on:
            tools.append(_to_openai_tool(
                "web_search",
                "按需联网检索公开网页、论文、技术文档与最新动态。仅当本地项目/知识库缺乏外部事实时调用；严禁对纯本地代码或本地数据库问题盲目联网。",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "精准检索词"},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 8},
                    },
                    "required": ["query"],
                },
            ))
        else:
            tools.append(_to_openai_tool(
                "collab_web_search",
                "通过网关联邦搜索引擎实时联网检索资料与文档。",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜索词"},
                        "maxResults": {"type": "integer", "minimum": 1, "maximum": 12},
                    },
                    "required": ["query"],
                },
            ))
        tools.append(_to_openai_tool(
            "collab_web_fetch",
            "抓取指定网页正文用于实时核查文档或外部数据。",
            {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// 或 https:// URL"},
                },
                "required": ["url"],
            },
        ))

    # 4) 高权限本地执行工具
    if policy.get("allowShell"):
        tools.append(_to_openai_tool(
            "collab_shell_exec",
            "在绑定项目工作区直接执行 Shell 命令（测试、构建、git、脚本等；代码检索与文件读写请优先用 fs_search/fs_find/fs_read_batch/code_symbols/fs_edit），返回真实 stdout/stderr/exitCode。",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的命令"},
                    "cwd": {"type": "string", "description": "可选子目录或工作目录（默认绑定项目或隔离 Worktree 根目录）"},
                    "timeoutSec": {"type": "integer", "minimum": 5, "maximum": 240},
                },
                "required": ["command"],
            },
        ))
    if policy.get("allowPython"):
        tools.append(_to_openai_tool(
            "collab_python_exec",
            "在绑定项目工作区直接运行 Python 代码（数据分析、量化回测复算、脚本验证），返回 stdout/stderr/exitCode。",
            {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "完整 Python 代码"},
                    "timeoutSec": {"type": "integer", "minimum": 5, "maximum": 240},
                },
                "required": ["code"],
            },
        ))
    if policy.get("allowLocalRead"):
        tools.append(_to_openai_tool(
            "collab_read_local_file",
            "读取本机任意非敏感文本文件（含项目外文档、Skill 文件、日志等，自动拦截密钥目录）。",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件绝对路径"},
                    "startLine": {"type": "integer", "minimum": 1},
                    "endLine": {"type": "integer", "minimum": 1},
                },
                "required": ["path"],
            },
        ))

    # 5) 网关内置 MCP 精简核心直出工具（常用工具+基座直出，其余按需通过 mcp_search_tools FTS5 检索动态激活）
    has_ext = bool(runtime.active_external_servers)
    ext_reserve = 8 if has_ext else 0
    gw_cap = max(len(tools), budget - ext_reserve)
    if policy.get("useGatewayMcp"):
        from . import collaboration_capability_index

        vis = mcp_catalog.visible_tools("operator", runtime.mcp_ctx.toolsets, readonly=runtime.mcp_ctx.readonly)
        runtime.gateway_visible_by_name = {t.name: t for t in vis}
        sn_brain = getattr(getattr(runtime, "service", None), "supernova_brain", None)
        hot_mcp_map = {x["name"]: x["useCount"] for x in sn_brain.get_top_capabilities("mcp", 10)} if sn_brain is not None else {}
        direct_names = collaboration_capability_index.select_hot_direct_mcp_tools(
            runtime.gateway_visible_by_name,
            policy,
            hot_usage_map=hot_mcp_map,
            objective=str((runtime.run or {}).get("objective") or ""),
            max_slots=max(12, gw_cap - len(tools)),
        )
        for tname in direct_names:
            t_obj = runtime.gateway_visible_by_name.get(tname)
            if t_obj is not None and len(tools) < gw_cap:
                tools.append(_to_openai_tool(t_obj.name, f"[Gateway MCP] {t_obj.description}", t_obj.schema))

    # 6) 外部已连接 MCP 工具直接展平暴露（预留槽位优先保障，其余可通过 mcp_search_tools 激活）
    for srv in runtime.active_external_servers:
        sid = str(srv["id"])
        cached_tools = srv.get("tools") or []
        if not cached_tools and srv.get("probeStatus") == "idle":
            try:
                probed = runtime.registry.probe_server(sid, force=False)
                cached_tools = probed.get("tools") or []
            except Exception:
                cached_tools = []
        for t in cached_tools:
            if len(tools) >= budget:
                break
            tname = str(t.get("name") or "")
            if not tname:
                continue
            alias = _external_tool_alias(sid, tname)
            if alias in runtime.external_alias_map:
                continue
            runtime.external_alias_map[alias] = (sid, tname)
            tools.append(_to_openai_tool(
                alias,
                f"[External MCP:{srv.get('name') or sid}] {t.get('description') or tname}",
                t.get("inputSchema") or {"type": "object", "properties": {}},
            ))

    runtime.openai_tools = sorted(tools, key=lambda t: str((t.get("function") or {}).get("name") or ""))
    runtime._base_openai_tools = list(runtime.openai_tools)


def promote_discovered_tools(runtime: Any, hits: list[dict[str, Any]], *, max_add: int = 6) -> list[str]:
    """将 mcp_search_tools 命中的工具按需动态挂载到 runtime.openai_tools，实现延迟加载。"""
    if not hits or max_add <= 0:
        return []
    existing_names = {
        str((t.get("function") or {}).get("name") or "")
        for t in (runtime.openai_tools or [])
        if isinstance(t, dict)
    }
    ext_by_id = {str(s["id"]): s for s in (runtime.active_external_servers or []) if isinstance(s, dict) and s.get("id")}
    added_names: list[str] = []
    for hit in hits:
        if len(added_names) >= max_add or len(runtime.openai_tools) >= MAX_DIRECT_OPENAI_TOOLS:
            break
        srv = str(hit.get("server") or "").strip()
        tname = str(hit.get("tool") or "").strip()
        if not tname:
            continue
        if srv == collaboration_mcp.BUILTIN_SERVER_ID:
            if tname in existing_names:
                continue
            t_obj = runtime.gateway_visible_by_name.get(tname)
            if t_obj is None:
                continue
            runtime.openai_tools.append(_to_openai_tool(t_obj.name, f"[Gateway MCP] {t_obj.description}", t_obj.schema))
            existing_names.add(t_obj.name)
            added_names.append(t_obj.name)
        elif srv in ext_by_id:
            alias = _external_tool_alias(srv, tname)
            if alias in existing_names or alias in runtime.external_alias_map:
                continue
            srv_obj = ext_by_id[srv]
            raw_list = srv_obj.get("tools") or []
            matched_schema: dict[str, Any] = {"type": "object", "properties": {}}
            matched_desc = tname
            for raw_t in raw_list:
                if str(raw_t.get("name") or "") == tname:
                    matched_schema = raw_t.get("inputSchema") or matched_schema
                    matched_desc = str(raw_t.get("description") or tname)
                    break
            runtime.external_alias_map[alias] = (srv, tname)
            runtime.openai_tools.append(
                _to_openai_tool(alias, f"[External MCP:{srv_obj.get('name') or srv}] {matched_desc}", matched_schema)
            )
            existing_names.add(alias)
            added_names.append(alias)
    # 仅尾部追加新工具，严禁重排已有工具前缀，确保 KV Prefix Cache 命中
    return added_names


def reset_promoted_tools(runtime: Any) -> int:
    """交棒重置干净上下文时，将工具目录恢复为初始精简基座集，防止动态激活工具累积膨胀。"""
    base = getattr(runtime, "_base_openai_tools", None)
    if not isinstance(base, list):
        return 0
    before = len(runtime.openai_tools or [])
    runtime.openai_tools = list(base)
    return max(0, before - len(runtime.openai_tools))


def build_prompt_capability_block(runtime: Any, objective: str, *, include_skill_paths: bool = False) -> str:
    """生成工具与 Skills 能力说明块（低冗余）。"""
    from . import collaboration_tools

    room_budget = int(((runtime.run.get("room") or {}).get("tokenBudget")) or 524288)
    if room_budget <= 24000:
        if not runtime.policy.get("mcpEnabled") and not runtime.policy.get("skillsEnabled"):
            return ""
        return "已启用 MCP 与网关全量 Skills（可用 mcp_search_tools / gateway_skills_list 按需检索调用）。"
    parts: list[str] = []
    perm = runtime.policy["permissionMode"]
    if runtime.policy["isBypass"]:
        parts.append(
            "【已授予最高协作权限（Bypass · 全权执行）】可调用所有已挂载 MCP 工具、读取并执行网关注册的全部 Skills、"
            "读写绑定项目工作区、运行 Shell/Python 取证、读写知识库及联网核验；优先用真实工具取证，严禁编造。"
        )
    elif runtime.policy["canWrite"]:
        parts.append(
            "【已授予工作区读写权限（Read-Write）】可调用已挂载 MCP 工具、网关全部 Skills、读写绑定项目代码并运行测试取证。"
        )
    elif perm == "read-only":
        parts.append(
            "【只读研究权限（Read-Only）】可调用只读 MCP 工具与读取网关全部 Skills 取证；禁止写入或执行写操作。"
        )
    else:
        parts.append(
            "【默认协作权限】可调用已挂载 MCP 工具与网关全部 Skills 深度取证。"
        )

    if runtime.policy.get("mcpEnabled"):
        srv_lines = []
        if runtime.policy.get("useGatewayMcp"):
            srv_lines.append(
                f"- `allharness-gateway`（内置进程内直连，可用 {len(runtime.gateway_visible_by_name)} 工具；"
                "已精简直出基座+常用高频工具，其余全量已建 FTS5 索引，随时可用 `mcp_search_tools` 极速检索并按需激活）"
            )
        for s in runtime.active_external_servers:
            srv_lines.append(
                f"- `{s['id']}` ({s.get('name')}, {s.get('transport')}, 工具数={s.get('toolCount') or 0})"
            )
        if srv_lines:
            parts.append("已挂载 MCP 服务器：\n" + "\n".join(srv_lines))

    skills_block = collaboration_tools.build_skills_prompt_index(
        runtime.board, objective, runtime.policy, include_paths=include_skill_paths
    )
    if skills_block:
        parts.append(skills_block)
    return "\n\n".join(parts)


def build_text_fallback_protocol_hint(runtime: Any) -> str:
    """当上游 OpenAI 代理不支持原生 `tools` 字段时，自动降级为结构化 `<mcp_call>` 协议。"""
    names = [t["function"]["name"] for t in (runtime.openai_tools or [])[:40]]
    return (
        "\n\n【工具调用文本协议（当前模型接口不支持原生 function calling，已自动启用兼容模式）】\n"
        "如需调用工具，请在回复中输出一个或多个如下标签（不要包裹在 markdown 代码块中）：\n"
        '<mcp_call>{"tool":"工具名","arguments":{...}}</mcp_call>\n'
        "系统执行后会把真实工具返回注入下一轮对话，直到你不再输出 `<mcp_call>` 并给出最终结果。\n"
        "当前可用工具：" + ", ".join(names)
    )
