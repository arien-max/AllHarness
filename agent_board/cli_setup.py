"""Resolve developer CLIs and query their model catalogs without starting a task."""

import json
import os
from pathlib import Path
import platform
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


OFFICIAL = {
    "codex": ("https://learn.chatgpt.com/docs/codex/cli", "npm", ("install", "-g", "@openai/codex@latest")),
    "claude-code": ("https://code.claude.com/docs/en/setup", "npm", ("install", "-g", "@anthropic-ai/claude-code@latest")),
    "devin": ("https://docs.devin.ai/cli", "", ()),
    "opencode": ("https://opencode.ai/docs", "npm", ("install", "-g", "@opencode/cli@latest")),
    "gemini-cli": ("https://geminicli.com/docs/get-started/installation/", "npm", ("install", "-g", "@google/gemini-cli@latest")),
    "agy": ("https://antigravity.google/docs/getting-started?tab=cli", "", ()),
    "codebuddy": ("https://www.codebuddy.ai/docs/cli/installation", "npm", ("install", "-g", "@tencent-ai/codebuddy-code@latest")),
    "aider": ("https://aider.chat/docs/install.html", "uv", ("tool", "install", "--with", "pip", "aider-chat@latest")),
    "deepseek-harness": ("https://github.com/deepseek-ai/deepseek-harness", "npm", ("install", "-g", "@deepseek-ai/dsh@latest")),
    # Z.ai 官方暂未发布 npm CLI；zcode-app-cli 是社区封装但运行官方 runtime，
    # 面板里保留这一点，避免把它误当成 Z.ai 第一方包。
    "zcode": ("https://github.com/kingsword09/zcode-cli", "npm", ("install", "-g", "zcode-app-cli@latest")),
    "minimax-code": ("https://code.minimax.io/docs/cli/quick-start", "npm", ("install", "-g", "@minimax-ai/code@latest", "--ignore-scripts=false", "--include=optional")),
    "minimax-mmx": ("https://platform.minimax.io/docs/m-plan/minimax-cli", "npm", ("install", "-g", "mmx-cli@latest")),
    "grok": ("https://docs.x.ai/build/overview", "", ()),
}

PACKAGE_SPECS = {
    "codex": {"registry": "npm", "package": "@openai/codex", "selfUpdate": ("update",)},
    "claude-code": {"registry": "npm", "package": "@anthropic-ai/claude-code", "selfUpdate": ("update",)},
    "opencode": {"registry": "npm", "package": "@opencode/cli", "selfUpdate": ("upgrade",)},
    "gemini-cli": {"registry": "npm", "package": "@google/gemini-cli"},
    "agy": {"registry": "self", "selfUpdate": ("update",)},
    "codebuddy": {"registry": "npm", "package": "@tencent-ai/codebuddy-code"},
    "aider": {"registry": "pypi", "package": "aider-chat"},
    "devin": {"registry": "self", "selfUpdate": ("update",)},
    "deepseek-harness": {"registry": "npm", "package": "@deepseek-ai/dsh"},
    "zcode": {"registry": "npm", "package": "zcode-app-cli"},
    "minimax-code": {"registry": "npm", "package": "@minimax-ai/code", "selfUpdate": ("update",)},
    "minimax-mmx": {"registry": "npm", "package": "mmx-cli"},
    "grok": {"registry": "self", "selfUpdate": ("update",)},
}

LOGIN_COMMANDS = {
    "codex": ("login",),
    "claude-code": ("auth", "login"),
    "opencode": ("auth", "login"),
    "gemini-cli": (),
    "agy": (),
    "codebuddy": ("login",),
    "zcode": ("login",),
    "minimax-code": ("login",),
    "minimax-mmx": ("auth", "login"),
    "grok": ("login", "--device-code"),
    "devin": ("auth", "login"),
}

_LOGIN_BINARY_HINTS = {
    "claude-code": "claude",
    "gemini-cli": "gemini",
    "minimax-code": "mcode",
    "minimax-mmx": "mmx",
}


def login_info(harness: str) -> dict:
    hid = str(harness or "").strip().lower()
    if hid not in LOGIN_COMMANDS:
        return {"supported": False, "args": [], "command": ""}
    args = list(LOGIN_COMMANDS[hid])
    binary_hint = _LOGIN_BINARY_HINTS.get(hid, hid)
    cmd_str = " ".join([binary_hint, *args]).strip()
    return {"supported": True, "args": args, "command": cmd_str}


def login_command(harness: str, binary: str = "") -> list[str]:
    hid = str(harness or "").strip().lower()
    if hid not in LOGIN_COMMANDS:
        return []
    exe = str(binary or "").strip()
    if not exe:
        return []
    return [exe, *LOGIN_COMMANDS[hid]]

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ID = re.compile(r"^[\w][\w./@+:#-]{0,159}$", re.ASCII)
EFFORT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_SEMVER_RE = re.compile(r"(?:^|[^0-9A-Za-z])v?(\d+(?:\.\d+){1,3}(?:-[0-9A-Za-z.-]+)?)")


def _perm(pid, label_zh, label_en, flag, risk="safe"):
    return {"id": pid, "labelZh": label_zh, "labelEn": label_en, "flag": flag, "risk": risk}


