"""Permission, confirmation, and audit gate for General-Purpose Host Control (`host` toolset)."""
from __future__ import annotations

import re
from typing import Any

from . import mcp_audit, mcp_settings

_CATASTROPHIC_SHELL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("磁盘格式化操作", re.compile(r"(?:^|[;&|\s])(?:format(?:\.com)?\s+[a-z]:|Format-Volume\b)", re.IGNORECASE)),
    ("磁盘分区/清空操作", re.compile(r"(?:^|[;&|\s])(?:diskpart(?:\.exe)?|Clear-Disk|Initialize-Disk|Remove-Partition)(?:\s|$)", re.IGNORECASE)),
    ("系统引导配置 bcdedit", re.compile(r"(?:^|[;&|\s])bcdedit(?:\.exe)?(?:\s|$)", re.IGNORECASE)),
    ("系统关机/重启命令", re.compile(r"(?:^|[;&|\s])(?:shutdown(?:\.exe)?\s+/(?:s|r|p)|Stop-Computer|Restart-Computer)\b", re.IGNORECASE)),
    ("根目录或系统目录递归强删", re.compile(r"(?:rm\s+-rf\s+/[*\s]|rd\s+/s\s+/q\s+[a-z]:\\(?:$|\s|windows\b)|Remove-Item\b[^\r\n]*\b[a-z]:\\(?:\s|$|windows\b))", re.IGNORECASE)),
    ("PowerShell 编码载荷 (-EncodedCommand)", re.compile(r"(?:^|\s)-(?:e|en|enc|enco|encodedcommand)\s+[A-Za-z0-9+/=]{16,}", re.IGNORECASE)),
    ("卷影副本清空", re.compile(r"vssadmin\s+delete\s+shadows", re.IGNORECASE)),
)


def parse_bool(val: Any, default: bool = False) -> bool:
    """Strictly parse bool/int/string values so 'false'/'0' never coerce to True."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def is_catastrophic_shell(cmd: str) -> str:
    """Return reason string if a shell command matches irreversible host-destructive patterns."""
    text = str(cmd or "").strip()
    if not text:
        return ""
    for reason, pat in _CATASTROPHIC_SHELL_PATTERNS:
        if pat.search(text):
            return reason
    return ""


def check_host_control(
    ctx: Any,
    *,
    tool: str = "",
    action: str = "",
    require_confirm: bool = False,
    confirm: bool = False,
    confirm_reason: str = "",
) -> str | None:
    """Enforce fail-closed host-control permissions and optional confirm=true guard."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return "board 上下文未初始化，拒绝执行通用控机操作"

    cfg = mcp_settings.get_store(board).get()
    if not cfg.get("allowHostControl", False):
        return (
            "安全策略拦截：通用远程控机开关 (allowHostControl) 默认关闭。"
            "请在本机 Cockpit -> MCP 服务 -> 安全开关中开启「允许通用远程控机 (allowHostControl)」后再试。"
        )

    role = str(getattr(ctx, "role", "viewer") or "viewer")
    if role != "operator" or bool(getattr(ctx, "readonly", False)):
        return "权限不足：通用控机工具 (host_*) 仅限非只读 operator 会话使用"

    token_meta = getattr(ctx, "token_meta", None) or {}
    is_local = bool(getattr(ctx, "is_local", False))
    if not is_local:
        if not cfg.get("allowRemote", False) or not cfg.get("allowRemoteWrite", False):
            return "安全策略拦截：远程控机需在 Cockpit 同时开启 allowRemote、allowRemoteWrite 与 allowHostControl"
        if not token_meta or not bool(token_meta.get("allowRemote", False)):
            return "令牌权限不足：远程控机必须使用已开启 allowRemote 的访问密钥"
        if not bool(token_meta.get("allowHostControl", False)):
            return (
                "令牌权限不足：当前 MCP 访问密钥未开启「全机控制 (allowHostControl)」。"
                "请在本机 Cockpit -> MCP 服务 -> 访问密钥中编辑该密钥并勾选「全机控制」。"
            )
    elif token_meta and not bool(token_meta.get("allowHostControl", False)):
        return (
            "令牌权限不足：当前 MCP 访问密钥未开启「全机控制 (allowHostControl)」。"
            "请在本机 Cockpit -> MCP 服务 -> 访问密钥中编辑该密钥并勾选「全机控制」。"
        )

    if require_confirm and not confirm:
        why = confirm_reason or f"{tool or 'host'}({action or 'op'})"
        return f"高危不可逆操作拦截：{why}。如确认执行，请显式传入 confirm=true"

    return None


def record_host_audit(
    ctx: Any,
    tool: str,
    action: str,
    target: str,
    ok: bool,
    detail: str,
    *,
    duration_ms: float = 0.0,
    req_bytes: int = 0,
    resp_bytes: int = 0,
) -> None:
    """Persist host-control operation to mcp-logs.db for telemetry & auditability."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return
    try:
        mcp_audit.get_store(board).record_operation({
            "category": "host",
            "toolset": "host",
            "tool": tool,
            "action": action,
            "project": "",
            "path": str(target or "")[:300],
            "actor": str(getattr(ctx, "agent", "") or getattr(ctx, "client_name", "") or "host"),
            "isLocal": bool(getattr(ctx, "is_local", False)),
            "role": str(getattr(ctx, "role", "operator") or "operator"),
            "ok": bool(ok),
            "durationMs": round(float(duration_ms), 2),
            "reqBytes": int(req_bytes),
            "respBytes": int(resp_bytes),
            "detail": str(detail or "")[:500],
        })
    except Exception as exc:
        import sys
        try:
            sys.stderr.write(f"[mcp_host_auth] audit write failed ({tool}/{action}): {exc}\n")
        except Exception:
            pass
