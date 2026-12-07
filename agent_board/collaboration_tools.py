"""多Agent协作 · 统一工具执行引擎、网关全量 Skills 调用、最大权限策略与 API ReAct 循环。

核心职责：
1. 统一专家级/群聊级权限、MCP 挂载、网关全量 Skills 访问与自动审批策略。
2. 零网络开销进程内直连 AllHarness Gateway 内置 MCP（119 工具），同时无缝桥接外部 MCP（HTTP/SSE/stdio）。
3. 打破 `shared=True` 限制，让所有群聊成员可发现、读取、查阅附属文件并运行网关注册的**全部** Skills。
4. 为 API 专家提供原生 OpenAI Function Calling + 自动文本降级 (`<mcp_call>`) 双模多轮 ReAct 工具循环，
   并补充 Shell / Python / 联网 / 知识库 / 群聊全量上下文 / 本机非敏感文件读取等实战工具。
5. 为 CLI/Harness（ACP & cli-turn）自动挂载网关与外部 MCP，并在 Bypass 模式下自动放行权限请求。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable

from . import collaboration_guard, env_compat
from . import collaboration_mcp
from . import mcp_catalog
from . import mcp_tool_ergonomics
from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

MAX_TOOL_RESULT_CHARS = 12000
MAX_SKILL_READ_CHARS = 24000
MAX_DIRECT_OPENAI_TOOLS = 68
DEFAULT_MAX_TOOL_ROUNDS = 16
MAX_ALLOWED_TOOL_ROUNDS = 32
DEFAULT_TOOL_TIMEOUT_SEC = 90

TOOLSET_PROFILES: dict[str, tuple[str, ...]] = {
    "all": mcp_catalog.ALL_TOOLSETS,
    "dev": mcp_catalog.DEV_TOOLSETS,
    "readonly": ("core", "board", "workflow", "context", "quant", "fs"),
}

# 直接作为一级 OpenAI function-calling 暴露的高频网关 MCP 工具（其余全部通过 mcp_search_tools + mcp_call_tool 可达）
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
    "mcp_batch",  # each sub-call independently enforces role/readonly permissions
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

# 极端毁灭性命令安全红线（即使在最大权限下也拦截明显误操作自毁系统）
_DANGEROUS_SHELL_PATTERNS = (
    re.compile(r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/\s*$|/\*|[A-Za-z]:\\?\s*$)", re.IGNORECASE),
    re.compile(r"\b(?:format|diskpart|bcdedit|mkfs|dd\s+if=/dev/(?:zero|random)\s+of=/dev/[sh]d)", re.IGNORECASE),
    re.compile(r"\b(?:shutdown|reboot|halt|poweroff|Stop-Computer|Restart-Computer)\b", re.IGNORECASE),
    re.compile(r"\bRemove-Item\b[^\n]*-Recurse[^\n]*\b(?:C:\\|/|~)\s*(?:-Force|$)", re.IGNORECASE),
    re.compile(r"\breg\s+delete\s+HKLM\\", re.IGNORECASE),
)

_SENSITIVE_FILE_PARTS = (
    "/.ssh/",
    "/.aws/",
    "/.gnupg/",
    "/backend/.keys/",
    "secrets.local.env",
    "gateway-token",
    "mcp-tokens.json",
    "openai-providers.json",
    "collab-mcp-servers.json",
)
_SENSITIVE_FILE_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"})

_MCP_CALL_TAG_RE = re.compile(r"<mcp_call>\s*([\s\S]*?)\s*</mcp_call>", re.IGNORECASE)


def default_mcp_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "useGatewayMcp": True,
        "serverIds": ["*"],
        "toolsetProfile": "all",
        "toolsets": [],
        "externalWriteAllowed": True,
    }


def default_skills_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "scope": "all",
        "pinnedSkills": [],
        "allowScripts": True,
    }


def default_tool_policy(*, auto_approve: bool = True) -> dict[str, Any]:
    return {
        "autoApprove": bool(auto_approve),
        "allowShell": True,
        "allowPython": True,
        "allowWeb": True,
        "allowKbWrite": True,
        "allowProjectWrite": True,
        "maxToolRounds": DEFAULT_MAX_TOOL_ROUNDS,
        "toolTimeoutSec": DEFAULT_TOOL_TIMEOUT_SEC,
    }


def normalize_mcp_config(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(fallback) if isinstance(fallback, dict) else default_mcp_config()
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    for k in ("enabled", "useGatewayMcp", "externalWriteAllowed"):
        if k in raw:
            out[k] = bool(raw[k])
    if "serverIds" in raw:
        sids = raw.get("serverIds")
        if isinstance(sids, str):
            sids = [x.strip() for x in sids.split(",") if x.strip()]
        if isinstance(sids, list):
            cleaned = [str(x).strip()[:64] for x in sids if str(x or "").strip()][:64]
            out["serverIds"] = cleaned
    if "toolsetProfile" in raw:
        prof = str(raw.get("toolsetProfile") or "all").strip().lower()
        out["toolsetProfile"] = prof if prof in ("all", "dev", "readonly", "custom") else "all"
    if "toolsets" in raw:
        ts = raw.get("toolsets")
        if isinstance(ts, list):
            out["toolsets"] = [str(x).strip() for x in ts if str(x).strip() in mcp_catalog.ALL_TOOLSETS]
    return out


def normalize_skills_config(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(fallback) if isinstance(fallback, dict) else default_skills_config()
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    for k in ("enabled", "allowScripts"):
        if k in raw:
            out[k] = bool(raw[k])
    if "scope" in raw:
        sc = str(raw.get("scope") or "all").strip().lower()
        out["scope"] = sc if sc in ("all", "shared", "selected") else "all"
    if "pinnedSkills" in raw:
        ps = raw.get("pinnedSkills")
        if isinstance(ps, str):
            ps = [x.strip() for x in re.split(r"[,，\n]+", ps) if x.strip()]
        if isinstance(ps, list):
            out["pinnedSkills"] = [str(x).strip()[:160] for x in ps if str(x or "").strip()][:30]
    return out


def normalize_tool_policy(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(fallback) if isinstance(fallback, dict) else default_tool_policy()
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    for k in ("autoApprove", "allowShell", "allowPython", "allowWeb", "allowKbWrite", "allowProjectWrite"):
        if k in raw:
            out[k] = bool(raw[k])
    if "maxToolRounds" in raw:
        try:
            out["maxToolRounds"] = max(1, min(MAX_ALLOWED_TOOL_ROUNDS, int(raw["maxToolRounds"])))
        except (TypeError, ValueError):
            pass
    if "toolTimeoutSec" in raw:
        try:
            out["toolTimeoutSec"] = max(10, min(300, int(raw["toolTimeoutSec"])))
        except (TypeError, ValueError):
            pass
    return out


def resolve_effective_policy(expert: dict[str, Any], room: dict[str, Any] | None = None) -> dict[str, Any]:
    """合并专家级与群聊级 MCP / Skills / 权限配置，生成最终生效策略。"""
    room = room or {}
    perm = str(expert.get("permissionMode") or "bypass").strip().lower()
    if perm not in ("default", "read-only", "read-write", "bypass"):
        perm = "bypass"

    room_mcp = normalize_mcp_config(room.get("mcpConfig"))
    exp_mcp = normalize_mcp_config(expert.get("mcpConfig"), fallback=room_mcp)
    mcp_enabled = bool(room_mcp.get("enabled", True) and exp_mcp.get("enabled", True))

    room_skills = normalize_skills_config(room.get("skillsConfig"))
    exp_skills = normalize_skills_config(expert.get("skillsConfig"), fallback=room_skills)
    skills_enabled = bool(room_skills.get("enabled", True) and exp_skills.get("enabled", True))

    # 合并 pinnedSkills（去重保序）
    pinned: list[str] = []
    for item in [*(room_skills.get("pinnedSkills") or []), *(exp_skills.get("pinnedSkills") or [])]:
        if item and item not in pinned:
            pinned.append(item)

    room_tp_raw = room.get("toolPolicy") if isinstance(room.get("toolPolicy"), dict) else {}
    exp_tp_raw = expert.get("toolPolicy") if isinstance(expert.get("toolPolicy"), dict) else {}
    room_tp = normalize_tool_policy(room_tp_raw)
    exp_tp = normalize_tool_policy(exp_tp_raw, fallback=room_tp)

    # 显式审批兼容策略：
    # - 显式配置了 room.toolPolicy.autoApprove 或 expert.toolPolicy.autoApprove 时按显式配置生效；
    # - 否则 bypass 自动放行；read-only/read-write/default CLI 保留原有人工逐次审批（兼容历史安全单测）。
    if "autoApprove" in exp_tp_raw:
        auto_approve = bool(exp_tp_raw["autoApprove"])
    elif "autoApprove" in room_tp_raw:
        auto_approve = bool(room_tp_raw["autoApprove"])
    else:
        auto_approve = perm == "bypass"

    is_readonly = perm == "read-only"
    can_write = perm in ("bypass", "read-write")
    is_bypass = perm == "bypass"

    # toolset 解析
    prof = str(exp_mcp.get("toolsetProfile") or "all").lower()
    if is_readonly or prof == "readonly":
        toolsets = set(TOOLSET_PROFILES["readonly"])
    elif prof == "custom" and exp_mcp.get("toolsets"):
        toolsets = set(exp_mcp["toolsets"])
    else:
        toolsets = set(TOOLSET_PROFILES.get(prof, mcp_catalog.ALL_TOOLSETS))

    return {
        "permissionMode": perm,
        "readonly": is_readonly,
        "canWrite": can_write,
        "isBypass": is_bypass,
        "autoApprove": auto_approve,
        "mcpEnabled": mcp_enabled,
        "useGatewayMcp": bool(mcp_enabled and room_mcp.get("useGatewayMcp", True) and exp_mcp.get("useGatewayMcp", True)),
        "serverIds": list(exp_mcp.get("serverIds") if exp_mcp.get("serverIds") is not None else ["*"]),
        "toolsetProfile": prof,
        "toolsets": sorted(toolsets),
        "externalWriteAllowed": bool(can_write and exp_mcp.get("externalWriteAllowed", True) and room_mcp.get("externalWriteAllowed", True)),
        "skillsEnabled": skills_enabled,
        "skillsScope": str(exp_skills.get("scope") or room_skills.get("scope") or "all"),
        "pinnedSkills": pinned,
        "allowSkillScripts": bool(can_write and skills_enabled and exp_skills.get("allowScripts", True) and room_skills.get("allowScripts", True)),
        "allowShell": bool(can_write and exp_tp.get("allowShell", True) and room_tp.get("allowShell", True)),
        "allowPython": bool(can_write and exp_tp.get("allowPython", True) and room_tp.get("allowPython", True)),
        "allowWeb": bool(exp_tp.get("allowWeb", True) and room_tp.get("allowWeb", True)),
        "allowKbWrite": bool(not is_readonly and exp_tp.get("allowKbWrite", True) and room_tp.get("allowKbWrite", True)),
        "allowProjectWrite": bool(can_write and exp_tp.get("allowProjectWrite", True) and room_tp.get("allowProjectWrite", True)),
        "allowLocalRead": bool(is_bypass),
        "maxToolRounds": int(exp_tp.get("maxToolRounds") or DEFAULT_MAX_TOOL_ROUNDS),
        "toolTimeoutSec": int(exp_tp.get("toolTimeoutSec") or DEFAULT_TOOL_TIMEOUT_SEC),
    }


# ── 网关全量 Skills 访问层（突破 shared=True 限制，覆盖所有已注册 Skills） ─────────


def list_all_gateway_skills(
    board,
    *,
    q: str = "",
    harness: str = "",
    origin: str = "",
    shared_only: bool = False,
    refresh: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    """列出网关中已注册的全部 Skills（包括非共享、自定义目录、多客户端和项目级 Skills）。"""
    storage = getattr(board, "storage", None)
    hub = getattr(board, "hub", None)
    rows: list[dict[str, Any]] = []
    if refresh and hub is not None and hasattr(hub, "scan_skills"):
        try:
            hub.scan_skills(force=True)
        except Exception:
            pass
    if storage is not None and hasattr(storage, "list_skills"):
        try:
            rows = storage.list_skills(shared=True if shared_only else None, include_content=False) or []
        except Exception:
            rows = []
    if not rows and hub is not None and hasattr(hub, "scan_skills"):
        try:
            res = hub.scan_skills(force=False)
            rows = list((res or {}).get("items") or [])
            if shared_only:
                rows = [r for r in rows if r.get("shared")]
        except Exception:
            rows = []

    ql = str(q or "").strip().lower()
    hl = str(harness or "").strip().lower()
    ol = str(origin or "").strip().lower()
    filtered: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("available") is False:
            continue
        if hl and str(r.get("harness") or "").lower() != hl and str(r.get("clientLabel") or "").lower() != hl:
            continue
        if ol and str(r.get("origin") or "").lower() != ol:
            continue
        if ql:
            hay = " ".join(
                str(r.get(k) or "")
                for k in ("id", "name", "description", "harness", "clientLabel", "origin", "projectKey", "sourcePath")
            ).lower()
            if not all(tok in hay for tok in ql.split()):
                continue
        filtered.append(r)

    by_harness: dict[str, int] = {}
    for r in rows:
        if isinstance(r, dict) and r.get("available") is not False:
            hk = str(r.get("clientLabel") or r.get("harness") or "other")
            by_harness[hk] = by_harness.get(hk, 0) + 1

    cap = max(1, min(500, int(limit or 200)))
    return {
        "totalRegistered": len([r for r in rows if isinstance(r, dict) and r.get("available") is not False]),
        "matched": len(filtered),
        "byClient": by_harness,
        "items": filtered[:cap],
    }


def _skill_dir_assets(source_path: Path, max_files: int = 40) -> list[dict[str, Any]]:
    skill_dir = source_path.parent if source_path.is_file() else source_path
    if not skill_dir.is_dir():
        return []
    assets: list[dict[str, Any]] = []
    try:
        for child in sorted(skill_dir.rglob("*")):
            if len(assets) >= max_files:
                break
            if not child.is_file():
                continue
            rel = child.relative_to(skill_dir).as_posix()
            if "__pycache__" in rel or "/.git/" in ("/" + rel) or rel.startswith("."):
                continue
            if child.resolve() == source_path.resolve():
                continue
            try:
                sz = child.stat().st_size
            except OSError:
                sz = 0
            assets.append({
                "path": rel,
                "size": sz,
                "runnable": child.suffix.lower() in (".py", ".ps1", ".sh", ".js", ".mjs"),
            })
    except Exception:
        pass
    return assets


def get_gateway_skill(board, identifier: str) -> dict[str, Any] | None:
    """按精确 ID、精确名称或模糊名称查找并读取任意已注册 Skill 的完整 SKILL.md 与附属文件清单。"""
    key = str(identifier or "").strip()
    if not key:
        return None
    storage = getattr(board, "storage", None)
    hub = getattr(board, "hub", None)
    row = None
    if storage is not None and hasattr(storage, "get_skill"):
        try:
            row = storage.get_skill(key, include_content=True)
        except Exception:
            row = None
    if row is None:
        all_rows = list_all_gateway_skills(board, limit=500).get("items") or []
        kl = key.lower()
        row = next((r for r in all_rows if str(r.get("id") or "").lower() == kl), None)
        if row is None:
            row = next((r for r in all_rows if str(r.get("name") or "").lower() == kl), None)
        if row is None:
            row = next(
                (r for r in all_rows if kl in str(r.get("name") or "").lower() or kl in str(r.get("id") or "").lower()),
                None,
            )
    if not row:
        return None
    if hub is not None and hasattr(hub, "get_skill_detail"):
        try:
            det = hub.get_skill_detail(str(row.get("id") or ""))
            if isinstance(det, dict) and det.get("ok") and isinstance(det.get("skill"), dict):
                row = det["skill"]
        except Exception:
            pass
    src_raw = str(row.get("sourcePath") or "")
    src_path = Path(src_raw) if src_raw else None
    content = str(row.get("content") or "")
    if src_path and src_path.is_file():
        try:
            content = src_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    assets = _skill_dir_assets(src_path) if src_path else []
    return {
        "id": str(row.get("id") or ""),
        "name": str(row.get("name") or ""),
        "description": str(row.get("description") or ""),
        "harness": str(row.get("harness") or ""),
        "clientLabel": str(row.get("clientLabel") or ""),
        "origin": str(row.get("origin") or ""),
        "projectKey": str(row.get("projectKey") or ""),
        "shared": bool(row.get("shared")),
        "sourcePath": src_raw,
        "content": _redact_secrets(content)[:MAX_SKILL_READ_CHARS],
        "truncated": len(content) > MAX_SKILL_READ_CHARS,
        "assets": assets,
    }


def read_skill_asset(board, skill_identifier: str, rel_path: str) -> dict[str, Any]:
    skill = get_gateway_skill(board, skill_identifier)
    if not skill:
        raise ValueError(f"未找到 Skill: {skill_identifier}")
    src_path = Path(str(skill.get("sourcePath") or ""))
    skill_dir = (src_path.parent if src_path.is_file() else src_path).resolve()
    rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        raise ValueError("附属文件路径不合法")
    target = (skill_dir / rel).resolve()
    try:
        target.relative_to(skill_dir)
    except ValueError as exc:
        raise ValueError("禁止越界读取 Skill 目录之外的文件") from exc
    if not target.is_file():
        raise ValueError(f"Skill 附属文件不存在: {rel}")
    if target.suffix.lower() in _SENSITIVE_FILE_EXTS:
        raise ValueError("禁止读取密钥证书文件")
    text_body = _redact_secrets(target.read_text(encoding="utf-8", errors="replace"))
    return {
        "skillId": skill["id"],
        "skillName": skill["name"],
        "path": rel,
        "content": text_body[:MAX_TOOL_RESULT_CHARS],
        "truncated": len(text_body) > MAX_TOOL_RESULT_CHARS,
    }


def run_skill_script(
    board,
    skill_identifier: str,
    rel_path: str,
    args: list[str] | None,
    *,
    cwd: str,
    timeout_sec: int = 60,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    skill = get_gateway_skill(board, skill_identifier)
    if not skill:
        raise ValueError(f"未找到 Skill: {skill_identifier}")
    src_path = Path(str(skill.get("sourcePath") or ""))
    skill_dir = (src_path.parent if src_path.is_file() else src_path).resolve()
    rel = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        raise ValueError("脚本路径不合法")
    target = (skill_dir / rel).resolve()
    try:
        target.relative_to(skill_dir)
    except ValueError as exc:
        raise ValueError("禁止执行 Skill 目录之外的脚本") from exc
    if not target.is_file():
        raise ValueError(f"Skill 脚本不存在: {rel}")
    ext = target.suffix.lower()
    str_args = [str(a) for a in (args or [])][:40]
    if ext == ".py":
        argv = [sys.executable, str(target), *str_args]
    elif ext in (".js", ".mjs"):
        node = shutil.which("node")
        if not node:
            raise ValueError("本机未检测到 node，无法执行 JS Skill 脚本")
        argv = [node, str(target), *str_args]
    elif ext == ".ps1":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            raise ValueError("本机未检测到 PowerShell，无法执行 ps1 Skill 脚本")
        argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target), *str_args]
    elif ext == ".sh":
        bash = shutil.which("bash") or shutil.which("sh")
        if not bash:
            raise ValueError("本机未检测到 bash/sh，无法执行 sh Skill 脚本")
        argv = [bash, str(target), *str_args]
    else:
        raise ValueError(f"不支持的 Skill 脚本后缀: {ext}（支持 .py / .js / .mjs / .ps1 / .sh）")
    res = _run_subprocess_bounded(argv, cwd=cwd, timeout_sec=timeout_sec, cancel_event=cancel_event)
    return {"skillName": skill["name"], "script": rel, **res}


def build_skills_prompt_index(board, objective: str, policy: dict[str, Any], *, include_paths: bool = False) -> str:
    """构建低 Token 的网关全量 Skills 索引提示段（按任务关键词排序，优先展示最相关和置顶 Skills）。"""
    if not policy.get("skillsEnabled", True):
        return ""
    shared_only = policy.get("skillsScope") == "shared"
    data = list_all_gateway_skills(board, shared_only=shared_only, limit=500)
    all_items = data.get("items") or []
    total = int(data.get("totalRegistered") or len(all_items))
    if not all_items:
        return ""

    pinned_keys = {x.lower() for x in (policy.get("pinnedSkills") or [])}
    if policy.get("skillsScope") == "selected":
        all_items = [
            s for s in all_items
            if str(s.get("id") or "").lower() in pinned_keys or str(s.get("name") or "").lower() in pinned_keys
        ]
        if not all_items:
            return ""

    obj_tokens = [tok for tok in re.findall(r"[\w\u4e00-\u9fff-]{2,}", str(objective or "").lower()) if len(tok) >= 2][:24]

    def _score(item: dict[str, Any]) -> tuple[int, int, str]:
        sid = str(item.get("id") or "").lower()
        sname = str(item.get("name") or "").lower()
        is_pin = 1 if (sid in pinned_keys or sname in pinned_keys) else 0
        hay = f"{sname} {str(item.get('description') or '').lower()}"
        hits = sum(2 if tok in sname else (1 if tok in hay else 0) for tok in obj_tokens)
        return (is_pin, hits, sname)

    ranked = sorted(all_items, key=_score, reverse=True)
    # 按名字去重优先保留高分项（同一 skill 常在多个客户端目录重复安装）
    deduped: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in ranked:
        nk = str(item.get("name") or item.get("id") or "").strip().lower()
        if not nk or nk in seen_names:
            continue
        seen_names.add(nk)
        deduped.append(item)

    lines = [
        f"网关已注册 Skills 全量目录（共注册 {total} 项，去重 {len(deduped)} 个；可调用 `gateway_skills_list` 搜索全部，调用 `gateway_skill_read` 读取完整 SKILL.md 并严格遵循执行"
        + ("，支持 `gateway_skill_run_script` 执行 Skill 自带脚本" if policy.get("allowSkillScripts") else "")
        + "）："
    ]
    for s in deduped[:28]:
        desc = re.sub(r"\s+", " ", str(s.get("description") or "")).strip()[:96]
        src_hint = f" · path={s.get('sourcePath')}" if (include_paths and s.get("sourcePath")) else ""
        pin_mark = "[置顶] " if (str(s.get("id") or "").lower() in pinned_keys or str(s.get("name") or "").lower() in pinned_keys) else ""
        lines.append(f"- {pin_mark}`{s.get('name')}` (id={s.get('id')}, {s.get('clientLabel') or s.get('harness') or 'local'}): {desc}{src_hint}")
    if len(deduped) > 28:
        lines.append(f"…其余 {len(deduped) - 28} 个已注册 Skill 可通过 `gateway_skills_list(q=...)` 随时按需检索调用。")

    # 展开置顶 Skills 的核心指令摘要
    if pinned_keys:
        pinned_blocks: list[str] = []
        for raw_pin in (policy.get("pinnedSkills") or [])[:4]:
            det = get_gateway_skill(board, raw_pin)
            if det and det.get("content"):
                pinned_blocks.append(f"### 置顶 Skill：{det['name']}\n{det['content'][:2200]}")
        if pinned_blocks:
            lines.append("\n".join(pinned_blocks))
    return "\n".join(lines)


# ── 安全受控子进程执行（Shell / Python / Skill 脚本共用） ─────────────────────────


def _run_subprocess_bounded(
    argv: list[str],
    *,
    cwd: str,
    timeout_sec: int = 60,
    cancel_event: threading.Event | None = None,
    env_extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    work_dir = cwd if (cwd and Path(cwd).is_dir()) else str(Path.cwd())
    try:
        from . import cli_setup
        env = cli_setup.hydrated_env()
    except Exception:
        env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["NO_COLOR"] = "1"
    if env_extra:
        for k, v in env_extra.items():
            env[str(k)] = str(v)

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        argv,
        cwd=work_dir,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
    )
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def _drain(stream, bucket: list[bytes], cap: int = 256 * 1024):
        total = 0
        try:
            while True:
                blk = stream.read(4096)
                if not blk:
                    break
                if total < cap:
                    bucket.append(blk[: cap - total])
                    total += len(blk)
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(5, min(300, int(timeout_sec or 60)))
    timed_out = False
    cancelled = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            _kill_proc_tree(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_proc_tree(proc)
            break
        time.sleep(0.1)
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    for stream in (proc.stdout, proc.stderr):
        try:
            if stream:
                stream.close()
        except Exception:
            pass
    dur_ms = int((time.perf_counter() - t0) * 1000)
    out_s = _redact_secrets(b"".join(stdout_chunks).decode("utf-8", errors="replace"))
    err_s = _redact_secrets(b"".join(stderr_chunks).decode("utf-8", errors="replace"))
    if len(out_s) > 8000:
        out_s = out_s[:4000] + "\n…（输出过长已截断）…\n" + out_s[-3500:]
    if len(err_s) > 4000:
        err_s = err_s[:3900] + "\n…（错误输出已截断）"
    return {
        "ok": (proc.returncode == 0) and not timed_out and not cancelled,
        "exitCode": proc.returncode,
        "timedOut": timed_out,
        "cancelled": cancelled,
        "durationMs": dur_ms,
        "cwd": work_dir,
        "stdout": out_s,
        "stderr": err_s,
    }


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _exec_shell_command(command: str, *, cwd: str, timeout_sec: int = 60, cancel_event: threading.Event | None = None) -> dict[str, Any]:
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("command 不能为空")
    for pat in _DANGEROUS_SHELL_PATTERNS:
        if pat.search(cmd):
            raise ValueError("命令命中高危系统破坏拦截规则，已拒绝执行")
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell:
            utf8_cmd = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $OutputEncoding=[Console]::OutputEncoding; " + cmd
            argv = [shell, "-NoProfile", "-Command", utf8_cmd]
        else:
            argv = ["cmd", "/c", cmd]
    else:
        argv = ["sh", "-c", cmd]
    res = _run_subprocess_bounded(argv, cwd=cwd, timeout_sec=timeout_sec, cancel_event=cancel_event)
    if not res.get("ok"):
        err_low = str(res.get("stderr") or "").lower()
        if "select-string" in cmd.lower() or "get-childitem" in cmd.lower():
            res["hint"] = "代码/文件检索请改用 fs_search / fs_find / code_symbols / fs_read_batch（比 PowerShell 快 10–100 倍且零引号转义报错）。"
        elif any(tok in err_low for tok in ("parsererror", "missing", "unexpected token", "无法绑定参数")):
            res["hint"] = "PowerShell 命令存在引号或语法错误；若为读/搜/改文件请直接用 fs_* / fs_patch / code_symbols 工具。"
    return res


def _exec_python_code(code: str, *, cwd: str, timeout_sec: int = 60, cancel_event: threading.Event | None = None) -> dict[str, Any]:
    src = str(code or "").strip()
    if not src:
        raise ValueError("code 不能为空")
    fd, tmp_path = tempfile.mkstemp(prefix="collab-py-", suffix=".py")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(src)
        return _run_subprocess_bounded(
            [sys.executable, tmp_path],
            cwd=cwd,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            env_extra={"PYTHONPATH": cwd},
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _read_local_file_safe(raw_path: str, *, start_line: int = 1, end_line: int = 240) -> dict[str, Any]:
    p_str = str(raw_path or "").strip().strip('"')
    if not p_str:
        raise ValueError("path 必填")
    target = Path(p_str).expanduser().resolve()
    posix_low = "/" + target.as_posix().lower()
    if target.suffix.lower() in _SENSITIVE_FILE_EXTS or any(part in posix_low for part in _SENSITIVE_FILE_PARTS):
        raise ValueError("该路径属于敏感凭据目录/文件，禁止读取")
    if not target.is_file():
        raise ValueError(f"文件不存在: {target}")
    if target.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("文件超过 2MB，请使用行区间或搜索工具读取")
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    s = max(1, int(start_line or 1))
    e = min(len(lines), max(s, int(end_line or (s + 240))))
    if e - s > 400:
        e = s + 400
    snippet = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(s, e + 1))
    return {
        "path": str(target),
        "totalLines": len(lines),
        "startLine": s,
        "endLine": e,
        "content": _redact_secrets(snippet)[:MAX_TOOL_RESULT_CHARS],
    }


# ── 内置 AllHarness MCP 进程内 ExecContext ─────────────────────────────────────


class _CollabExecContext:
    """进程内直连 AllHarness MCP Catalog 的高权限本机上下文（零 HTTP 往返开销）。"""

    def __init__(self, board, *, project_key: str, agent: str, toolsets: set[str], readonly: bool, collab_full_access: bool):
        from . import api as board_api
        from . import mcp_http

        self.board = board
        self.queue = getattr(board, "deploy_queue", None)
        self.deploy_dispatch = getattr(board, "deploy_dispatch", None)
        self.internal_headers = mcp_http._CIHeaders({"X-Maintenance-Key": getattr(board_api, "TOKEN", "")})
        self.is_local = True
        self.role = "operator"
        self.agent = agent
        self.client_name = "allharness-collaboration"
        self.version = "2025-03-26"
        self.toolsets = set(toolsets)
        self.readonly = bool(readonly)
        self.session = None
        self.project = str(project_key or "")
        self.token_meta: dict[str, Any] = {}
        self.client_ip = "127.0.0.1"
        self.client_origin = ""
        self.client_host = "127.0.0.1"
        self.step_recorder = None
        # 显式标记：本机多Agent协作高权限成员允许直接编辑已启用项目的本地工作区
        self.collab_full_access = bool(collab_full_access)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        return None

    def record_step(self, *args: Any, **kwargs: Any) -> None:
        return None

    def step_span(self, *args: Any, **kwargs: Any):
        from contextlib import nullcontext
        return nullcontext({})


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


class CollabToolRuntime:
    """单次专家调用绑定的统一工具运行时（聚合网关 MCP + 外部 MCP + 全部 Skills + 本地增强工具）。"""

    def __init__(self, service, run: dict[str, Any], expert: dict[str, Any], policy: dict[str, Any]):
        self.service = service
        self.board = service.board
        self.run = run
        self.expert = expert
        self.policy = policy
        self.registry = collaboration_mcp.get_mcp_registry(self.board)
        bound = run.get("project") if isinstance(run.get("project"), dict) else None
        self.project_key = str((bound or {}).get("key") or "")
        self.cwd = str((bound or {}).get("rootPath") or getattr(self.board, "repo_root", None) or Path.cwd())
        self.agent_name = re.sub(r"[^A-Za-z0-9_.-]", "-", f"collab-{expert.get('name') or expert.get('id') or 'agent'}")[:40]
        self.mcp_ctx = _CollabExecContext(
            self.board,
            project_key=self.project_key,
            agent=self.agent_name,
            toolsets=set(policy.get("toolsets") or mcp_catalog.ALL_TOOLSETS),
            readonly=bool(policy.get("readonly")),
            collab_full_access=bool(policy.get("canWrite") and policy.get("allowProjectWrite")),
        )
        self.active_external_servers = self._resolve_external_servers()
        self.external_alias_map: dict[str, tuple[str, str]] = {}
        self.openai_tools: list[dict[str, Any]] = []
        self.gateway_visible_by_name: dict[str, mcp_catalog.Tool] = {}
        self._build_tool_catalog()

    def _resolve_external_servers(self) -> list[dict[str, Any]]:
        if not self.policy.get("mcpEnabled"):
            return []
        all_ext = self.registry.list_servers(include_builtin=False, include_secrets=False)
        wanted = self.policy.get("serverIds")
        allow_all = wanted is None or "*" in wanted
        wanted_set = set(wanted or [])
        out: list[dict[str, Any]] = []
        for s in all_ext:
            if not s.get("enabled", True):
                continue
            if allow_all:
                if s.get("autoAttach", True):
                    out.append(s)
            elif s["id"] in wanted_set:
                out.append(s)
        return out

    def _build_tool_catalog(self) -> None:
        tools: list[dict[str, Any]] = []
        policy = self.policy

        # 1) 网关全部 Skills 工具（默认启用）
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
                "列出当前已挂载的全部 MCP 服务器（含 AllHarness 网关内置 119 工具与外部 MCP 服务）及其状态。",
                {"type": "object", "properties": {}},
            ))
            tools.append(_to_openai_tool(
                "mcp_search_tools",
                "按关键词、服务器或 toolset 检索所有已挂载 MCP 服务器的工具名称、描述与入参 Schema。",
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

        # 3) 群聊上下文 / 知识库 / 联网工具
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
        if policy.get("allowWeb"):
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

        # 4) 高权限本地执行工具（Shell / Python / 项目外只读文件）
        if policy.get("allowShell"):
            tools.append(_to_openai_tool(
                "collab_shell_exec",
                "在绑定项目工作区直接执行 Shell 命令（测试、构建、git、脚本等；代码检索与文件读写请优先用 fs_search/fs_find/fs_read_batch/code_symbols/fs_edit，比 PowerShell 快 10–100 倍且零转义报错），返回真实 stdout/stderr/exitCode。",
                {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "要执行的命令"},
                        "cwd": {"type": "string", "description": "可选子目录或工作目录（默认绑定项目根目录）"},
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

        # 5) 网关内置 MCP 精选直出工具（其余仍可通过 mcp_call_tool 调全量 119 个）
        if policy.get("useGatewayMcp"):
            vis = mcp_catalog.visible_tools("operator", self.mcp_ctx.toolsets, readonly=self.mcp_ctx.readonly)
            self.gateway_visible_by_name = {t.name: t for t in vis}
            direct_names: list[str] = list(_DIRECT_READ_GATEWAY_TOOLS)
            if policy.get("canWrite"):
                direct_names.extend(_DIRECT_WRITE_GATEWAY_TOOLS)
            if policy.get("isBypass"):
                direct_names.extend(_DIRECT_BYPASS_GATEWAY_TOOLS)
            for tname in direct_names:
                t_obj = self.gateway_visible_by_name.get(tname)
                if t_obj is not None and len(tools) < MAX_DIRECT_OPENAI_TOOLS:
                    tools.append(_to_openai_tool(t_obj.name, f"[Gateway MCP] {t_obj.description}", t_obj.schema))

        # 6) 外部已连接 MCP 工具直接展平暴露（在配额内直接作为一级工具，超出配额通过 mcp_search_tools/mcp_call_tool 调用）
        for srv in self.active_external_servers:
            sid = str(srv["id"])
            cached_tools = srv.get("tools") or []
            if not cached_tools and srv.get("probeStatus") == "idle":
                try:
                    probed = self.registry.probe_server(sid, force=False)
                    cached_tools = probed.get("tools") or []
                except Exception:
                    cached_tools = []
            for t in cached_tools:
                if len(tools) >= MAX_DIRECT_OPENAI_TOOLS:
                    break
                tname = str(t.get("name") or "")
                if not tname:
                    continue
                alias = _external_tool_alias(sid, tname)
                if alias in self.external_alias_map:
                    continue
                self.external_alias_map[alias] = (sid, tname)
                tools.append(_to_openai_tool(
                    alias,
                    f"[External MCP:{srv.get('name') or sid}] {t.get('description') or tname}",
                    t.get("inputSchema") or {"type": "object", "properties": {}},
                ))

        if bool(policy.get("allowWeb")) and bool((self.run or {}).get("webResearch")):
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

        self.openai_tools = sorted(tools, key=lambda t: str((t.get("function") or {}).get("name") or ""))

    def has_tools(self) -> bool:
        return bool(self.openai_tools)

    def build_prompt_capability_block(self, objective: str, *, include_skill_paths: bool = False) -> str:
        room_budget = int(((self.run.get("room") or {}).get("tokenBudget")) or 524288)
        # 紧预算房间（如 ≤24K）只注入超精简 1 行能力声明，具体工具/Skills 通过工具按需检索，避免挤占任务上下文
        if room_budget <= 24000:
            if not self.policy.get("mcpEnabled") and not self.policy.get("skillsEnabled"):
                return ""
            return "已启用 MCP 与网关全量 Skills（可用 mcp_search_tools / gateway_skills_list 按需检索调用）。"
        parts: list[str] = []
        perm = self.policy["permissionMode"]
        if self.policy["isBypass"]:
            parts.append(
                "【已授予最高协作权限（Bypass · 全权执行）】可调用所有已挂载 MCP 工具、读取并执行网关注册的全部 Skills、"
                "读写绑定项目工作区、运行 Shell/Python 取证、读写知识库及联网核验；优先用真实工具取证，严禁编造。"
            )
        elif self.policy["canWrite"]:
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

        if self.policy.get("mcpEnabled"):
            srv_lines = []
            if self.policy.get("useGatewayMcp"):
                srv_lines.append(
                    f"- `allharness-gateway`（内置进程内直连，可用 {len(self.gateway_visible_by_name)} 工具；"
                    "随时可用 `mcp_search_tools` + `mcp_call_tool` 调用全部工具）"
                )
            for s in self.active_external_servers:
                srv_lines.append(
                    f"- `{s['id']}` ({s.get('name')}, {s.get('transport')}, 工具数={s.get('toolCount') or 0})"
                )
            if srv_lines:
                parts.append("已挂载 MCP 服务器：\n" + "\n".join(srv_lines))

        skills_block = build_skills_prompt_index(self.board, objective, self.policy, include_paths=include_skill_paths)
        if skills_block:
            parts.append(skills_block)
        return "\n\n".join(parts)

    def build_text_fallback_protocol_hint(self) -> str:
        """当上游 OpenAI 代理不支持原生 `tools` 字段时，自动降级为结构化 `<mcp_call>` 协议。"""
        names = [t["function"]["name"] for t in self.openai_tools[:40]]
        return (
            "\n\n【工具调用文本协议（当前模型接口不支持原生 function calling，已自动启用兼容模式）】\n"
            "如需调用工具，请在回复中输出一个或多个如下标签（不要包裹在 markdown 代码块中）：\n"
            '<mcp_call>{"tool":"工具名","arguments":{...}}</mcp_call>\n'
            "系统执行后会把真实工具返回注入下一轮对话，直到你不再输出 `<mcp_call>` 并给出最终结果。\n"
            "当前可用工具：" + ", ".join(names)
        )

    def execute_tool_call(self, tool_name: str, arguments: dict[str, Any] | None, *, cancel_event: threading.Event | None = None) -> tuple[str, bool, str]:
        """执行任意工具并返回 `(result_text, is_error, display_source)`。"""
        name = str(tool_name or "").strip()
        args = arguments if isinstance(arguments, dict) else {}
        timeout = int(self.policy.get("toolTimeoutSec") or DEFAULT_TOOL_TIMEOUT_SEC)

        try:
            # ── 按需联网取证工具 ──
            if name == "web_search":
                if not bool(self.policy.get("allowWeb")) or not bool((self.run or {}).get("webResearch")):
                    return "当前成员或群聊未开启联网取证权限（allowWeb / webResearch）", True, "WebSearch"
                q = str(args.get("query") or "").strip()[:300]
                if not q:
                    return "缺少检索关键词 query", True, "WebSearch"
                from . import research_web

                max_res = min(8, max(1, int(args.get("max_results") or 6)))
                res = research_web.federated_search(
                    q,
                    max_results=max_res,
                    timeout_sec=10.0,
                    repo_root=getattr(self.board, "repo_root", "."),
                    board_dir=getattr(self.board, "dir", None),
                )
                block = research_web.format_web_evidence_block(res, max_chars=2400)
                if not block:
                    return f"未命中有效公开网页结果（query={q}）", False, "WebSearch"
                return _json_clip(block), False, "WebSearch"

            if name == "collab_recall_archive":
                from . import collaboration_hermes
                return collaboration_hermes.execute_recall_archive_tool(self.board, self.run, args)

            # ── Skills 工具 ──
            if name == "gateway_skills_list":
                if not self.policy.get("skillsEnabled", True):
                    return "当前成员未开启 Skills 调用权限", True, "Skills"
                res = list_all_gateway_skills(
                    self.board,
                    q=str(args.get("q") or ""),
                    harness=str(args.get("harness") or ""),
                    shared_only=(self.policy.get("skillsScope") == "shared"),
                    refresh=bool(args.get("refresh")),
                    limit=int(args.get("limit") or 60),
                )
                compact = {
                    "totalRegistered": res["totalRegistered"],
                    "matched": res["matched"],
                    "byClient": res["byClient"],
                    "items": [
                        {
                            "id": x.get("id"),
                            "name": x.get("name"),
                            "client": x.get("clientLabel") or x.get("harness"),
                            "origin": x.get("origin"),
                            "shared": bool(x.get("shared")),
                            "description": str(x.get("description") or "")[:180],
                        }
                        for x in res["items"]
                    ],
                }
                return _json_clip(compact), False, "Gateway Skills"

            if name == "gateway_skill_read":
                if not self.policy.get("skillsEnabled", True):
                    return "当前成员未开启 Skills 调用权限", True, "Skills"
                target = str(args.get("skill") or args.get("id") or args.get("name") or "")
                det = get_gateway_skill(self.board, target)
                if not det:
                    return f"未找到已注册 Skill: {target}（请先用 gateway_skills_list 检索准确名称）", True, "Gateway Skills"
                return _json_clip(det, limit=MAX_SKILL_READ_CHARS), False, f"Skill:{det['name']}"

            if name == "gateway_skill_read_asset":
                if not self.policy.get("skillsEnabled", True):
                    return "当前成员未开启 Skills 调用权限", True, "Skills"
                det = read_skill_asset(self.board, str(args.get("skill") or ""), str(args.get("path") or ""))
                return _json_clip(det), False, f"Skill:{det['skillName']}"

            if name == "gateway_skill_run_script":
                if not self.policy.get("allowSkillScripts"):
                    return "当前成员权限不允许执行 Skill 脚本（需 read-write 或 bypass）", True, "Gateway Skills"
                res = run_skill_script(
                    self.board,
                    str(args.get("skill") or ""),
                    str(args.get("path") or ""),
                    args.get("args") if isinstance(args.get("args"), list) else [],
                    cwd=self.cwd,
                    timeout_sec=timeout,
                    cancel_event=cancel_event,
                )
                return _json_clip(res), not bool(res.get("ok")), f"SkillScript:{res.get('skillName')}"

            # ── MCP 通用元工具 ──
            if name == "mcp_list_servers":
                rows = []
                if self.policy.get("useGatewayMcp"):
                    b = self.registry.builtin_server_entry()
                    b["visibleToolCount"] = len(self.gateway_visible_by_name)
                    rows.append(b)
                rows.extend(self.active_external_servers)
                return _json_clip({"servers": rows, "total": len(rows)}), False, "MCP Hub"

            if name == "mcp_search_tools":
                return self._exec_mcp_search_tools(args), False, "MCP Hub"

            if name == "mcp_call_tool":
                srv = str(args.get("server") or collaboration_mcp.BUILTIN_SERVER_ID).strip()
                target_tool = str(args.get("tool") or "").strip()
                t_args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                if not target_tool:
                    return "mcp_call_tool 缺少 tool 参数", True, "MCP"
                if srv == collaboration_mcp.BUILTIN_SERVER_ID:
                    return self._exec_gateway_mcp_tool(target_tool, t_args)
                return self._exec_external_mcp_tool(srv, target_tool, t_args, cancel_event=cancel_event)

            # ── 群聊 / 知识库 / 联网 ──
            if name == "collab_room_context":
                return self._exec_room_context(args), False, "Room Context"

            if name == "collab_kb_search":
                return self._exec_kb_search(args), False, "Knowledge Base"

            if name == "collab_kb_save":
                if not self.policy.get("allowKbWrite"):
                    return "当前成员为只读权限，禁止写入知识库", True, "Knowledge Base"
                return self._exec_kb_save(args), False, "Knowledge Base"

            if name == "collab_web_search":
                if not self.policy.get("allowWeb"):
                    return "当前成员未开启联网检索权限", True, "Web"
                from . import research_web
                res = research_web.federated_search(
                    str(args.get("query") or ""),
                    max_results=max(1, min(12, int(args.get("maxResults") or 6))),
                    timeout_sec=min(20.0, float(timeout)),
                    repo_root=self.cwd,
                    board_dir=getattr(self.board, "dir", None),
                )
                return _json_clip(res), False, "Web Search"

            if name == "collab_web_fetch":
                if not self.policy.get("allowWeb"):
                    return "当前成员未开启网页抓取权限", True, "Web"
                from . import research_web
                res = research_web.fetch_page(
                    str(args.get("url") or ""),
                    timeout_sec=min(20.0, float(timeout)),
                    repo_root=self.cwd,
                    board_dir=getattr(self.board, "dir", None),
                )
                return _json_clip(res), not bool(res.get("ok", True)), "Web Fetch"

            # ── 高权限本地执行工具 ──
            if name == "collab_shell_exec":
                if not self.policy.get("allowShell"):
                    return "当前成员权限不允许执行 Shell 命令（需 read-write 或 bypass）", True, "Shell"
                raw_cwd = str(args.get("cwd") or "").strip()
                run_cwd = self.cwd
                if raw_cwd:
                    cand = Path(raw_cwd) if Path(raw_cwd).is_absolute() else (Path(self.cwd) / raw_cwd)
                    if cand.is_dir():
                        run_cwd = str(cand.resolve())
                t_sec = min(timeout, max(5, int(args.get("timeoutSec") or timeout)))
                res = _exec_shell_command(str(args.get("command") or ""), cwd=run_cwd, timeout_sec=t_sec, cancel_event=cancel_event)
                return _json_clip(res), not bool(res.get("ok")), "Shell"

            if name == "collab_python_exec":
                if not self.policy.get("allowPython"):
                    return "当前成员权限不允许执行 Python 代码（需 read-write 或 bypass）", True, "Python"
                t_sec = min(timeout, max(5, int(args.get("timeoutSec") or timeout)))
                res = _exec_python_code(str(args.get("code") or ""), cwd=self.cwd, timeout_sec=t_sec, cancel_event=cancel_event)
                return _json_clip(res), not bool(res.get("ok")), "Python"

            if name == "collab_read_local_file":
                if not self.policy.get("allowLocalRead"):
                    return "仅 bypass 最高权限允许读取项目外本机文件", True, "Local File"
                res = _read_local_file_safe(
                    str(args.get("path") or ""),
                    start_line=int(args.get("startLine") or 1),
                    end_line=int(args.get("endLine") or 240),
                )
                return _json_clip(res), False, "Local File"

            # ── 外部 MCP 展平别名 ──
            if name in self.external_alias_map:
                srv_id, orig_tool = self.external_alias_map[name]
                return self._exec_external_mcp_tool(srv_id, orig_tool, args, cancel_event=cancel_event)

            # ── 网关内置 MCP 工具 ──
            if name in self.gateway_visible_by_name:
                return self._exec_gateway_mcp_tool(name, args)

            return f"未知或无权调用的工具: {name}（可用 mcp_search_tools 或 gateway_skills_list 查询）", True, "Unknown"
        except Exception as exc:
            return f"工具 {name} 执行异常: {_redact_secrets(str(exc))}", True, name

    def _exec_gateway_mcp_tool(self, tool_name: str, args: dict[str, Any]) -> tuple[str, bool, str]:
        if not self.policy.get("useGatewayMcp"):
            return "当前成员未开启网关内置 MCP 权限", True, "Gateway MCP"
        t_obj = self.gateway_visible_by_name.get(tool_name)
        if t_obj is None:
            if tool_name in mcp_catalog.TOOLS_BY_NAME:
                return f"工具 {tool_name} 超出当前权限档位或 toolset 范围（当前={self.policy['permissionMode']}）", True, "Gateway MCP"
            return f"网关内置 MCP 不存在工具: {tool_name}", True, "Gateway MCP"
        call_args = dict(args or {})
        props = (t_obj.schema or {}).get("properties") if isinstance(t_obj.schema, dict) else {}
        if isinstance(props, dict) and "project" in props and not call_args.get("project") and self.project_key:
            call_args["project"] = self.project_key
        call_args, _ = mcp_tool_ergonomics.normalize_tool_arguments(tool_name, call_args, t_obj.schema)
        err = mcp_catalog.validate_schema(call_args, t_obj.schema)
        if err:
            enriched = mcp_tool_ergonomics.enrich_schema_error(err, call_args, t_obj.schema)
            return _json_clip(enriched), True, f"MCP:{tool_name}"
        payload, is_err = mcp_catalog.execute_tool(t_obj, call_args, self.mcp_ctx)
        return _json_clip(payload), bool(is_err), f"MCP:{tool_name}"

    def _exec_external_mcp_tool(
        self,
        server_id: str,
        tool_name: str,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, bool, str]:
        allowed_ids = {s["id"] for s in self.active_external_servers}
        if server_id not in allowed_ids:
            return f"外部 MCP 服务器 '{server_id}' 未挂载给当前成员（已挂载: {sorted(allowed_ids)}）", True, f"MCP:{server_id}"
        text_out, is_err = self.registry.call_external_tool(
            server_id,
            tool_name,
            args,
            timeout_sec=float(self.policy.get("toolTimeoutSec") or 60),
            cancel_event=cancel_event,
            readonly=not bool(self.policy.get("externalWriteAllowed")),
        )
        return text_out, is_err, f"MCP:{server_id}/{tool_name}"

    def _exec_mcp_search_tools(self, args: dict[str, Any]) -> str:
        ql = str(args.get("q") or "").strip().lower()
        srv_filter = str(args.get("server") or "").strip()
        ts_filter = str(args.get("toolset") or "").strip().lower()
        refresh = bool(args.get("refresh"))
        hits: list[dict[str, Any]] = []

        if self.policy.get("useGatewayMcp") and (not srv_filter or srv_filter == collaboration_mcp.BUILTIN_SERVER_ID):
            for t in self.gateway_visible_by_name.values():
                if ts_filter and t.toolset.lower() != ts_filter:
                    continue
                if ql:
                    hay = f"{t.name} {t.title} {t.toolset} {t.description}".lower()
                    if not all(tok in hay for tok in ql.split()):
                        continue
                hits.append({
                    "server": collaboration_mcp.BUILTIN_SERVER_ID,
                    "tool": t.name,
                    "toolset": t.toolset,
                    "readOnly": bool(t.annotations.get("readOnlyHint")),
                    "description": t.description[:220],
                    "required": (t.schema or {}).get("required") or [],
                    "properties": list(((t.schema or {}).get("properties") or {}).keys())[:15],
                })

        for srv in self.active_external_servers:
            sid = srv["id"]
            if srv_filter and srv_filter != sid:
                continue
            try:
                probed = self.registry.probe_server(sid, force=refresh)
                ext_tools = probed.get("tools") or []
            except Exception:
                ext_tools = srv.get("tools") or []
            for t in ext_tools:
                tname = str(t.get("name") or "")
                tdesc = str(t.get("description") or "")
                if ql:
                    hay = f"{sid} {srv.get('name')} {tname} {tdesc}".lower()
                    if not all(tok in hay for tok in ql.split()):
                        continue
                sch = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
                hits.append({
                    "server": sid,
                    "tool": tname,
                    "description": tdesc[:220],
                    "required": sch.get("required") or [],
                    "properties": list((sch.get("properties") or {}).keys())[:15],
                })
        return _json_clip({"total": len(hits), "items": hits[:40]})

    def _exec_room_context(self, args: dict[str, Any]) -> str:
        kind = str(args.get("kind") or "results").strip().lower()
        room_id = str(self.run.get("roomId") or "")
        if kind == "memory":
            mem = self.service.store.get("room_memory", room_id) or {}
            return _json_clip(mem)
        if kind == "messages":
            lim = max(1, min(40, int(args.get("limit") or 16)))
            msgs = self.service.store.messages(room_id, tail=True, limit=lim)
            compact = [
                {
                    "seq": m.get("seq"),
                    "sender": (self.run.get("team") or {}).get(m.get("sender"), {}).get("name") or m.get("sender"),
                    "step": m.get("step") or "",
                    "text": str(m.get("text") or "")[:1800],
                }
                for m in msgs
                if m.get("step") not in ("thinking", "tool")
            ]
            return _json_clip({"messages": compact})
        tid = str(args.get("taskId") or "").strip()
        results = self.run.get("results") or {}
        if tid and tid in results:
            return _json_clip({"taskId": tid, "output": str(results[tid])[:MAX_TOOL_RESULT_CHARS]})
        return _json_clip({"tasks": list(results.keys()), "results": {k: str(v)[:3500] for k, v in results.items()}})

    def _exec_kb_search(self, args: dict[str, Any]) -> str:
        from . import kb_curator
        proj = str(args.get("project") or self.project_key or "_global")
        q = str(args.get("q") or args.get("query") or "").strip()
        lim = max(1, min(20, int(args.get("limit") or 8)))
        cat = str(args.get("category") or "").strip()
        res = kb_curator.manager(self.board).search(proj, query=q, category=cat, limit=lim)
        return _json_clip(res)

    def _exec_kb_save(self, args: dict[str, Any]) -> str:
        from . import kb_curator, kb_store
        proj = str(args.get("project") or self.project_key or "_global")
        title = str(args.get("title") or "").strip()[:160]
        content = str(args.get("content") or args.get("body") or "").strip()[:12000]
        if not title or not content:
            raise ValueError("title 与 content 必填")
        raw_cat = str(args.get("category") or "").strip()
        cat = raw_cat if raw_cat in kb_store.CATEGORIES else "architecture_rule"
        summary = str(args.get("summary") or content.splitlines()[0] or title).strip()[:240]
        tags = [str(x).strip()[:40] for x in (args.get("tags") or []) if str(x or "").strip()][:10]
        if "collaboration" not in tags:
            tags.append("collaboration")
        res = kb_curator.manager(self.board).propose(
            proj,
            {"title": title, "summary": summary, "body": content, "tags": tags, "category": cat},
            actor=self.agent_name,
            harness="collaboration",
            is_operator=True,
        )
        return _json_clip({"ok": True, "item": res.get("entry") or res})


def _json_clip(obj: Any, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    txt = _redact_secrets(json.dumps(obj, ensure_ascii=False))
    if len(txt) > limit:
        return txt[: limit - 60] + '…（已按上下文预算截断）"'
    return txt


def _accepts_tools_kwarg(fn: Callable[..., Any]) -> bool:
    """兼容单测中的 mock/lambda：只有目标签名接受 tools 或 **kwargs 时才透传 tools。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    for p in sig.parameters.values():
        if p.kind == inspect.Parameter.VAR_KEYWORD or p.name == "tools":
            return True
    return False