HARNESS_CAPABILITIES = {
    "codex": {
        "supportsEffort": True,
        "effortMode": "config",
        "effortFlag": "-c model_reasoning_effort=<level>",
        "defaultEfforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
        "effortHintZh": "通过 -c model_reasoning_effort=<档位> 覆盖 ~/.codex/config.toml 默认档位",
        "effortHintEn": "Passed via -c model_reasoning_effort=<level>, overriding ~/.codex/config.toml.",
        "permissions": [
            _perm("default", "默认（沿用 ~/.codex/config.toml）", "Default (~/.codex/config.toml)", "", "safe"),
            _perm("read-only", "只读沙箱 (-s read-only)", "Read-only sandbox (-s read-only)", "-s read-only", "safe"),
            _perm("workspace-write", "工作区写入 (-s workspace-write)", "Workspace write (-s workspace-write)", "-s workspace-write", "normal"),
            _perm("approve-for-me", "自动审核写入 (--approve-for-me)", "Auto review in workspace (--approve-for-me)", "--approve-for-me", "elevated"),
            _perm("danger-full-access", "完全访问沙箱 (-s danger-full-access)", "Full access sandbox (-s danger-full-access)", "-s danger-full-access", "danger"),
            _perm("bypass", "跳过审批与沙箱 (--dangerously-bypass-approvals-and-sandbox)", "Bypass approvals & sandbox (DANGEROUS)", "--dangerously-bypass-approvals-and-sandbox", "danger"),
        ],
    },
    "devin": {
        "supportsEffort": False,
        "effortMode": "variant-in-model",
        "effortFlag": "",
        "defaultEfforts": [],
        "effortHintZh": "Devin 档位内置在模型变体中（Low/Medium/High/XHigh/Max），请在上方模型列表直接选择对应档位",
        "effortHintEn": "Devin tiers are built into model variants (Low/Medium/High/XHigh/Max); pick the tier in the model list above.",
        "permissions": [
            _perm("default", "默认（沿用 Devin 配置）", "Default (Devin config)", "", "safe"),
            _perm("auto", "仅自动批准只读工具 (--permission-mode auto)", "Auto-approve read-only (--permission-mode auto)", "--permission-mode auto", "safe"),
            _perm("accept-edits", "自动批准工作区编辑 (--permission-mode accept-edits)", "Accept workspace edits (--permission-mode accept-edits)", "--permission-mode accept-edits", "normal"),
            _perm("smart", "智能判断安全操作自动执行 (--permission-mode smart)", "Smart auto-approve (--permission-mode smart)", "--permission-mode smart", "elevated"),
            _perm("dangerous", "自动批准全部工具 (--permission-mode dangerous)", "Approve all tools (--permission-mode dangerous)", "--permission-mode dangerous", "danger"),
        ],
    },
    "claude-code": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["low", "medium", "high", "xhigh", "max"],
        "effortHintZh": "通过 --effort <档位> 传入推理深度",
        "effortHintEn": "Passed via --effort <level>.",
        "permissions": [
            _perm("default", "默认（沿用 Claude Code 配置）", "Default (Claude Code config)", "", "safe"),
            _perm("plan", "只读规划 (--permission-mode plan)", "Read-only plan (--permission-mode plan)", "--permission-mode plan", "safe"),
            _perm("manual", "手动确认 (--permission-mode manual)", "Manual approval (--permission-mode manual)", "--permission-mode manual", "safe"),
            _perm("acceptEdits", "自动批准文件编辑 (--permission-mode acceptEdits)", "Accept file edits (--permission-mode acceptEdits)", "--permission-mode acceptEdits", "normal"),
            _perm("dontAsk", "免询问（仅放行已授权工具）(--permission-mode dontAsk)", "Don't ask (pre-allowed only) (--permission-mode dontAsk)", "--permission-mode dontAsk", "normal"),
            _perm("auto", "自动模式分类器 (--permission-mode auto)", "Auto classifier (--permission-mode auto)", "--permission-mode auto", "elevated"),
            _perm("bypassPermissions", "跳过全部权限检查 (--dangerously-skip-permissions)", "Bypass all permissions (--dangerously-skip-permissions)", "--dangerously-skip-permissions --permission-mode bypassPermissions", "danger"),
        ],
    },
    "opencode": {
        "supportsEffort": True,
        "effortMode": "model-variant",
        "effortFlag": "-m provider/model#<variant>",
        # ACP 会话里 effort 是独立 configOption（low/high/max/default）；
        # 一次性 exec 仍走 provider/model#<variant>。
        "defaultEfforts": ["low", "high", "max"],
        "effortHintZh": "ACP 会话内实时生效（low/high/max）；一次性执行为 provider/model#<档位>",
        "effortHintEn": "Applied live in ACP sessions (low/high/max); one-shot exec uses provider/model#<variant>.",
        "permissions": [
            _perm("default", "逐条在面板批准（ACP 权限请求）", "Approve each request in panel (ACP)", "", "safe"),
            _perm("plan", "只读规划模式（mode=plan，不写文件）", "Read-only plan mode (mode=plan)", "--agent plan", "safe"),
            _perm("auto", "自动批准未显式拒绝的权限（危险操作仍受 opencode 配置拦截）", "Auto-approve non-denied (config denies still apply)", "--auto", "elevated"),
        ],
    },
    "gemini-cli": {
        "supportsEffort": False,
        "effortMode": "model-alias",
        "effortFlag": "",
        "defaultEfforts": [],
        "effortHintZh": "Gemini CLI 通过模型别名（auto / pro / flash / flash-lite）切换能力档位",
        "effortHintEn": "Gemini CLI selects capability tiers via model aliases (auto / pro / flash / flash-lite).",
        "permissions": [
            _perm("default", "默认（沿用 Gemini CLI 配置）", "Default (Gemini CLI config)", "", "safe"),
            _perm("plan", "只读规划 (--approval-mode plan)", "Read-only plan (--approval-mode plan)", "--approval-mode plan", "safe"),
            _perm("auto_edit", "自动批准文件编辑 (--approval-mode auto_edit)", "Auto-approve edits (--approval-mode auto_edit)", "--approval-mode auto_edit", "normal"),
            _perm("sandbox-auto_edit", "沙箱 + 自动批准编辑 (--sandbox --approval-mode auto_edit)", "Sandbox + auto edits (--sandbox --approval-mode auto_edit)", "--sandbox --approval-mode auto_edit", "normal"),
            _perm("sandbox-yolo", "沙箱 + 自动批准全部工具 (--sandbox --approval-mode yolo)", "Sandbox + YOLO (--sandbox --approval-mode yolo)", "--sandbox --approval-mode yolo", "elevated"),
            _perm("yolo", "自动批准全部工具 (--approval-mode yolo)", "Approve all tools (--approval-mode yolo)", "--approval-mode yolo", "danger"),
        ],
    },
    "agy": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["low", "medium", "high", "xhigh", "max"],
        "effortHintZh": "仅对默认模型或未带档位后缀的基础模型生效；Orchestrator 与已带 (Low/Medium/High/XHigh) 后缀的模型由模型自身决定，不会透传 --effort",
        "effortHintEn": "Applies only to default or un-tiered base models; Orchestrator and tier-suffixed models omit --effort automatically.",
        "permissions": [
            _perm("default", "默认（沿用 ~/.gemini/antigravity-cli/settings.json）", "Default (~/.gemini/antigravity-cli/settings.json)", "", "safe"),
            _perm("plan", "只读规划 (--mode plan)", "Read-only plan (--mode plan)", "--mode plan", "safe"),
            _perm("accept-edits", "自动批准文件编辑 (--mode accept-edits)", "Accept workspace edits (--mode accept-edits)", "--mode accept-edits", "normal"),
            _perm("sandbox-accept-edits", "沙箱 + 自动批准编辑 (--sandbox --mode accept-edits)", "Sandbox + accept edits (--sandbox --mode accept-edits)", "--sandbox --mode accept-edits", "normal"),
            _perm("auto", "自动模式 (--mode auto)", "Auto execution mode (--mode auto)", "--mode auto", "elevated"),
            _perm("sandbox-auto", "沙箱 + 自动模式 (--sandbox --mode auto)", "Sandbox + auto mode (--sandbox --mode auto)", "--sandbox --mode auto", "elevated"),
            _perm("bypass", "跳过全部权限检查 (--dangerously-skip-permissions)", "Skip all permission checks (DANGEROUS)", "--dangerously-skip-permissions", "danger"),
        ],
    },
    "codebuddy": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["minimal", "low", "medium", "high", "xhigh", "max"],
        "effortHintZh": "通过 --effort <档位> 传入推理深度",
        "effortHintEn": "Passed via --effort <level>.",
        "permissions": [
            _perm("default", "默认（沿用 CodeBuddy 配置）", "Default (CodeBuddy config)", "", "safe"),
            _perm("plan", "只读规划 (--permission-mode plan)", "Read-only plan (--permission-mode plan)", "--permission-mode plan", "safe"),
            _perm("acceptEdits", "自动批准文件编辑 (--permission-mode acceptEdits)", "Accept file edits (--permission-mode acceptEdits)", "--permission-mode acceptEdits", "normal"),
            _perm("dontAsk", "免询问（仅放行已授权工具）(--permission-mode dontAsk)", "Don't ask for allowed tools (--permission-mode dontAsk)", "--permission-mode dontAsk", "elevated"),
            _perm("auto", "自动模式分类器 (--permission-mode auto)", "Auto classifier (--permission-mode auto)", "--permission-mode auto", "elevated"),
            _perm("bypassPermissions", "跳过全部权限检查 (--permission-mode bypassPermissions)", "Bypass all permissions (--permission-mode bypassPermissions)", "--permission-mode bypassPermissions", "danger"),
        ],
    },
    "aider": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--reasoning-effort <level>",
        "defaultEfforts": ["low", "medium", "high"],
        "effortHintZh": "通过 --reasoning-effort <档位> 传入推理档位",
        "effortHintEn": "Passed via --reasoning-effort <level>.",
        "permissions": [
            _perm("default", "默认交互确认", "Default interactive confirmation", "", "safe"),
            _perm("dry-run", "仅演练不落盘 (--dry-run)", "Dry run without edits (--dry-run)", "--dry-run", "safe"),
            _perm("yes-no-commit", "自动确认且不自动提交 (--yes --no-auto-commits)", "Auto-yes without auto-commit (--yes --no-auto-commits)", "--yes --no-auto-commits", "normal"),
            _perm("yes", "自动确认全部修改与提交 (--yes)", "Auto-confirm all (--yes)", "--yes", "elevated"),
        ],
    },
    "deepseek-harness": {
        "supportsEffort": False,
        "effortMode": "profile",
        "effortFlag": "",
        "defaultEfforts": [],
        "effortHintZh": "DeepSeek Harness (dsh) 通过 ~/.dsh/profiles 与预设切换模型与能力档位；对话默认走 ACP 常驻会话",
        "effortHintEn": "DeepSeek Harness (dsh) uses ~/.dsh/profiles; interactive chat runs over persistent ACP.",
        "permissions": [
            _perm("default", "默认（exec 显式收敛到 workspace-write；ACP 沿用会话/profile）", "Default (exec pinned to workspace-write; ACP uses session/profile)", "workspace-write", "safe"),
            _perm("plan", "只读规划（exec: DSH_PERMISSION_MODE=read-only）", "Read-only plan (exec: DSH_PERMISSION_MODE=read-only)", "read-only", "safe"),
            _perm("auto", "工作区写入（exec: DSH_PERMISSION_MODE=workspace-write）", "Workspace write (exec: DSH_PERMISSION_MODE=workspace-write)", "workspace-write", "normal"),
        ],
    },
    "zcode": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["disabled", "low", "medium", "high", "max"],
        "effortHintZh": "zcode-app-cli 的 --effort 只做本次运行覆盖；具体档位随模型变化",
        "effortHintEn": "zcode-app-cli applies --effort only to the current run; valid levels are model-specific.",
        "permissions": [
            _perm("default", "安全默认 build（无头审批会拒绝副作用）", "Safe default build (headless approvals deny side effects)", "build", "safe"),
            _perm("plan", "只读规划 (--mode plan)", "Read-only plan (--mode plan)", "plan", "safe"),
            _perm("build", "逐项确认模式 (--mode build)", "Ask-before-changes (--mode build)", "build", "safe"),
            _perm("edit", "自动编辑工作区文件 (--mode edit)", "Auto-edit workspace files (--mode edit)", "edit", "normal"),
            _perm("guarded", "自治但危险动作单次确认 (--mode guarded)", "Autonomous with one-time risky approvals (--mode guarded)", "guarded", "elevated"),
            _perm("yolo", "完全访问 (--mode yolo)", "Full access (--mode yolo)", "yolo", "danger"),
        ],
    },
    "minimax-code": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["low", "medium", "high", "max"],
        "effortHintZh": "mcode exec --effort 只覆盖本次运行；模型必须支持该档位",
        "effortHintEn": "mcode exec --effort overrides one run; the selected model must support the level.",
        "permissions": [
            _perm("default", "默认 smart（自动分类，无头不支持 ask）", "Default smart (headless does not support ask)", "smart", "safe"),
            _perm("smart", "智能审批 (--permission smart)", "Smart policy (--permission smart)", "smart", "safe"),
            _perm("off", "关闭权限模式 (--permission off)", "Disable permission mode (--permission off)", "off", "elevated"),
            _perm("full", "完全访问 (--permission full)", "Full access (--permission full)", "full", "danger"),
        ],
    },
    "minimax-mmx": {
        "supportsEffort": False,
        "effortMode": "utility",
        "effortFlag": "",
        "defaultEfforts": [],
        "effortHintZh": "mmx 是 MiniMax 多模态/搜索工具 CLI，不是编码 agent；网关中只做安装与可用性探测",
        "effortHintEn": "mmx is MiniMax's utility CLI, not a coding-agent runner; the gateway only detects and installs it.",
        "permissions": [_perm("default", "工具 CLI（不参与任务派发）", "Utility CLI (not dispatchable)", "", "safe")],
    },
    "grok": {
        "supportsEffort": True,
        "effortMode": "flag",
        "effortFlag": "--effort <level>",
        "defaultEfforts": ["low", "medium", "high", "max"],
        "effortHintZh": "Grok Build 通过 --effort / --reasoning-effort <档位> 覆盖单次运行；流式对话启用 --include-partial-messages 与 --no-auto-update",
        "effortHintEn": "Grok Build accepts --effort / --reasoning-effort <level> per run; streaming chat enables --include-partial-messages and --no-auto-update.",
        "permissions": [
            _perm("default", "默认审批 (--permission-mode default)", "Default approvals (--permission-mode default)", "default", "safe"),
            _perm("plan", "只读规划 (--permission-mode plan)", "Read-only plan (--permission-mode plan)", "plan", "safe"),
            _perm("acceptEdits", "自动接受编辑 (--permission-mode acceptEdits)", "Auto-accept edits (--permission-mode acceptEdits)", "acceptEdits", "normal"),
            _perm("auto", "自动模式 (--permission-mode auto)", "Auto mode (--permission-mode auto)", "auto", "elevated"),
            _perm("dontAsk", "不询问 (--permission-mode dontAsk)", "Do not ask (--permission-mode dontAsk)", "dontAsk", "elevated"),
            _perm("bypassPermissions", "绕过权限 (--permission-mode bypassPermissions)", "Bypass permissions (--permission-mode bypassPermissions)", "bypassPermissions", "danger"),
        ],
    },
}

_IDE_CAPABILITIES = {
    "supportsEffort": False,
    "effortMode": "handoff",
    "effortFlag": "",
    "defaultEfforts": [],
    "effortHintZh": "由 IDE / API 客户端自身控制模型档位",
    "effortHintEn": "Model tier is managed inside the IDE / API client.",
    "permissions": [
        _perm("default", "客户端默认权限", "Client default", "", "safe"),
        _perm("read-only", "只读审计 (handoff 约束)", "Read-only audit (handoff)", "Permission Boundary: read-only", "safe"),
        _perm("workspace-write", "工作区写入 (handoff 约束)", "Workspace write (handoff)", "Permission Boundary: workspace-write", "normal"),
        _perm("full-auto", "自动执行 (handoff 约束)", "Full auto (handoff)", "Permission Boundary: full-auto", "elevated"),
    ],
}


def harness_capabilities(harness_id: str, kind: str = "cli") -> dict:
    hid = str(harness_id or "").strip().lower()
    cap = HARNESS_CAPABILITIES.get(hid)
    if cap is None:
        cap = _IDE_CAPABILITIES if kind != "cli" else _IDE_CAPABILITIES
    return {
        "supportsEffort": bool(cap.get("supportsEffort")),
        "effortMode": cap.get("effortMode", "handoff"),
        "effortFlag": cap.get("effortFlag", ""),
        "defaultEfforts": list(cap.get("defaultEfforts") or []),
        "effortHintZh": cap.get("effortHintZh", ""),
        "effortHintEn": cap.get("effortHintEn", ""),
        "permissions": [dict(p) for p in (cap.get("permissions") or [])],
    }


_AGY_TIER_SUFFIX = re.compile(r"-(low|medium|high|xhigh|max)$", re.I)

_EFFORT_FALLBACK_LADDERS: dict[str, tuple[str, ...]] = {
    "ultra": ("ultra", "max", "xhigh", "high", "medium", "low"),
    "max": ("max", "xhigh", "high", "medium", "low"),
    "xhigh": ("xhigh", "high", "max", "medium", "low"),
    "high": ("high", "medium", "max", "low"),
    "medium": ("medium", "high", "low"),
    "low": ("low", "minimal", "medium"),
    "minimal": ("minimal", "low", "disabled", "off"),
    "disabled": ("disabled", "off", "minimal", "low"),
    "off": ("off", "disabled", "minimal", "low"),
    "auto": ("auto",),
}

_HARNESS_ALLOWED_EFFORTS: dict[str, tuple[str, ...]] = {
    "codebuddy": ("minimal", "low", "medium", "high", "xhigh", "max"),
    "aider": ("low", "medium", "high"),
    "zcode": ("auto", "disabled", "low", "medium", "high", "max"),
    "minimax-code": ("low", "medium", "high", "max"),
    "grok": ("low", "medium", "high", "max"),
}


def _clamp_effort(effort: str, allowed: tuple[str, ...] | list[str]) -> str:
    req = str(effort or "").strip().lower()
    if not req:
        return ""
    allowed_set = tuple(str(x).strip().lower() for x in allowed if str(x).strip())
    if req in allowed_set:
        return req
    for cand in _EFFORT_FALLBACK_LADDERS.get(req, ()):
        if cand in allowed_set:
            return cand
    return ""


def model_effort_policy(harness_id: str, model: str = "") -> dict:
    """Return whether ``--effort`` (or equivalent) is accepted for ``(harness_id, model)``."""
    hid = str(harness_id or "").strip().lower()
    mod = str(model or "").strip()
    mod_low = mod.lower()
    if hid == "agy":
        if not mod:
            return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "xhigh", "max")}
        if "orchestrator" in mod_low:
            return {"supportsEffort": False, "reason": "unsupported"}
        m = _AGY_TIER_SUFFIX.search(mod)
        if m:
            return {"supportsEffort": False, "reason": "embedded", "embeddedEffort": m.group(1).lower()}
        return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "xhigh", "max")}
    if hid == "claude-code":
        if "haiku" in mod_low:
            return {"supportsEffort": False, "reason": "unsupported"}
        if "sonnet" in mod_low:
            return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "max")}
        return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "xhigh", "max")}
    if hid == "codex":
        if "luna" in mod_low:
            return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "xhigh", "max")}
        return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "medium", "high", "xhigh", "max", "ultra")}
    if hid == "opencode":
        if "#" in mod:
            return {"supportsEffort": False, "reason": "embedded", "embeddedEffort": mod.rsplit("#", 1)[1].strip().lower()}
        return {"supportsEffort": True, "reason": "", "allowedEfforts": ("low", "high", "max")}
    if hid in _HARNESS_ALLOWED_EFFORTS:
        return {"supportsEffort": True, "reason": "", "allowedEfforts": _HARNESS_ALLOWED_EFFORTS[hid]}
    cap = HARNESS_CAPABILITIES.get(hid)
    if cap is not None and not cap.get("supportsEffort"):
        return {"supportsEffort": False, "reason": str(cap.get("effortMode") or "unsupported")}
    return {"supportsEffort": True, "reason": ""}