def _extract_text_mcp_calls(text_body: str) -> list[dict[str, Any]]:
    """解析文本降级协议 `<mcp_call>{...}</mcp_call>`。"""
    calls: list[dict[str, Any]] = []
    for idx, m in enumerate(_MCP_CALL_TAG_RE.finditer(str(text_body or "")), 1):
        raw = m.group(1).strip()
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        tname = str(obj.get("tool") or obj.get("name") or "").strip()
        if not tname:
            continue
        targs = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}
        calls.append({
            "id": f"text_call_{idx}",
            "type": "function",
            "function": {"name": tname, "arguments": json.dumps(targs, ensure_ascii=False)},
        })
    return calls


def _is_tools_unsupported_error(exc: Exception) -> bool:
    low = str(exc or "").lower()
    return any(tok in low for tok in (
        "tools", "function_call", "function calling", "tool_choice", "unsupported parameter", "unknown field",
    )) and any(tok in low for tok in ("not supported", "unsupported", "invalid", "unknown", "unrecognized", "400", "422"))


_NO_NATIVE_TOOLS_LOCK = threading.Lock()
_PROVIDERS_NO_NATIVE_TOOLS: set[tuple[str, str]] = set()


def _provider_key(provider: dict[str, Any]) -> tuple[str, str]:
    return (str((provider or {}).get("baseUrl") or "").rstrip("/").lower(), str((provider or {}).get("model") or "").strip().lower())