def normalize_effort_for_model(harness_id: str, model: str = "", effort: str = "") -> str:
    """Clamp or clear ``effort`` so only model-supported tiers reach the CLI."""
    eff = str(effort or "").strip()
    if not eff:
        return ""
    pol = model_effort_policy(harness_id, model)
    if not pol.get("supportsEffort"):
        return ""
    allowed = pol.get("allowedEfforts")
    return _clamp_effort(eff, allowed) if allowed else eff


def valid_executable(path):
    candidate = Path(os.path.expanduser(os.path.expandvars(path)))
    if not candidate.is_absolute():
        return None
    if sys.platform == "darwin" and candidate.suffix.lower() == ".app" and candidate.is_dir():
        return str(candidate)
    if not candidate.is_file():
        return None
    if os.name == "nt" and candidate.suffix.lower() not in (".exe", ".cmd", ".bat", ".com"):
        return None
    return str(candidate) if os.access(candidate, os.X_OK) else None


def _npm_rc_prefix():
    """Read custom npm global prefix from ~/.npmrc without spawning a subprocess."""
    for rc in (Path.home() / ".npmrc", Path(os.path.expandvars(r"%APPDATA%\npm\.npmrc")) if os.name == "nt" else Path("/etc/npmrc")):
        try:
            if not rc.is_file():
                continue
            for raw in rc.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if not line or line.startswith(("#", ";")):
                    continue
                if line.lower().startswith("prefix"):
                    _, _, val = line.partition("=")
                    val = val.strip().strip('"').strip("'")
                    if val:
                        return os.path.expanduser(os.path.expandvars(val))
        except OSError:
            continue
    return ""


def _iter_dotdir_bins(home: Path):
    """Discover ~/.<tool>/bin, ~/.<tool>/local, and ~/.local/share/*/bin dynamically."""
    try:
        for entry in home.iterdir():
            if not entry.is_dir() or not entry.name.startswith("."):
                continue
            for sub in ("bin", "local", "shims"):
                cand = entry / sub
                if cand.is_dir():
                    yield str(cand)
    except OSError:
        return


def _iter_win_program_dirs():
    """Discover %LOCALAPPDATA%/Programs/<App>[/bin] and %LOCALAPPDATA%/<App>/bin without hardcoding tool names."""
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    programs = Path(local_app) / "Programs"
    try:
        if programs.is_dir():
            for app_dir in programs.iterdir():
                if not app_dir.is_dir():
                    continue
                yield str(app_dir)
                bin_dir = app_dir / "bin"
                if bin_dir.is_dir():
                    yield str(bin_dir)
    except OSError:
        pass
    try:
        local_root = Path(local_app)
        if local_root.is_dir():
            for app_dir in local_root.iterdir():
                if app_dir.is_dir():
                    bin_dir = app_dir / "bin"
                    if bin_dir.is_dir():
                        yield str(bin_dir)
    except OSError:
        pass


_LOGIN_PATH_CACHE: tuple[float, list[str]] = (0.0, [])
_HYDRATED_PATH_CACHE: tuple[float, str] = (0.0, "")