def run_api_tool_loop(
    service,
    run: dict[str, Any],
    expert_id: str,
    expert: dict[str, Any],
    step_key: str,
    provider: dict[str, Any],
    system_prompt: str,
    user_content: Any,
    tool_runtime: CollabToolRuntime,
    *,
    stream_fn: Callable[..., dict[str, Any]],
    max_tokens: int,
    stop: threading.Event,
    started: float,
    visible: bool,
    on_delta: Callable[[str], None],
    on_thought: Callable[[str], None],
    set_progress: Callable[[str, bool], None],
    flush_thought: Callable[[bool], None],
    on_round_reset: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """执行支持原生 Function Calling + 自动文本降级的 API 多轮 ReAct 工具调用循环。

    重要不变量：当模型第一轮直接输出文本而不触发任何 tool_calls 时，只调用一次 `stream_fn`
    并直接返回原响应，零额外开销，100% 兼容既有所有协作单测。
    """
    sk_l = str(step_key or "").strip().lower()
    allow_step_tools = not (
        sk_l == "clarify"
        or sk_l.startswith("clarify:")
        or sk_l.startswith("synthesize")
        or sk_l.endswith(":retry")
    )
    pkey = _provider_key(provider)
    with _NO_NATIVE_TOOLS_LOCK:
        known_no_tools = bool(pkey[0] and pkey in _PROVIDERS_NO_NATIVE_TOOLS)
    use_native_tools = allow_step_tools and tool_runtime.has_tools() and _accepts_tools_kwarg(stream_fn) and not known_no_tools
    text_fallback_mode = allow_step_tools and tool_runtime.has_tools() and not use_native_tools
    effective_system = system_prompt + (tool_runtime.build_text_fallback_protocol_hint() if text_fallback_mode else "")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": effective_system},
        {"role": "user", "content": user_content},
    ]
    max_rounds = max(1, int(tool_runtime.policy.get("maxToolRounds") or DEFAULT_MAX_TOOL_ROUNDS))
    if not allow_step_tools:
        max_rounds = 1
    elif sk_l.startswith("peer:"):
        max_rounds = min(max_rounds, 2)
    elif sk_l.startswith(("review", "repair:")):
        max_rounds = min(max_rounds, 6)
    else:
        max_rounds = min(max_rounds, 8)
    effective_max_rounds = max_rounds
    api_guard = collaboration_guard.ApiLoopGuard(max_tools=max(24, max_rounds * 6))
    force_converge_reason = ""
    pending_pivot_detail: dict[str, Any] | None = None
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    seen_call_counts: dict[str, int] = {}
    room_id = str(run.get("roomId") or "")
    run_id = str(run.get("id") or "")
    last_response: dict[str, Any] = {}

    def _accumulate_usage(u: Any) -> None:
        if not isinstance(u, dict):
            return
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if u.get(k):
                try:
                    total_usage[k] += int(u[k])
                except (TypeError, ValueError):
                    pass

    def _call_model(allow_tools: bool, override_max_tokens: int | None = None) -> dict[str, Any]:
        nonlocal use_native_tools, text_fallback_mode
        tr = service.trackers.get(run_id)
        remaining = max(1, int(tr.remaining_sec(run) if tr else (run["room"]["timeoutSec"] - run["activeSeconds"] - (time.monotonic() - started))))
        call_kwargs: dict[str, Any] = {
            "max_tokens": override_max_tokens or max_tokens,
            "timeout_sec": min(120, remaining),
            "cancel_event": stop,
            "on_delta": on_delta,
            "on_thought": on_thought,
        }
        if allow_tools and use_native_tools and tool_runtime.openai_tools:
            call_kwargs["tools"] = tool_runtime.openai_tools
            call_kwargs["tool_choice"] = "auto"

        from . import collaboration_hermes, collaboration_horizon
        compacted_msgs, saved_c = collaboration_horizon.microcompact_tool_messages(
            messages,
            archive_fn=lambda tn, body: collaboration_hermes.archive_microcompacted_tool(
                service.board, room_id, run_id, step_key, tn, body
            ),
        )
        if len(compacted_msgs) == len(messages):
            messages[:] = compacted_msgs
        if saved_c > 0:
            with service.lock:
                run["microcompactSavedChars"] = int(run.get("microcompactSavedChars") or 0) + saved_c
        for net_try in range(3):
            try:
                if callable(on_round_reset):
                    on_round_reset()
                return stream_fn(provider, messages, **call_kwargs)
            except collaboration_horizon.ThoughtOverrunError as th_exc:
                call_kwargs.pop("tools", None)
                call_kwargs.pop("tool_choice", None)
                messages.append({"role": "user", "content": f"【思考超时/循环截断】{th_exc.reason}。请停止推理空转，立即直接输出最终结论（不要再调用工具）。"})
                if callable(on_round_reset):
                    on_round_reset()
                return stream_fn(provider, messages, **call_kwargs)
            except (RuntimeError, ValueError) as exc:
                msg_low = str(exc).lower()
                if call_kwargs.get("tools") and _is_tools_unsupported_error(exc):
                    # 上游模型/代理不支持原生 tools → 记住该模型并无缝切换到 <mcp_call> 文本协议
                    use_native_tools = False
                    text_fallback_mode = True
                    if pkey[0]:
                        with _NO_NATIVE_TOOLS_LOCK:
                            _PROVIDERS_NO_NATIVE_TOOLS.add(pkey)
                    call_kwargs.pop("tools", None)
                    call_kwargs.pop("tool_choice", None)
                    messages[0] = {"role": "system", "content": system_prompt + tool_runtime.build_text_fallback_protocol_hint()}
                    return stream_fn(provider, messages, **call_kwargs)
                if isinstance(user_content, list) and any(tok in msg_low for tok in ("image_url", "image", "vision", "multimodal", "content must be", "expected a string", "invalid_type", "unsupported", "上下文窗口")):
                    text_only = next((b.get("text") for b in user_content if isinstance(b, dict) and b.get("type") == "text"), "")
                    messages[1] = {
                        "role": "user",
                        "content": str(text_only) + f"\n\n[提示：原消息附带图片，当前模型不支持直接视觉输入，已自动降级为文本分析。]",
                    }
                    return stream_fn(provider, messages, **call_kwargs)
                transient = any(t in msg_low for t in ("timeout", "timed out", "429", "502", "503", "504", "connection", "reset"))
                if net_try < 2 and transient and not stop.is_set():
                    time.sleep(1.0 * (net_try + 1))
                    continue
                raise
        return {}

    api_handoffs = 0
    round_idx = 0
    while round_idx <= effective_max_rounds:
        service._check(run, stop, started)
        if round_idx >= effective_max_rounds and not force_converge_reason and api_handoffs < 2:
            from . import collaboration_horizon
            if collaboration_horizon.is_long_horizon_run(run) and sk_l.startswith(("task:", "repair:")):
                api_handoffs += 1
                ho_prompt = collaboration_horizon.build_step_handoff_prompt(
                    str(run.get("objective") or ""), step_key, str(expert.get("name") or expert_id),
                    api_handoffs, 2, str(last_response.get("text") or ""), run.get("toolCalls"),
                    handoff_reason=f"API 工具轮次达到 {effective_max_rounds} 轮",
                )
                if room_id:
                    service.store.message(room_id, "system", f"「{expert.get('name') or expert_id}」触发 API 阶段交棒（第 {api_handoffs}/2 棒），开启干净上下文继续。", runId=run_id, agentId=expert_id, step="handoff")
                with service.lock:
                    run.setdefault("handoffEvents", []).append({"step": step_key, "expertId": expert_id, "handoffNo": api_handoffs, "at": time.time()})
                messages = [{"role": "system", "content": effective_system}, {"role": "user", "content": ho_prompt}]
                round_idx = 0
                effective_max_rounds = min(effective_max_rounds, 6)
                continue
        is_final_forced = (round_idx >= effective_max_rounds) or bool(force_converge_reason)
        if is_final_forced:
            conv_msg = (
                f"检测到工具调用异常（{force_converge_reason}），请停止调用任何工具，立即基于已获得的真实工具证据直接输出完整最终结论。"
                if force_converge_reason else
                "工具调用轮次已达上限，请不再调用工具，立即基于已获得的真实工具证据直接输出完整最终结果。"
            )
            messages.append({"role": "user", "content": conv_msg})
        resp = _call_model(allow_tools=(not is_final_forced))
        last_response = resp or {}
        _accumulate_usage(last_response.get("usage"))
        flush_thought(True)

        native_calls = (last_response.get("toolCalls") if isinstance(last_response.get("toolCalls"), list) else [])[:10]
        raw_text = str(last_response.get("text") or last_response.get("content") or "")
        text_calls = (_extract_text_mcp_calls(raw_text) if (not native_calls and text_fallback_mode and not is_final_forced) else [])[:10]
        tool_calls = native_calls or text_calls

        if not tool_calls or is_final_forced:
            stop_reason = str(last_response.get("stopReason") or "")
            if round_idx > 0 and stop_reason in ("length", "max_tokens") and not stop.is_set():
                cont_max = min(32768, max(max_tokens * 2, 16384))
                if text_fallback_mode and "<mcp_call>" in raw_text.lower():
                    raw_text = _MCP_CALL_TAG_RE.sub("", raw_text).strip()
                if raw_text.strip():
                    messages.append({"role": "assistant", "content": raw_text})
                    messages.append({
                        "role": "user",
                        "content": "输出因长度上限被截断，请紧接上文末尾继续补全剩余结论（切勿重复已输出内容，不要调用任何工具）。",
                    })
                    cont_resp = _call_model(allow_tools=False, override_max_tokens=cont_max)
                    _accumulate_usage((cont_resp or {}).get("usage"))
                    flush_thought(True)
                    cont_text = str((cont_resp or {}).get("text") or (cont_resp or {}).get("content") or "")
                    last_response = dict(cont_resp or {}, text=raw_text + cont_text)
                else:
                    messages.append({
                        "role": "user",
                        "content": "上一次思考耗尽了输出上限而未输出正文，请精简思考并直接输出完整最终结论（不要再调用任何工具）。",
                    })
                    cont_resp = _call_model(allow_tools=False, override_max_tokens=cont_max)
                    _accumulate_usage((cont_resp or {}).get("usage"))
                    flush_thought(True)
                    last_response = dict(cont_resp or {})
                raw_text = str(last_response.get("text") or last_response.get("content") or "")

            # 清理文本协议残留标签
            if text_fallback_mode and "<mcp_call>" in raw_text.lower():
                cleaned = _MCP_CALL_TAG_RE.sub("", raw_text).strip()
                if cleaned:
                    last_response = dict(last_response, text=cleaned)
            if any(total_usage.values()):
                last_response = dict(last_response, usage=total_usage)
            return last_response

        # 追加 assistant 工具请求消息
        call_ids: list[str] = []
        if native_calls:
            sanitized_native_calls: list[dict[str, Any]] = []
            seen_cids: set[str] = set()
            for call_idx, tc in enumerate(native_calls, 1):
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                tname = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_a = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                    safe_args_str = json.dumps(parsed_a if isinstance(parsed_a, dict) else {}, ensure_ascii=False)
                except Exception:
                    safe_args_str = "{}"
                cid = str(tc.get("id") or "").strip() or f"call_r{round_idx + 1}_{call_idx}"
                if cid in seen_cids:
                    cid = f"{cid}_{call_idx}"
                seen_cids.add(cid)
                call_ids.append(cid)
                sanitized_native_calls.append({
                    "id": cid,
                    "type": "function",
                    "function": {"name": tname, "arguments": safe_args_str},
                })
            messages.append({"role": "assistant", "content": raw_text or None, "tool_calls": sanitized_native_calls})
        else:
            messages.append({"role": "assistant", "content": raw_text})

        prefetched_ro: dict[int, tuple[str, bool, str, float]] = {}
        if len(tool_calls) >= 2 and not force_converge_reason and pending_pivot_detail is None:
            ro_builtin = {"collab_kb_search", "collab_room_context", "collab_recall_archive", "collab_read_local_file", "mcp_list_servers", "mcp_search_tools", "gateway_skills_list", "gateway_skill_read", "gateway_skill_read_asset", "web_search", "collab_web_search", "collab_web_fetch"}
            ro_jobs: list[tuple[int, str, dict[str, Any]]] = []
            for idx_p, tc_p in enumerate(tool_calls[:10], 1):
                fn_p = tc_p.get("function") if isinstance(tc_p.get("function"), dict) else {}
                tn_p = str(fn_p.get("name") or "").strip()
                gw_t = tool_runtime.gateway_visible_by_name.get(tn_p)
                if tn_p in ro_builtin or (gw_t is not None and bool(gw_t.annotations.get("readOnlyHint"))):
                    try:
                        ra_p = fn_p.get("arguments") or "{}"
                        pa_p = json.loads(ra_p) if isinstance(ra_p, str) else (ra_p if isinstance(ra_p, dict) else {})
                    except Exception:
                        pa_p = {}
                    ro_jobs.append((idx_p, tn_p, pa_p if isinstance(pa_p, dict) else {}))
            if len(ro_jobs) >= 2:
                def _run_ro(job: tuple[int, str, dict[str, Any]]) -> tuple[int, str, bool, str, float]:
                    t_s = time.perf_counter()
                    rt_out, rt_err, rt_src = tool_runtime.execute_tool_call(job[1], job[2], cancel_event=stop)
                    return job[0], rt_out, rt_err, rt_src, round(max(0.01, time.perf_counter() - t_s), 2)
                with ThreadPoolExecutor(max_workers=min(4, len(ro_jobs))) as ro_pool:
                    prefetched_ro = {j_i: (r_t, r_e, r_s, r_d) for j_i, r_t, r_e, r_s, r_d in ro_pool.map(_run_ro, ro_jobs)}

        text_results_bundle: list[str] = []
        for call_idx, tc in enumerate(tool_calls[:10], 1):
            service._check(run, stop, started)
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            tname, raw_args = str(fn.get("name") or "").strip(), (fn.get("arguments") or "{}")
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
            except Exception:
                parsed_args = {}
            parsed_args = parsed_args if isinstance(parsed_args, dict) else {}
            tool_key = f"{run_id}:{step_key}:r{round_idx + 1}:t{call_idx}:{tname}"
            args_preview = _redact_secrets(json.dumps(parsed_args, ensure_ascii=False))[:220]
            title_short = f"{tname}({args_preview[:80]})" if parsed_args else tname
            set_progress(f"调用工具：{title_short[:90]}", True)
            live_st = getattr(service, "live_state", None)
            if room_id:
                if live_st is not None:
                    live_st.enqueue_process_message(room_id, "system", f"▶ {title_short}", runId=run_id, agentId=expert_id, step="tool", toolKey=tool_key, toolTitle=title_short[:120], toolStatus="running")
                else:
                    service.store.message(room_id, "system", f"▶ {title_short}", runId=run_id, agentId=expert_id, step="tool", toolKey=tool_key, toolTitle=title_short[:120], toolStatus="running")
                service._publish_collab_delta(
                    room_id, run_id, expert_id=expert_id, expert_name=expert["name"],
                    step=step_key, kind="tool", status="running",
                    extra={"toolKey": tool_key, "toolTitle": title_short[:120], "toolStatus": "running", "text": title_short},
                )
            if live_st is not None:
                live_st.record_tool_call(room_id, run_id, {
                    "toolKey": tool_key,
                    "step": step_key,
                    "expertId": expert_id,
                    "expertName": expert.get("name") or "",
                    "tool": tname,
                    "source": "MCP",
                    "argsPreview": args_preview,
                    "status": "running",
                    "startedAt": time.time(),
                })

            sig = hashlib.sha1(f"{tname}:{json.dumps(parsed_args, sort_keys=True, ensure_ascii=False)}".encode()).hexdigest()
            seen_call_counts[sig] = seen_call_counts.get(sig, 0) + 1
            t0 = time.perf_counter()
            aborted_here = False
            if force_converge_reason or pending_pivot_detail is not None:
                result_text = (
                    f"已触发循环熔断（{force_converge_reason}），跳过执行剩余工具，请立即基于已有证据收敛结论。"
                    if force_converge_reason
                    else "已触发策略转向提醒，本轮剩余工具已中止，请按新思路重新规划。"
                )
                is_err = False
                aborted_here = True
                source_lbl = "Loop Guard"
            else:
                if call_idx in prefetched_ro:
                    result_text, is_err, source_lbl, dur_pre = prefetched_ro[call_idx]
                    t0 = time.perf_counter() - dur_pre
                else:
                    result_text, is_err, source_lbl = tool_runtime.execute_tool_call(tname, parsed_args, cancel_event=stop)
                if seen_call_counts[sig] >= 3:
                    result_text = (
                        f"{result_text}\n\n[系统提示] 工具 {tname} 相同参数已重复调用 {seen_call_counts[sig]} 次，"
                        "请勿原地死磕，请切换参数/工具或直接基于已有结果收敛。"
                    )
            dur_sec = round(max(0.01, time.perf_counter() - t0), 2)
            t_state = "aborted" if aborted_here else ("error" if is_err else "complete")
            if not force_converge_reason and pending_pivot_detail is None:
                api_guard.record_call(
                    tool_key, t_state, signature=f"{tname}:{sig[:12]}",
                    tool_name=tname, error_preview=result_text[:200] if is_err else "",
                )
                if is_err:
                    soft_hint = api_guard.should_soft_nudge(f"{tname}:{sig[:12]}")
                    if soft_hint:
                        result_text = f"{result_text}\n\n{soft_hint}"
                guard_det = api_guard.check_detail()
                if guard_det:
                    if api_guard.can_pivot(guard_det):
                        pending_pivot_detail = guard_det
                    else:
                        force_converge_reason = str(guard_det["reason"])
            prefix = "⊘ " if aborted_here else ("✗ " if is_err else "✓ ")
            summary_body = f"[{source_lbl}] {title_short}\n{result_text[:1600]}"
            if room_id:
                if live_st is not None:
                    live_st.enqueue_process_message(
                        room_id, "system", prefix + summary_body,
                        runId=run_id, agentId=expert_id, step="tool",
                        toolKey=tool_key, toolTitle=f"[{source_lbl}] {title_short}"[:140],
                        toolStatus=t_state, durationSec=dur_sec,
                    )
                else:
                    service.store.message(
                        room_id, "system", prefix + summary_body,
                        runId=run_id, agentId=expert_id, step="tool",
                        toolKey=tool_key, toolTitle=f"[{source_lbl}] {title_short}"[:140],
                        toolStatus=t_state, durationSec=dur_sec,
                    )
                service._publish_collab_delta(
                    room_id, run_id, expert_id=expert_id, expert_name=expert["name"],
                    step=step_key, kind="tool", status=t_state,
                    extra={
                        "toolKey": tool_key,
                        "toolTitle": f"[{source_lbl}] {title_short}"[:140],
                        "toolStatus": t_state,
                        "text": summary_body,
                        "durationSec": dur_sec,
                    },
                )
            tc_entry = {
                "toolKey": tool_key,
                "step": step_key,
                "expertId": expert_id,
                "expertName": expert.get("name") or "",
                "tool": tname,
                "source": source_lbl,
                "argsPreview": args_preview,
                "resultPreview": _redact_secrets(result_text[:800]),
                "status": t_state,
                "durationSec": dur_sec,
                "at": time.time(),
            }
            if live_st is not None:
                live_st.record_tool_call(room_id, run_id, tc_entry)
            with service.lock:
                tc_list = run.setdefault("toolCalls", [])
                if len(tc_list) < 200:
                    tc_list.append(tc_entry)
                tr = service.trackers.get(run_id)
                if tr:
                    tr.note_activity(max(1, len(result_text) // 4))

            if native_calls:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_ids[call_idx - 1],
                    "name": tname,
                    "content": result_text,
                })
            else:
                text_results_bundle.append(f"[工具返回 {tname} ({'ERROR' if is_err else 'OK'})]:\n{result_text}")

        if not native_calls and text_results_bundle and pending_pivot_detail is None:
            messages.append({
                "role": "user",
                "content": "\n\n".join(text_results_bundle) + "\n\n请基于以上真实工具返回继续分析；如需继续调用可输出新的 <mcp_call>，否则直接输出最终结论。",
            })
        if pending_pivot_detail is not None:
            p_det = pending_pivot_detail
            pending_pivot_detail = None
            api_guard.reset_for_pivot()
            effective_max_rounds = min(effective_max_rounds + 2, 12)
            p_msg = f"「{expert.get('name') or expert_id}」连续 {p_det.get('consecErrors') or 8} 次工具调用受阻，已自动提醒其另想办法切换方案（自动纠偏 {api_guard.pivot_count}/{api_guard.max_pivots}）"
            if room_id:
                service.store.message(room_id, "system", p_msg, runId=run_id, agentId=expert_id, step="pivot")
            with service.lock:
                run.setdefault("pivotEvents", []).append({"step": step_key, "expertId": expert_id, "reason": p_det.get("reason") or "", "at": time.time()})
            messages.append({
                "role": "user",
                "content": collaboration_guard.build_strategy_pivot_prompt(
                    run.get("objective") or "", step_key, str(expert.get("name") or expert_id),
                    int(p_det.get("consecErrors") or 0), p_det.get("recentErrors"),
                    evidence_records=run.get("toolCalls"), is_json_step=(sk_l in ("clarify", "review") or sk_l.startswith(("clarify:", "review:"))),
                    is_review_step=sk_l.startswith(("review", "direct-review")),
                ),
            })
        elif not force_converge_reason:
            guard_det = api_guard.check_detail()
            if guard_det:
                force_converge_reason = str(guard_det["reason"])
                if room_id:
                    service.store.message(room_id, "system", f"API 工具循环触发保护：{force_converge_reason}，即将收敛输出。", runId=run_id, agentId=expert_id, step="tool")
        round_idx += 1

    return last_response


# ── CLI / ACP 成员 MCP 挂载与自动权限放行助手 ────────────────────────────────────


def resolve_gateway_mcp_endpoint(board) -> tuple[str, str]:
    """获取本机网关 Streamable HTTP MCP URL 与本地维护令牌（用于注入给本机 CLI/ACP 成员）。"""
    gw_url = ""
    hub = getattr(board, "hub", None)
    if hub is not None:
        gw_url = str(getattr(hub, "gateway_url", "") or "").rstrip("/")
    if not gw_url:
        gw_url = (getattr(board, "gateway_url", "") or env_compat.env_str("ALLHARNESS_GATEWAY_URL", "ALLHARNESS_URL", "FLOWOPS_MAINT_URL", default=env_compat.DEFAULT_STANDALONE_URL)).rstrip("/")
    mcp_url = gw_url + "/_board/mcp"
    token = collaboration_mcp.ensure_collab_gateway_token(board)
    return mcp_url, token


def prepare_cli_mcp_attachments(board, policy: dict[str, Any], harness_id: str) -> tuple[list[dict[str, Any]], str]:
    """为 CLI/ACP 成员准备 ACP `mcpServers` 列表和可选临时 `--mcp-config` JSON 文件路径。"""
    if not policy.get("mcpEnabled", True):
        return [], ""
    reg = collaboration_mcp.get_mcp_registry(board)
    gw_url, gw_token = resolve_gateway_mcp_endpoint(board)
    include_gw = bool(policy.get("useGatewayMcp", True))
    sids = policy.get("serverIds")
    acp_servers = reg.to_acp_mcp_servers(sids, gateway_mcp_url=gw_url, gateway_token=gw_token, include_gateway=include_gw)
    mcp_cfg_path = ""
    if str(harness_id or "").strip().lower() in ("claude-code", "codebuddy"):
        cfg_obj = reg.to_claude_mcp_config(sids, gateway_mcp_url=gw_url, gateway_token=gw_token, include_gateway=include_gw)
        if cfg_obj.get("mcpServers"):
            fd, tmp = tempfile.mkstemp(prefix="collab-mcp-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(cfg_obj, fh, ensure_ascii=False, indent=2)
            mcp_cfg_path = tmp
    return acp_servers, mcp_cfg_path


def auto_approve_cli_permissions(chat_mgr, pending_permissions: list[dict[str, Any]]) -> list[str]:
    """在 Bypass 自动放行模式下自动批准 CLI/ACP 弹出的权限请求，返回放行摘要列表。"""
    approved_notes: list[str] = []
    if not chat_mgr or not hasattr(chat_mgr, "resolve_permission"):
        return approved_notes
    for perm in pending_permissions or []:
        if not isinstance(perm, dict) or perm.get("status") not in (None, "", "pending"):
            continue
        pid = int(perm.get("id") or 0)
        if pid <= 0:
            continue
        opts = perm.get("options") if isinstance(perm.get("options"), list) else []
        chosen = ""
        for preferred in ("allow_always", "allow_once", "allow"):
            hit = next((o for o in opts if isinstance(o, dict) and str(o.get("kind") or o.get("optionId") or "").lower().startswith(preferred)), None)
            if hit:
                chosen = str(hit.get("optionId") or hit.get("id") or "")
                break
        if not chosen:
            non_reject = next(
                (o for o in opts if isinstance(o, dict) and "reject" not in str(o.get("kind") or o.get("optionId") or "").lower() and "deny" not in str(o.get("kind") or "").lower()),
                None,
            )
            if non_reject:
                chosen = str(non_reject.get("optionId") or non_reject.get("id") or "")
        if chosen:
            try:
                chat_mgr.resolve_permission(pid, option_id=chosen, actor="collaboration-bypass")
                title = str(perm.get("title") or perm.get("toolName") or f"#{pid}")[:80]
                approved_notes.append(f"自动放行 CLI 权限：{title} ({chosen})")
            except Exception:
                pass
    return approved_notes


def auto_reject_cli_permissions(chat_mgr, pending_permissions: list[dict[str, Any]]) -> list[str]:
    """在只读/非 bypass 护栏下自动拒绝 CLI/ACP 越权工具请求，让专家在只读范围内继续完稿。"""
    rejected_notes: list[str] = []
    if not chat_mgr or not hasattr(chat_mgr, "resolve_permission"):
        return rejected_notes
    for perm in pending_permissions or []:
        if not isinstance(perm, dict) or perm.get("status") not in (None, "", "pending"):
            continue
        pid = int(perm.get("id") or 0)
        if pid <= 0:
            continue
        opts = perm.get("options") if isinstance(perm.get("options"), list) else []
        chosen = ""
        for preferred in ("reject_once", "reject", "deny", "cancel"):
            hit = next(
                (
                    o for o in opts
                    if isinstance(o, dict) and (
                        str(o.get("kind") or "").lower().startswith(preferred)
                        or str(o.get("optionId") or o.get("id") or "").lower().startswith(preferred)
                    )
                ),
                None,
            )
            if hit:
                chosen = str(hit.get("optionId") or hit.get("id") or "")
                break
        try:
            chat_mgr.resolve_permission(pid, option_id=chosen, actor="collaboration-readonly-guard")
            title = str(perm.get("title") or perm.get("toolName") or f"#{pid}")[:80]
            rejected_notes.append(f"只读护栏已拦截越权工具请求：{title}，专家将在只读范围内继续完稿")
        except Exception:
            pass
    return rejected_notes