def _posix_login_shell_paths() -> list[str]:
    """Recover user PATH when launched from minimal launchd/systemd GUI environments."""
    global _LOGIN_PATH_CACHE
    if os.name == "nt":
        return []
    now = time.monotonic()
    if now - _LOGIN_PATH_CACHE[0] < 300.0:
        return list(_LOGIN_PATH_CACHE[1])
    cur_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if len(cur_parts) > 4:
        _LOGIN_PATH_CACHE = (now, [])
        return []
    shell = os.environ.get("SHELL") or ("/bin/zsh" if sys.platform == "darwin" else "/bin/bash")
    found: list[str] = []
    try:
        res = subprocess.run(
            [shell, "-lic", 'printf "%s" "$PATH"'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout:
            found = [p for p in res.stdout.strip().split(os.pathsep) if p and os.path.isabs(p)]
    except Exception:
        found = []
    _LOGIN_PATH_CACHE = (now, found)
    return list(found)


def _search_dirs():
    yield from os.environ.get("PATH", "").split(os.pathsep)
    if os.name != "nt":
        yield from _posix_login_shell_paths()
    if os.name == "nt":
        import winreg

        # A long-running gateway does not see PATH changes made by installers.
        for hive, name in ((winreg.HKEY_CURRENT_USER, "Environment"),
                           (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(hive, name) as key:
                    value, _ = winreg.QueryValueEx(key, "Path")
                    yield from value.split(os.pathsep)
            except OSError:
                pass
        yield from (
            r"%APPDATA%\npm",
            r"%LOCALAPPDATA%\pnpm",
            r"%LOCALAPPDATA%\Volta\bin",
            r"%LOCALAPPDATA%\Yarn\bin",
            r"%LOCALAPPDATA%\mise\shims",
            r"%LOCALAPPDATA%\Microsoft\WindowsApps",
            r"%ProgramFiles%\nodejs",
            r"%ProgramData%\chocolatey\bin",
        )
        yield from _iter_win_program_dirs()

    npm_prefix = os.environ.get("NPM_CONFIG_PREFIX", "") or _npm_rc_prefix()
    volta_home = os.environ.get("VOLTA_HOME", "")
    pnpm_home = os.environ.get("PNPM_HOME", "")
    bun_install = os.environ.get("BUN_INSTALL", "")
    cargo_home = os.environ.get("CARGO_HOME", "")
    mise_dir = os.environ.get("MISE_DATA_DIR", "")
    asdf_dir = os.environ.get("ASDF_DATA_DIR", "")
    scoop_dir = os.environ.get("SCOOP", "")
    nvm_symlink = os.environ.get("NVM_SYMLINK", "")
    nvm_home = os.environ.get("NVM_HOME", "")
    fnm_multishell = os.environ.get("FNM_MULTISHELL_PATH", "")

    yield from (
        os.environ.get("UV_TOOL_BIN_DIR", ""),
        os.environ.get("PIPX_BIN_DIR", ""),
        npm_prefix,
        str(Path(npm_prefix) / "bin") if npm_prefix else "",
        pnpm_home,
        str(Path(volta_home) / "bin") if volta_home else "",
        str(Path(bun_install) / "bin") if bun_install else "",
        str(Path(cargo_home) / "bin") if cargo_home else "",
        str(Path(mise_dir) / "shims") if mise_dir else "",
        str(Path(asdf_dir) / "shims") if asdf_dir else "",
        str(Path(scoop_dir) / "shims") if scoop_dir else "",
        nvm_symlink,
        nvm_home,
        fnm_multishell,
        "~/.local/bin",
        "~/.npm-global/bin",
        "~/.local/share/pnpm",
        "~/.local/share/mise/shims",
        "~/.asdf/shims",
        "~/.volta/bin",
        "~/.yarn/bin",
        "~/.cargo/bin",
        "~/.bun/bin",
        "~/scoop/shims",
        "~/.nix-profile/bin",
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/home/linuxbrew/.linuxbrew/bin",
        "/opt/local/bin",
        "/snap/bin",
        "/usr/local/bin",
        "~/Library/pnpm",
        "~/Library/Application Support/JetBrains/Toolbox/scripts",
        "~/.local/share/JetBrains/Toolbox/scripts",
    )

    home = Path.home()
    yield from _iter_dotdir_bins(home)

    # Active Node version managers (nvm / fnm) when not already on PATH.
    for ver_root in (home / ".nvm" / "versions" / "node", Path(nvm_home) if nvm_home else None):
        if ver_root and ver_root.is_dir():
            try:
                for node_dir in sorted(ver_root.iterdir(), reverse=True):
                    if node_dir.is_dir():
                        bin_dir = node_dir / "bin"
                        yield str(bin_dir if bin_dir.is_dir() else node_dir)
            except OSError:
                pass
    for fnm_alias in (home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin",
                      home / "AppData" / "Roaming" / "fnm" / "aliases" / "default"):
        if fnm_alias.is_dir():
            yield str(fnm_alias)


def hydrated_env(base_env: dict[str, str] | None = None, overlay: dict[str, str] | None = None) -> dict[str, str]:
    """Return an env dict with PATH hydrated so `#!/usr/bin/env node` works under launchd/systemd."""
    global _HYDRATED_PATH_CACHE
    env = dict(base_env if base_env is not None else os.environ)
    now = time.monotonic()
    if now - _HYDRATED_PATH_CACHE[0] < 30.0 and _HYDRATED_PATH_CACHE[1]:
        full_path = _HYDRATED_PATH_CACHE[1]
    else:
        seen: list[str] = []
        seen_set: set[str] = set()
        for raw in _search_dirs():
            cleaned = str(raw or "").strip().strip('"')
            if not cleaned:
                continue
            expanded = os.path.expanduser(os.path.expandvars(cleaned))
            if os.path.isdir(expanded):
                key = expanded.lower() if os.name == "nt" else expanded
                if key not in seen_set:
                    seen_set.add(key)
                    seen.append(expanded)
        full_path = os.pathsep.join(seen)
        _HYDRATED_PATH_CACHE = (now, full_path)
    if full_path:
        cur = env.get("PATH", "")
        if cur:
            merged = [p for p in cur.split(os.pathsep) if p]
            mset = {p.lower() if os.name == "nt" else p for p in merged}
            for p in full_path.split(os.pathsep):
                k = p.lower() if os.name == "nt" else p
                if k not in mset:
                    mset.add(k)
                    merged.append(p)
            env["PATH"] = os.pathsep.join(merged)
        else:
            env["PATH"] = full_path
    if overlay:
        env.update(overlay)
    return env


def _registered_path(binary):
    if os.name != "nt":
        return None
    import winreg

    key = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{binary}.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as entry:
                path, _ = winreg.QueryValueEx(entry, "")
            if resolved := valid_executable(path.strip('"')):
                return resolved
        except OSError:
            continue
    return None


def resolve_cli(binary, hints=(), aliases=()):
    if os.path.isabs(binary):
        return valid_executable(binary)
    candidates = [binary, *(a for a in aliases if a and a != binary)]
    search_roots = []
    for directory in dict.fromkeys(_search_dirs()):
        cleaned = str(directory or "").strip().strip('"')
        if not cleaned:
            continue
        root = Path(os.path.expanduser(os.path.expandvars(cleaned)))
        if root.is_absolute():
            search_roots.append(root)
    for cand in candidates:
        names = [cand] if os.name != "nt" else [cand + ext for ext in (".exe", ".cmd", ".bat", ".com")]
        for root in search_roots:
            for name in names:
                path = valid_executable(str(root / name))
                if path:
                    return native_cli(cand, path)
    for cand in candidates:
        if reg := _registered_path(cand):
            return reg
    return next((path for hint in hints if (path := valid_executable(str(hint)))), None)


def native_cli(binary, path):
    if os.name != "nt" or Path(path).suffix.lower() not in (".cmd", ".bat"):
        return path
    root = Path(path).parent / "node_modules"
    candidates = {
        "claude": ("@anthropic-ai/claude-code/bin/claude.exe",),
        "opencode": ("@opencode/cli/bin/opencode.exe",),
        "codex": ("@openai/codex/node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe",),
    }
    for pattern in candidates.get(binary, ()):
        for exe in root.glob(pattern):
            if result := valid_executable(str(exe)):
                return result
    return path


def install_info(harness):
    if harness not in OFFICIAL:
        return {}
    docs, manager, args = OFFICIAL[harness]
    download = ""
    machine = platform.machine().lower() if os.name == "nt" and harness in ("devin", "opencode") else ""
    if machine in ("amd64", "x86_64", "arm64", "aarch64"):
        arm = machine in ("arm64", "aarch64")
        if harness == "devin":
            arch = "aarch64" if arm else "x86_64"
            download = f"https://static.devin.ai/cli/devin-updater-{arch}-pc-windows.exe"
        elif harness == "opencode":
            arch = "arm64" if arm else "x64"
            download = f"https://opencode.ai/update/api/latest/cli/opencode/opencode-windows-{arch}.zip"
    command = (manager, *args) if manager else ()
    if harness == "devin":
        if os.name == "nt":
            ps = "powershell" if resolve_cli("powershell") else ("pwsh" if resolve_cli("pwsh") else "")
            if ps:
                command = (ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           "irm https://static.devin.ai/cli/setup.ps1 | iex")
        elif resolve_cli("bash") and resolve_cli("curl"):
            command = ("bash", "-lc", "curl -fsSL https://static.devin.ai/cli/setup.sh | sh")
    elif harness == "agy":
        if os.name == "nt":
            ps = "powershell" if resolve_cli("powershell") else ("pwsh" if resolve_cli("pwsh") else "")
            if ps:
                command = (ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           "irm https://antigravity.google/cli/install.ps1 | iex")
        elif resolve_cli("bash") and resolve_cli("curl"):
            command = ("bash", "-lc", "curl -fsSL https://antigravity.google/cli/install.sh | bash")
    elif harness == "grok":
        if os.name == "nt":
            ps = "powershell" if resolve_cli("powershell") else ("pwsh" if resolve_cli("pwsh") else "")
            if ps:
                command = (ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           "irm https://x.ai/cli/install.ps1 | iex")
        elif resolve_cli("bash") and resolve_cli("curl"):
            command = ("bash", "-lc", "curl -fsSL https://x.ai/cli/install.sh | bash")
    elif harness == "aider" and manager == "uv" and not resolve_cli("uv") and resolve_cli("pip"):
        command = ("pip", "install", "-U", "aider-chat")
    can_install = bool(command and resolve_cli(command[0]))
    return {"docs": docs, "download": download, "command": list(command), "canInstall": can_install}


def _run(argv, cwd, timeout=18, request=None):
    result = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL if request is None else None,
                            input=request, capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=timeout, creationflags=_NO_WINDOW)
    if result.returncode:
        detail = (result.stderr or result.stdout or "").lower()
        if "not logged in" in detail or "auth login" in detail:
            raise PermissionError("CLI requires login")
        raise ValueError("CLI returned an error")
    return result.stdout


def _codex_models(binary, cwd):
    # Keep stdin open until model/list responds. EOF can stop App Server before it replies.
    with subprocess.Popen([binary, "app-server", "--listen", "stdio://"], cwd=cwd,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW) as proc:
        messages = queue.Queue()

        def read():
            for line in proc.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
            messages.put(None)

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + 15

        def send(method, ident=None, params=None):
            message = {"method": method}
            if ident is not None:
                message.update(id=ident, params=params)
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
            if ident is not None:
                while time.monotonic() < deadline:
                    response = messages.get(timeout=max(.01, deadline - time.monotonic()))
                    if response is None:
                        break
                    if isinstance(response, dict) and response.get("id") == ident:
                        if "result" in response:
                            return response["result"]
                        break
                raise ValueError("App Server did not return a model catalog")

        try:
            send("initialize", 1, {"clientInfo": {"name": "allharness", "version": "0.4.0"}})
            send("initialized")
            rows = []
            params = {"limit": 100}
            for ident in range(2, 7):
                result = send("model/list", ident, params)
                rows.extend(result.get("data", []))
                if not result.get("nextCursor"):
                    break
                params["cursor"] = result["nextCursor"]
            rows_out = []
            for row in rows:
                if row.get("hidden"):
                    continue
                efforts = []
                for e in (row.get("supportedReasoningEfforts") or []):
                    eid = str(e.get("reasoningEffort") or "").strip() if isinstance(e, dict) else str(e or "").strip()
                    if eid and EFFORT_ID.fullmatch(eid):
                        entry = {"id": eid, "label": eid}
                        if isinstance(e, dict) and e.get("description"):
                            entry["description"] = str(e["description"])[:120]
                        efforts.append(entry)
                meta = {}
                if efforts:
                    meta["efforts"] = efforts
                def_eff = str(row.get("defaultReasoningEffort") or "").strip()
                if def_eff and EFFORT_ID.fullmatch(def_eff):
                    meta["defaultEffort"] = def_eff
                rows_out.append((row.get("model") or row.get("id"), row.get("displayName"), meta))
            return rows_out
        finally:
            proc.stdin.close()
            if proc.poll() is None:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.terminate()


def _claude_models(binary, cwd):
    # Initialize only, without sending a user prompt or loading user hooks.
    request = {"type": "control_request", "request_id": "model-catalog",
               "request": {"subtype": "initialize"}}
    output = _run([binary, "--bare", "-p", "--input-format", "stream-json",
                   "--output-format", "stream-json", "--verbose"], cwd,
                  timeout=10, request=json.dumps(request) + "\n")
    for line in output.splitlines():
        try:
            response = json.loads(line).get("response")
        except (AttributeError, ValueError):
            continue
        if isinstance(response, dict) and response.get("request_id") == "model-catalog":
            out = []
            for m in (response.get("response") or {}).get("models", []):
                if m.get("value") == "default":
                    continue
                meta = {}
                if m.get("supportsEffort") is False:
                    meta["supportsEffort"] = False
                    meta["effortReason"] = "unsupported"
                elif m.get("supportsEffort"):
                    efforts = [{"id": str(lv).strip(), "label": str(lv).strip()}
                               for lv in (m.get("supportedEffortLevels") or [])
                               if isinstance(lv, str) and EFFORT_ID.fullmatch(lv.strip())]
                    if efforts:
                        meta["efforts"] = efforts
                out.append((m.get("value"), m.get("displayName"), meta))
            return out
    return []


def probe_models(harness, binary, cwd):
    """Return only model IDs and labels, never raw CLI output or credentials."""
    if not binary:
        return {"models": [], "modelCatalogSource": "unavailable"}
    source = "cli"
    binary = native_cli("claude" if harness == "claude-code" else harness, binary)
    try:
        if harness == "codex":
            rows = _codex_models(binary, cwd)
        elif harness == "devin":
            result = json.loads(_run([binary, "models", "list", "--format", "json"], cwd))
            rows = [(v.get("model_uid"), v.get("label")) for f in result["families"] for v in f.get("variants", [])]
        elif harness == "opencode":
            rows = [(line.strip(), None) for line in _run([binary, "models"], cwd).splitlines()
                    if "/" in line]
        elif harness == "aider":
            source = "catalog"
            output = _run([binary, "--no-git", "--no-check-update", "--list-models", "/"],
                          cwd, timeout=30)
            rows = [(line.strip()[2:].strip(), None)
                    for line in output.splitlines()
                    if line.strip().startswith("- ")]
        elif harness == "claude-code":
            try:
                rows = _claude_models(binary, cwd)
            except (OSError, ValueError, subprocess.SubprocessError):
                rows = []
            if not rows:
                source = "aliases"
                rows = [
                    ("opus", "Opus", {"efforts": [{"id": x, "label": x} for x in ("low", "medium", "high", "xhigh", "max")]}),
                    ("fable", "Fable", {"efforts": [{"id": x, "label": x} for x in ("low", "medium", "high", "xhigh", "max")]}),
                    ("sonnet", "Sonnet", {"efforts": [{"id": x, "label": x} for x in ("low", "medium", "high", "max")]}),
                    ("haiku", "Haiku", {"supportsEffort": False, "effortReason": "unsupported"}),
                ]
        elif harness == "gemini-cli":
            source, rows = "aliases", [(alias, None) for alias in ("auto", "pro", "flash", "flash-lite")]
        elif harness == "codebuddy":
            output = _run([binary, "--help"], cwd, timeout=20)
            rows = []
            match = re.search(r"Currently supported:\s*\((.*?)\)", output, re.S)
            if match:
                rows = [(item.strip(), None) for item in match.group(1).split(",") if item.strip()]
        elif harness == "agy":
            output = _run([binary, "models"], cwd, timeout=20)
            rows = []
            for line in output.splitlines():
                if "\t" not in line:
                    continue
                key, label = line.split("\t", 1)
                mid = key.strip()
                if mid:
                    pol = model_effort_policy("agy", mid)
                    meta = {}
                    if not pol.get("supportsEffort"):
                        meta["supportsEffort"] = False
                        meta["effortReason"] = pol.get("reason") or "unsupported"
                        if pol.get("embeddedEffort"):
                            meta["embeddedEffort"] = pol["embeddedEffort"]
                    rows.append((mid, label.strip() or mid, meta))
        elif harness == "grok":
            output = _run([binary, "models"], cwd, timeout=20)
            rows = []
            for line in output.splitlines():
                text = re.sub(r"^[\s•*\-]+", "", line).strip()
                if not text or text.lower().startswith(("model", "available", "current", "use ", "default model", "you are")):
                    continue
                key = re.split(r"\s{2,}|\t|\s+-\s+|\s+", text, maxsplit=1)[0].strip().strip(",;")
                label = text[len(key):].strip(" -\t()") or key
                if key and "grok" in key.lower():
                    rows.append((key, label or key))
        elif harness == "minimax-code":
            output = _run([binary, "provider", "list", "--json"], cwd, timeout=20)
            rows = []
            try:
                data = json.loads(output)
            except ValueError:
                data = None

            def walk(node, provider=""):
                if isinstance(node, dict):
                    pid = str(node.get("providerId") or node.get("providerID") or node.get("provider") or node.get("id") or provider or "").strip()
                    for item in node.get("models") if isinstance(node.get("models"), list) else []:
                        if isinstance(item, str):
                            mid, label = item, item
                        elif isinstance(item, dict):
                            mid = str(item.get("id") or item.get("model") or item.get("modelId") or item.get("name") or "").strip()
                            label = str(item.get("label") or item.get("displayName") or item.get("name") or mid).strip()
                        else:
                            continue
                        if mid:
                            rows.append((mid if "/" in mid else (f"{pid}/{mid}" if pid else mid), label or mid))
                    default_model = str(node.get("defaultModel") or node.get("defaultModelId") or "").strip()
                    if default_model:
                        rows.append((default_model if "/" in default_model else (f"{pid}/{default_model}" if pid else default_model), None))
                    for value in node.values():
                        if isinstance(value, (dict, list)):
                            walk(value, pid)
                elif isinstance(node, list):
                    for value in node:
                        walk(value, provider)

            walk(data)
            if not rows:
                rows = [("minimax/MiniMax-M3.1-Flash", "MiniMax M3.1 Flash")]
        elif harness == "zcode":
            # zcode 没有独立 models 子命令；供应商目录在共享 provider_config.json。
            # 只提取 provider/model 与展示名，绝不把 apiKey/token 等配置原文带入面板。
            source, rows = "config", []
            candidates = []
            override = os.environ.get("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE", "").strip()
            if override:
                candidates.append(Path(os.path.expanduser(os.path.expandvars(override))))
            candidates.append(Path.home() / ".zcode" / "v2" / "provider_config.json")
            data = None
            for path in candidates:
                try:
                    if path.is_file():
                        data = json.loads(path.read_text(encoding="utf-8"))
                        break
                except (OSError, ValueError):
                    continue
            cfg = data.get("config") if isinstance(data, dict) and isinstance(data.get("config"), dict) else {}
            rules = cfg.get("providerConfigRules") if isinstance(cfg.get("providerConfigRules"), dict) else {}
            model_rules = cfg.get("modelConfigRules") if isinstance(cfg.get("modelConfigRules"), dict) else {}
            provider_names: dict[str, str] = {}
            for provider in rules.get("providerRules") or []:
                if not isinstance(provider, dict) or provider.get("enabled") is False:
                    continue
                pid = str(provider.get("providerId") or "").strip()
                if not pid:
                    continue
                provider_names[pid] = str(provider.get("providerName") or pid).strip() or pid
                pcfg = provider.get("config") if isinstance(provider.get("config"), dict) else {}
                ids = []
                for key in ("modelOrder", "personalModelIds"):
                    for mid in pcfg.get(key) or []:
                        mid = str(mid).strip()
                        if mid and mid not in ids:
                            ids.append(mid)
                for mid in ids:
                    rows.append((f"{pid}/{mid}", f"{provider_names[pid]} / {mid}"))
            for section in ("providerModelRules", "manualProviderModelRules"):
                for item in model_rules.get(section) or []:
                    if not isinstance(item, dict):
                        continue
                    pid = str(item.get("providerId") or "").strip()
                    mid = str(item.get("modelId") or "").strip()
                    icfg = item.get("config") if isinstance(item.get("config"), dict) else {}
                    if pid and mid and icfg.get("enabled") is not False:
                        rows.append((f"{pid}/{mid}", f"{provider_names.get(pid, pid)} / {mid}"))
            default = cfg.get("defaultModelSelection") if isinstance(cfg.get("defaultModelSelection"), dict) else {}
            pid = str(default.get("providerId") or "").strip()
            mid = str(default.get("modelId") or "").strip()
            if pid and mid:
                rows.insert(0, (f"{pid}/{mid}", f"{provider_names.get(pid, pid)} / {mid} (default)"))
        else:
            rows = []
    except PermissionError:
        return {"models": [], "modelCatalogSource": "authRequired"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, queue.Empty, subprocess.SubprocessError):
        return {"models": [], "modelCatalogSource": "probeFailed"}
    options = {}
    for item in rows:
        if len(item) >= 3:
            key, label, meta = item[0], item[1], item[2] or {}
        else:
            key, label, meta = item[0], item[1], {}
        if isinstance(key, str) and _ID.fullmatch(key):
            entry = {"id": key, "label": str(label or key)[:120]}
            if meta.get("efforts"):
                entry["efforts"] = meta["efforts"]
            if meta.get("defaultEffort"):
                entry["defaultEffort"] = meta["defaultEffort"]
            if meta.get("supportsEffort") is False:
                entry["supportsEffort"] = False
            if meta.get("effortReason"):
                entry["effortReason"] = str(meta["effortReason"])
            if meta.get("embeddedEffort"):
                entry["embeddedEffort"] = str(meta["embeddedEffort"])
            options.setdefault(key, entry)
    return {"models": list(options.values()), "modelCatalogSource": source if options else "empty"}


def _vscode_state_models(db_paths):
    rows = []
    for db_path in db_paths:
        if not db_path.is_file():
            continue
        try:
            conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, timeout=0.4)
            try:
                items = conn.execute(
                    "SELECT key, value FROM ItemTable WHERE lower(key) LIKE '%model%' LIMIT 160"
                ).fetchall()
            finally:
                conn.close()
        except Exception:
            continue
        for key, value in items:
            lk = str(key or "").lower()
            if "trust" in lk or "badge" in lk or "seen" in lk:
                continue
            text = str(value or "").strip()
            if text.startswith(("{", "[")):
                try:
                    obj = json.loads(text)
                except ValueError:
                    continue
                stack = [obj]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        for k, v in cur.items():
                            if "key" in str(k).lower() or "token" in str(k).lower():
                                continue
                            stack.append(v)
                    elif isinstance(cur, list):
                        stack.extend(cur[:40])
                    elif isinstance(cur, str):
                        cand = cur.split("_-_", 1)[1].strip() if "_-_" in cur else cur.strip()
                        if _ID.fullmatch(cand) and not cand.startswith(("http", "file")):
                            rows.append((cand, None))
            elif _ID.fullmatch(text):
                rows.append((text, None))
    return rows


def probe_ide_models(harness, spec=None, identity_mod=None):
    """Discover real local models for IDE and API harnesses without starting a task."""
    from . import platform_compat

    spec = spec or {}
    home = Path.home()
    cfg_dirs = platform_compat.user_config_dirs(home)
    rows = []
    source = "ide"
    detected = ""
    if identity_mod is not None:
        probe = identity_mod.detect_model(harness, refresh=True)
        detected = str(probe.get("model") or "").strip()
        if detected:
            rows.append((detected, None))

    if harness == "antigravity":
        enum_map = getattr(identity_mod, "ANTIGRAVITY_MODEL_ENUM", {}) if identity_mod is not None else {}
        for _, name in enum_map.items():
            rows.append((name, None))
        source = "state" if rows else "empty"
    elif harness in ("trae", "cursor", "windsurf"):
        folder = {"trae": "Trae", "cursor": "Cursor", "windsurf": "Windsurf"}[harness]
        cands = [d / folder / "User" / "globalStorage" / "state.vscdb" for d in cfg_dirs]
        cands.append(home / f".{harness}" / "User" / "globalStorage" / "state.vscdb")
        rows.extend(_vscode_state_models(cands))
    elif harness in ("workbuddy", "codebuddy"):
        db_path = home / f".{harness}" / "workbuddy.db"
        if db_path.is_file():
            try:
                conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, timeout=0.4)
                try:
                    for (m,) in conn.execute(
                        "SELECT DISTINCT model FROM sessions WHERE model IS NOT NULL AND model != '' "
                        "ORDER BY updated_at DESC LIMIT 50"
                    ).fetchall():
                        rows.append((str(m).strip(), None))
                finally:
                    conn.close()
                source = "session"
            except Exception:
                pass
    elif harness == "idea":
        for jb_root in [d / "JetBrains" for d in cfg_dirs]:
            if not jb_root.is_dir():
                continue
            try:
                dirs = sorted((p for p in jb_root.iterdir() if p.is_dir() and "idea" in p.name.lower()),
                              key=lambda p: p.stat().st_mtime, reverse=True)
            except OSError:
                dirs = []
            for ide_dir in dirs[:3]:
                opts = ide_dir / "options"
                if not opts.is_dir():
                    continue
                for fname in ("ai.assistant.xml", "llm.xml", "junie.xml"):
                    fpath = opts / fname
                    if not fpath.is_file():
                        continue
                    try:
                        text = fpath.read_text(encoding="utf-8", errors="replace")[:120_000]
                    except OSError:
                        continue
                    for m in re.findall(r'(?:modelName|selectedModel|defaultModel|model)["\']?\s*(?:value=|:|=)\s*["\']([^"\']+)["\']', text):
                        rows.append((m.strip(), None))
    elif harness in ("deepseek-harness", "mimo-harness"):
        source = "config"
        default_m = str(spec.get("defaultModel") or "").strip()
        if default_m:
            rows.append((default_m, None))
        if harness == "deepseek-harness":
            dsh_home = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
            for cfg_dir in (dsh_home / "llm-deepseek", dsh_home / "profiles"):
                if not cfg_dir.is_dir():
                    continue
                try:
                    for p in list(cfg_dir.rglob("*"))[:40]:
                        if p.is_file() and p.suffix.lower() in (".json", ".yaml", ".yml") and p.stat().st_size <= 128_000:
                            text = p.read_text(encoding="utf-8", errors="replace")
                            for m in re.findall(r"\b(deepseek-[a-z0-9][a-z0-9._-]{1,64})\b", text, re.IGNORECASE):
                                rows.append((m, None))
                except OSError:
                    continue

    options = {}
    for key, label in rows:
        if isinstance(key, str) and _ID.fullmatch(key):
            options.setdefault(key, {"id": key, "label": str(label or key)[:120]})
    return {
        "models": list(options.values()),
        "modelCatalogSource": source if options else "empty",
        "detectedModel": detected,
    }


def probe_version(harness, binary, cwd):
    try:
        output = _run([binary, "version" if harness == "devin" else "--version"], cwd, timeout=5)
        return next((line.strip()[:120] for line in output.splitlines() if line.strip()), "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def extract_version(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    m = _SEMVER_RE.search(raw)
    return m.group(1) if m else ""


def _version_key(ver: str) -> tuple:
    base, _, pre = str(ver or "").lstrip("v").partition("-")
    nums = tuple(int(x) for x in base.split(".") if x.isdigit())
    # Release version sorts higher than pre-release of same numeric tuple.
    return (nums, 1 if not pre else 0, pre)


def compare_versions(current: str, latest: str) -> int:
    c_ver = extract_version(current) or str(current or "").strip()
    l_ver = extract_version(latest) or str(latest or "").strip()
    if not c_ver or not l_ver:
        return 0
    kc, kl = _version_key(c_ver), _version_key(l_ver)
    return -1 if kc < kl else (1 if kc > kl else 0)


def _fetch_json_with_fallback(urls: list[str], timeout: float = 5.0) -> dict | None:
    """Try direct URLs (official -> CN mirror), then fallback to detected local proxy."""
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "allharness/0.4"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except (OSError, ValueError, urllib.error.URLError):
            continue
    proxy = detect_local_proxy()
    if proxy:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        for url in urls[:1]:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "allharness/0.4"})
                with opener.open(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", "replace"))
            except (OSError, ValueError, urllib.error.URLError):
                continue
    return None


def detect_local_proxy() -> str:
    """Detect active local HTTP/HTTPS proxy from env, OS system settings (Win/macOS/Linux), or common ports."""
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        v = str(os.environ.get(k) or "").strip()
        if v:
            return v if "://" in v else f"http://{v}"
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                if int(enabled or 0) == 1 and str(server or "").strip():
                    raw = str(server).strip()
                    for part in raw.split(";"):
                        if "=" in part:
                            proto, addr = part.split("=", 1)
                            if proto.strip().lower() in ("https", "http"):
                                return addr.strip() if "://" in addr else f"http://{addr.strip()}"
                    return raw if "://" in raw else f"http://{raw}"
        except OSError:
            pass
    elif sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["scutil", "--proxy"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2.0, creationflags=_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout:
                kv: dict[str, str] = {}
                for ln in res.stdout.splitlines():
                    if ":" in ln:
                        k, _, val = ln.partition(":")
                        kv[k.strip()] = val.strip()
                for prefix in ("HTTPS", "HTTP"):
                    if kv.get(f"{prefix}Enable") == "1" and kv.get(f"{prefix}Proxy") and kv.get(f"{prefix}Port"):
                        return f"http://{kv[f'{prefix}Proxy']}:{kv[f'{prefix}Port']}"
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            res = subprocess.run(
                ["gsettings", "get", "org.gnome.system.proxy", "mode"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, creationflags=_NO_WINDOW,
            )
            if res.returncode == 0 and "manual" in (res.stdout or ""):
                hp = subprocess.run(
                    ["gsettings", "get", "org.gnome.system.proxy.http", "host"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, creationflags=_NO_WINDOW,
                )
                pp = subprocess.run(
                    ["gsettings", "get", "org.gnome.system.proxy.http", "port"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, creationflags=_NO_WINDOW,
                )
                host_v = (hp.stdout or "").strip().strip("'\"")
                port_v = (pp.stdout or "").strip()
                if host_v and port_v.isdigit() and int(port_v) > 0:
                    return f"http://{host_v}:{port_v}"
        except Exception:
            pass
    import socket
    for port in (7890, 7897, 10809, 1087, 33210):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.12):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return ""


def build_install_attempts(argv: list[str]) -> list[tuple[str, list[str], dict[str, str]]]:
    """Build 3-stage install/update attempts: 1) official direct, 2) CN mirror, 3) local proxy."""
    if not argv:
        return []
    exe_name = Path(str(argv[0])).name.lower()
    is_npm = exe_name in ("npm", "npm.cmd", "npm.exe") or (
        exe_name in ("cmd", "cmd.exe") and len(argv) > 2 and Path(str(argv[2])).name.lower().startswith("npm")
    )
    is_pip = exe_name in ("pip", "pip.exe", "pip3", "pip3.exe")
    is_uv = exe_name in ("uv", "uv.exe")
    is_ps = exe_name in ("powershell", "powershell.exe", "pwsh", "pwsh.exe")

    attempts: list[tuple[str, list[str], dict[str, str]]] = []
    # Stage 1: Official direct (strip proxy env so it genuinely tests direct first)
    direct_cmd = [*argv, "--fetch-retries=1", "--fetch-timeout=15000"] if is_npm else list(argv)
    attempts.append(("官方直连", direct_cmd, {"HTTP_PROXY": "", "HTTPS_PROXY": "", "http_proxy": "", "https_proxy": ""}))

    # Stage 2: Domestic high-speed official mirror
    if is_npm:
        attempts.append(("国内镜像 (npmmirror)", [*argv, "--registry=https://registry.npmmirror.com", "--fetch-retries=1", "--fetch-timeout=20000"], {"HTTP_PROXY": "", "HTTPS_PROXY": ""}))
    elif is_pip:
        attempts.append(("国内镜像 (清华 PyPI)", [*argv, "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"], {"HTTP_PROXY": "", "HTTPS_PROXY": ""}))
    elif is_uv:
        attempts.append(("国内镜像 (清华 PyPI)", [*argv, "--default-index", "https://pypi.tuna.tsinghua.edu.cn/simple"], {"HTTP_PROXY": "", "HTTPS_PROXY": ""}))

    # Stage 3: Local proxy fallback
    proxy = detect_local_proxy()
    if proxy:
        proxy_env = {
            "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy,
            "http_proxy": proxy, "https_proxy": proxy, "all_proxy": proxy,
        }
        if is_npm:
            proxy_cmd = [*argv, f"--proxy={proxy}", f"--https-proxy={proxy}", "--fetch-retries=1", "--fetch-timeout=20000"]
        elif is_ps and len(argv) >= 3 and "-Command" in argv:
            idx = argv.index("-Command")
            proxy_cmd = list(argv)
            if idx + 1 < len(proxy_cmd):
                proxy_cmd[idx + 1] = f"$env:HTTP_PROXY='{proxy}';$env:HTTPS_PROXY='{proxy}';" + proxy_cmd[idx + 1]
        else:
            proxy_cmd = list(argv)
        attempts.append((f"本机代理 ({proxy})", proxy_cmd, proxy_env))

    return attempts


def _fetch_latest_version(harness: str, cwd=".") -> tuple[str, str]:
    spec = PACKAGE_SPECS.get(harness)
    if not spec:
        return "", "unsupported"
    reg = spec.get("registry")
    pkg = spec.get("package") or ""
    if reg == "self":
        return "", "self_managed"
    if reg == "npm":
        data = _fetch_json_with_fallback([
            f"https://registry.npmjs.org/{pkg}/latest",
            f"https://registry.npmmirror.com/{pkg}/latest",
        ], timeout=5.0)
        if isinstance(data, dict):
            ver = str(data.get("version") or "").strip()
            if ver:
                return ver, ""
        npm = resolve_cli("npm")
        if npm:
            try:
                out = _run([npm, "view", pkg, "version"], cwd, timeout=10).strip()
                ver = extract_version(out) or out
                if ver:
                    return ver, ""
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        return "", "npm registry unreachable"
    if reg == "pypi":
        data = _fetch_json_with_fallback([
            f"https://pypi.org/pypi/{pkg}/json",
            f"https://pypi.tuna.tsinghua.edu.cn/pypi/{pkg}/json",
        ], timeout=5.0)
        if isinstance(data, dict):
            ver = str((data.get("info") or {}).get("version") or "").strip()
            if ver:
                return ver, ""
        return "", "PyPI unreachable"
    return "", "unsupported"


def update_command(harness: str, binary: str = "") -> list[str]:
    spec = PACKAGE_SPECS.get(harness)
    if not spec:
        return []
    reg = spec.get("registry")
    pkg = spec.get("package") or ""
    self_up = spec.get("selfUpdate") or ()
    if reg == "npm":
        npm = resolve_cli("npm")
        is_npm_install = "node_modules" in str(binary or "").lower()
        if npm and (is_npm_install or not self_up or not binary):
            return [npm, "install", "-g", f"{pkg}@latest"]
        if binary and self_up:
            return [binary, *self_up]
        return []
    if reg == "pypi":
        uv = resolve_cli("uv")
        if uv:
            return [uv, "tool", "upgrade", pkg]
        pip = resolve_cli("pip")
        if pip:
            return [pip, "install", "-U", pkg]
        return []
    if reg == "self":
        if binary and self_up:
            return [binary, *self_up]
        return []
    return []


def check_update(harness: str, binary: str, cwd=".") -> dict:
    checked_at = time.strftime("%Y-%m-%d %H:%M:%S")
    installed = bool(binary)
    installed_raw = probe_version(harness, binary, cwd) if installed else ""
    installed_ver = extract_version(installed_raw)
    info = install_info(harness)
    up_cmd = update_command(harness, binary) if installed else []
    latest_ver, err = _fetch_latest_version(harness, cwd)

    if not installed:
        status = "not_installed"
        msg = f"未安装（最新 {latest_ver}）" if latest_ver else (err or "未安装")
    elif err == "self_managed":
        status = "self_managed"
        msg = f"当前 {installed_ver or installed_raw or '未知'} · 使用内置更新器"
    elif err:
        status = "check_failed"
        msg = err
    elif not installed_ver:
        status = "check_failed"
        msg = "未能解析本地版本号"
    elif compare_versions(installed_ver, latest_ver) < 0:
        status = "update_available"
        msg = f"可更新：{installed_ver} → {latest_ver}"
    else:
        status = "up_to_date"
        msg = f"已是最新 {installed_ver}"

    return {
        "harness": harness,
        "installed": installed,
        "installedVersion": installed_ver,
        "installedRaw": installed_raw,
        "latestVersion": latest_ver,
        "status": status,
        "canUpdate": bool(installed and up_cmd),
        "canInstall": bool(info.get("canInstall")),
        "updateCommand": " ".join(up_cmd),
        "checkedAt": checked_at,
        "message": msg,
    }
