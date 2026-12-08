"""DeepSeek Harness (DSH) 融合长程内核：全链路防过度思考、Step 级无缝交棒、Microcompact 与 Ralph 确定性验证。"""
from __future__ import annotations

import ast
from collections import Counter, deque
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from . import env_compat
from .session_discovery import _redact_secrets

_LOG = logging.getLogger(__name__)


def _read_env_with_legacy(canonical: str, legacy: str = "") -> tuple[str, str]:
    raw = os.environ.get(canonical)
    if raw is not None and str(raw).strip():
        return canonical, str(raw).strip()
    if legacy:
        lraw = os.environ.get(legacy)
        if lraw is not None and str(lraw).strip():
            env_compat.record_legacy_env(legacy)
            return legacy, str(lraw).strip()
    return canonical, ""


def _env_int(name: str, default: int, lo: int, hi: int, *, legacy: str = "") -> int:
    used_key, raw = _read_env_with_legacy(name, legacy)
    if not raw:
        return max(lo, min(hi, default))
    try:
        val = int(raw)
    except (TypeError, ValueError):
        _LOG.warning("环境变量 %s=%r 非法，回落默认值 %s", used_key, raw, default)
        return max(lo, min(hi, default))
    return max(lo, min(hi, val))


def _env_float(name: str, default: float, lo: float, hi: float, *, legacy: str = "") -> float:
    used_key, raw = _read_env_with_legacy(name, legacy)
    if not raw:
        return max(lo, min(hi, default))
    try:
        val = float(raw)
    except (TypeError, ValueError):
        _LOG.warning("环境变量 %s=%r 非法，回落默认值 %s", used_key, raw, default)
        return max(lo, min(hi, default))
    return max(lo, min(hi, val))


MAX_STEP_HANDOFFS = _env_int("ALLHARNESS_COLLAB_MAX_STEP_HANDOFFS", 3, 1, 8, legacy="FLOWOPS_COLLAB_MAX_STEP_HANDOFFS")
MAX_RALPH_LOOPS = _env_int("ALLHARNESS_COLLAB_MAX_RALPH_LOOPS", 2, 0, 5, legacy="FLOWOPS_COLLAB_MAX_RALPH_LOOPS")
LONG_HORIZON_MAX_AUTO_EXTENDS = _env_int("ALLHARNESS_COLLAB_LH_MAX_AUTO_EXTENDS", 10, 1, 12, legacy="FLOWOPS_COLLAB_LH_MAX_AUTO_EXTENDS")
LONG_HORIZON_MAX_AUTO_COMPACTIONS = _env_int("ALLHARNESS_COLLAB_LH_MAX_AUTO_COMPACTIONS", 8, 1, 12, legacy="FLOWOPS_COLLAB_LH_MAX_AUTO_COMPACTIONS")
LONG_HORIZON_CAP_SEC = 14400

DEFAULT_MAX_THOUGHT_CHARS = 80000
LEGACY_RETIRED_THOUGHT_CAPS = (14000,)
MIN_THOUGHT_CHARS = 4000
MAX_THOUGHT_CHARS_CAP = 300000


def normalize_legacy_thought_chars(raw: Any) -> int | None:
    """将历史房间落盘的旧默认值（14000）无感平滑升级到最新默认额度（80000），保留用户显式设置。"""
    if raw is None or isinstance(raw, bool) or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    if val in LEGACY_RETIRED_THOUGHT_CAPS:
        return DEFAULT_MAX_THOUGHT_CHARS
    return 0 if val <= 0 else max(MIN_THOUGHT_CHARS, min(MAX_THOUGHT_CHARS_CAP, val))


def parse_thought_config(payload: dict[str, Any] | None) -> dict[str, int]:
    """解析并校验群聊单段纯思考额度配置（0=不限，或 4000–300000 字，默认 80000）。"""
    if not isinstance(payload, dict) or "maxThoughtChars" not in payload:
        return {"maxThoughtChars": DEFAULT_MAX_THOUGHT_CHARS}
    raw = payload.get("maxThoughtChars")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {"maxThoughtChars": DEFAULT_MAX_THOUGHT_CHARS}
    if isinstance(raw, bool):
        raise ValueError("单段思考额度必须为 0（不限）或 4000–300000 之间的整数")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("单段思考额度必须为 0（不限）或 4000–300000 之间的整数") from exc
    if val != 0 and not (MIN_THOUGHT_CHARS <= val <= MAX_THOUGHT_CHARS_CAP):
        raise ValueError("单段思考额度必须为 0（不限）或 4000–300000 之间的整数")
    return {"maxThoughtChars": val}


def resolve_thought_budget(
    run_or_room: dict[str, Any] | None = None,
    *,
    step_key: str = "",
    long_horizon: bool = False,
) -> tuple[int, float]:
    """解析生效的单段思考字符上限与时长上限（群聊配置 > 环境变量 > 默认 80k）。"""
    _ = step_key, long_horizon  # 保留参数位兼容调用方
    room: dict[str, Any] = {}
    if isinstance(run_or_room, dict):
        room = run_or_room["room"] if isinstance(run_or_room.get("room"), dict) else run_or_room

    max_chars = DEFAULT_MAX_THOUGHT_CHARS
    raw_room = room.get("maxThoughtChars") if isinstance(room, dict) else None
    norm_room = normalize_legacy_thought_chars(raw_room)
    if norm_room is not None:
        max_chars = norm_room
    else:
        used_char_key, raw_env = _read_env_with_legacy("ALLHARNESS_COLLAB_MAX_THOUGHT_CHARS", "FLOWOPS_COLLAB_MAX_THOUGHT_CHARS")
        if raw_env:
            try:
                ec = int(raw_env)
                max_chars = 0 if ec <= 0 else max(MIN_THOUGHT_CHARS, min(MAX_THOUGHT_CHARS_CAP, ec))
            except (TypeError, ValueError):
                _LOG.warning("环境变量 %s=%r 非法，回落默认值 %s", used_char_key, raw_env, DEFAULT_MAX_THOUGHT_CHARS)
                max_chars = DEFAULT_MAX_THOUGHT_CHARS

    used_sec_key, raw_sec_env = _read_env_with_legacy("ALLHARNESS_COLLAB_MAX_THOUGHT_SEC", "FLOWOPS_COLLAB_MAX_THOUGHT_SEC")
    if raw_sec_env:
        try:
            es = float(raw_sec_env)
            max_sec = 0.0 if es <= 0 else max(10.0, min(3600.0, es))
        except (TypeError, ValueError):
            _LOG.warning("环境变量 %s=%r 非法，按字数推导", used_sec_key, raw_sec_env)
            max_sec = 0.0 if max_chars == 0 else float(max(120, min(900, round(max_chars / 140.0))))
    elif max_chars == 0:
        max_sec = 0.0
    else:
        max_sec = float(max(120, min(900, round(max_chars / 140.0))))
    return max_chars, max_sec

_LONG_HORIZON_EXPLICIT_RE = re.compile(
    r"(?:长任务|长时间|long[-\s]?horizon)",
    re.IGNORECASE,
)
_LONG_HORIZON_BROAD_RE = re.compile(
    r"(?:深度研究|全面重构|全仓|多轮验证|系统性优化|全面排查|全链路|完整核查|系统排查|数据基底|数据基础)",
    re.IGNORECASE,
)

_DANGEROUS_VERIFY_RE = re.compile(
    r"(?:\brm\s+-rf\b|\bdel\s+/[sqf]|\brmdir\s+/s|\bRemove-Item\b|\bformat\s+[a-z]:|\bshutdown\b|"
    r"\bdrop\s+table\b|\btruncate\s+table\b|"
    r"\bshutil\.rmtree\b|\bos\.(?:remove|unlink|system|popen)\b|\bsubprocess\.|"
    r"\b(?:curl|wget)\b|\bInvoke-(?:WebRequest|RestMethod)\b|\biex\b|\b(?:eval|exec)\s*\(|"
    r"\bgit\s+(?:push|reset\s+--hard|clean\s+-fd)\b|start\.bat|agent_deploy)",
    re.IGNORECASE,
)

_ALLOWED_VERIFY_PREFIX_RE = re.compile(
    r"^\s*(?:python3?(?:\s+-m|\s+-c|\s+[\w./\\-]+\.py)|pytest|unittest|node\s+--check|npm\s+test|pnpm\s+test|mvn\s+test|git\s+(?:diff|status|log)|rg\s+|Select-String\s+)",
    re.IGNORECASE,
)

_PY_FORBIDDEN_IMPORTS = frozenset(
    {"shutil", "subprocess", "ctypes", "socket", "urllib", "http", "requests", "ftplib", "smtplib", "webbrowser", "winreg"}
)
_PY_FORBIDDEN_CALLS = frozenset(
    {"remove", "unlink", "rmdir", "rmtree", "system", "popen", "eval", "exec", "__import__", "write_text", "write_bytes", "replace", "rename"}
)


def resolve_long_horizon_reason(run: dict[str, Any] | None) -> tuple[bool, str]:
    """判定当前 Run 是否启用长任务护航，并返回可审计的判定依据。"""
    if not isinstance(run, dict):
        return False, ""
    if run.get("longHorizon") is True:
        return True, "本次发送已开启长任务护航"
    if run.get("longHorizon") is False:
        return False, ""
    room = run.get("room") if isinstance(run.get("room"), dict) else {}
    if room.get("longHorizon") is True:
        return True, "群聊已默认开启长任务护航"
    obj = str(run.get("objective") or "")
    m_exp = _LONG_HORIZON_EXPLICIT_RE.search(obj)
    if m_exp:
        return True, f"任务目标命中「{m_exp.group(0)}」"
    m_broad = _LONG_HORIZON_BROAD_RE.search(obj)
    if m_broad:
        tasks = run.get("tasks") if isinstance(run.get("tasks"), list) else []
        if len(tasks) >= 2 or len(obj.strip()) >= 18:
            return True, f"多步/长目标命中「{m_broad.group(0)}」"
    return False, ""


def is_long_horizon_run(run: dict[str, Any] | None) -> bool:
    """判定当前 Run 是否应启用长任务护航（自动多棒交棒 + 扩展续租/压缩上限）。"""
    return resolve_long_horizon_reason(run)[0]


def horizon_snapshot(run: dict[str, Any] | None) -> dict[str, Any]:
    """返回长任务护航实时可观测配额与已用遥测（单一真相源供前端与 /detail 展示）。"""
    enabled, reason = resolve_long_horizon_reason(run)
    r = run if isinstance(run, dict) else {}
    room = r.get("room") if isinstance(r.get("room"), dict) else {}
    raw_ext = int(room.get("maxAutoExtends") if room.get("maxAutoExtends") is not None else 1)
    max_ext = 0 if raw_ext == 0 else (max(raw_ext, LONG_HORIZON_MAX_AUTO_EXTENDS) if enabled else raw_ext)
    raw_cmp = int(room.get("maxAutoCompactions") if room.get("maxAutoCompactions") is not None else 3)
    max_cmp = 0 if raw_cmp == 0 else (max(raw_cmp, LONG_HORIZON_MAX_AUTO_COMPACTIONS) if enabled else raw_cmp)
    max_thought_chars, max_thought_sec = resolve_thought_budget(run, long_horizon=enabled)
    return {
        "enabled": enabled,
        "reason": reason,
        "handoffCount": len(r.get("handoffEvents") or []),
        "maxHandoffs": MAX_STEP_HANDOFFS if enabled else 1,
        "autoExtendCount": int(r.get("autoExtendCount") or 0),
        "maxAutoExtends": max_ext,
        "autoCompactCount": int(r.get("autoCompactCount") or 0),
        "maxAutoCompactions": max_cmp,
        "microcompactSavedChars": int(r.get("microcompactSavedChars") or 0),
        "ralphLoops": int(r.get("ralphRepairCount") or 0),
        "maxRalphLoops": MAX_RALPH_LOOPS,
        "capSec": LONG_HORIZON_CAP_SEC,
        "maxThoughtChars": max_thought_chars,
        "maxThoughtSec": int(max_thought_sec),
    }


class ThoughtOverrunError(RuntimeError):
    """当 API 流式思考超出字符/时长软上限或陷入重复自语熵塌缩时抛出，立即中止空转并收敛。"""

    def __init__(self, reason: str, thought_excerpt: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.thought_excerpt = thought_excerpt


class ThoughtBudgetMonitor:
    """API 流式防过度思考监控器：跟踪纯思考字数、持续时长与思考句重复熵塌缩。"""

    def __init__(
        self,
        step_key: str,
        *,
        long_horizon: bool = False,
        max_chars: int | None = None,
        max_sec: float | None = None,
        room: dict[str, Any] | None = None,
        started_at: float | None = None,
    ) -> None:
        res_chars, res_sec = resolve_thought_budget(room, step_key=step_key, long_horizon=long_horizon)
        if max_chars is not None:
            raw_c = int(max_chars)
            self.max_chars = 0 if raw_c <= 0 else max(1000, min(MAX_THOUGHT_CHARS_CAP, raw_c))
        else:
            self.max_chars = res_chars

        if max_sec is not None:
            raw_s = float(max_sec)
            self.max_sec = 0.0 if raw_s <= 0 else max(10.0, min(3600.0, raw_s))
        elif max_chars is not None and not _read_env_with_legacy("ALLHARNESS_COLLAB_MAX_THOUGHT_SEC", "FLOWOPS_COLLAB_MAX_THOUGHT_SEC")[1]:
            self.max_sec = 0.0 if self.max_chars == 0 else float(max(120, min(900, round(self.max_chars / 140.0))))
        else:
            self.max_sec = res_sec
        self.started_at = time.monotonic() if started_at is None else float(started_at)
        self.thought_started_at: float | None = None
        self.char_count = 0
        self.output_started = False
        self._buf: list[str] = []
        self._recent_sentences: deque[str] = deque(maxlen=24)
        self._partial_line = ""

    def mark_output_started(self) -> None:
        self.output_started = True

    def reset_for_new_round(self, now: float | None = None) -> None:
        self.thought_started_at = None
        self.char_count = 0
        self.output_started = False
        self._buf.clear()
        self._recent_sentences.clear()
        self._partial_line = ""
        self.started_at = time.monotonic() if now is None else float(now)

    def feed_thought(self, delta: str, *, now: float | None = None) -> None:
        if self.output_started or not delta:
            return
        cur = time.monotonic() if now is None else float(now)
        if self.thought_started_at is None:
            self.thought_started_at = cur
        txt = str(delta)
        self.char_count += len(txt)
        self._buf.append(txt)

        # 熵塌缩 / 重复自语检测（滑动窗口 Counter，兼顾长句 >=4 次与短句 >=6 次）
        self._partial_line += txt
        if any(sep in self._partial_line for sep in ("\n", "。", ".", "！", "!", "？", "?")):
            parts = re.split(r"[\n。.!?！？]+", self._partial_line)
            self._partial_line = parts.pop() if parts else ""
            for seg in parts:
                norm = re.sub(r"\s+", " ", seg).strip().lower()
                if len(norm) >= 4:
                    self._recent_sentences.append(norm)
                    cnt = Counter(self._recent_sentences)[norm]
                    if (len(norm) >= 16 and cnt >= 4) or cnt >= 6:
                        excerpt = "".join(self._buf)[-600:]
                        raise ThoughtOverrunError(
                            f"检测到模型思考陷入重复自语循环（同一推理句重复 {cnt} 次），已自动截断并转向结论",
                            excerpt,
                        )

        if self.max_chars > 0 and self.char_count >= self.max_chars:
            excerpt = "".join(self._buf)[-600:]
            raise ThoughtOverrunError(
                f"单轮纯思考字数达到软上限（{self.char_count} ≥ {self.max_chars} 字），已自动收敛输出",
                excerpt,
            )
        if self.max_sec > 0 and self.thought_started_at is not None and (cur - self.thought_started_at) >= self.max_sec:
            excerpt = "".join(self._buf)[-600:]
            raise ThoughtOverrunError(
                f"单轮纯思考耗时超过 {int(self.max_sec)}s 未产生有效输出，已自动收敛输出",
                excerpt,
            )


def should_run_microcompact(
    messages: list[dict[str, Any]],
    *,
    char_threshold: int = 32000,
    min_tool_rounds: int = 4,
    room_token_budget: int = 524288,
    context_tokens: int = 0,
    estimated_tokens: int = 0,
) -> bool:
    """当工具轮次/体积达到阈值，或单次估算接近模型上下文窗口（>=72%）时触发 Microcompact，打破 1-3 轮爆窗死角。"""
    if not isinstance(messages, list) or len(messages) <= 2:
        return False
    if estimated_tokens > 0 and context_tokens > 0 and estimated_tokens >= int(context_tokens * 0.72):
        return True
    if len(messages) <= 4:
        return False
    tool_round_cnt = sum(
        1 for idx, m in enumerate(messages)
        if idx >= 2 and isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls")
    )
    tool_chars = sum(
        len(str(m.get("content") or ""))
        for idx, m in enumerate(messages)
        if idx >= 2 and isinstance(m, dict) and (
            m.get("role") == "tool" or (m.get("role") == "user" and str(m.get("content") or "").startswith("[工具返回 "))
        )
    )
    if tool_round_cnt >= 2 and tool_chars >= max(char_threshold, 48000):
        return True
    if tool_round_cnt < min_tool_rounds:
        return False
    if room_token_budget <= 32768:
        return True
    return tool_chars >= char_threshold


def microcompact_tool_messages(
    messages: list[dict[str, Any]],
    *,
    keep_recent_rounds: int = 2,
    max_old_chars: int = 420,
    min_compress_chars: int = 700,
    archive_fn: Callable[[str, str], str] | None = None,
    aggressive: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """DSH 工具输出 Microcompact：绝不修改 messages[0..1] 保护 Prefix Cache，压缩前可选调用 archive_fn 落盘归档。"""
    if not isinstance(messages, list) or len(messages) <= 2:
        return list(messages or ()), 0
    if aggressive:
        keep_recent_rounds = max(1, min(keep_recent_rounds, 1))
        max_old_chars = min(max_old_chars, 240)
        min_compress_chars = min(min_compress_chars, 300)

    asst_tool_indices = [
        idx for idx, m in enumerate(messages)
        if idx >= 2 and isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls")
    ]
    if len(asst_tool_indices) <= keep_recent_rounds and not aggressive:
        return list(messages), 0

    cutoff_idx = asst_tool_indices[-keep_recent_rounds] if len(asst_tool_indices) > keep_recent_rounds else len(messages)
    saved_chars = 0
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        if idx < 2 or not isinstance(m, dict):
            out.append(m)
            continue
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")
        is_tool_msg = (role == "tool") or (role == "user" and content.startswith("[工具返回 "))
        if idx >= cutoff_idx:
            if aggressive and is_tool_msg and len(content) > 3000:
                arch_id = ""
                if callable(archive_fn):
                    try:
                        arch_id = str(archive_fn(str(m.get("name") or role or "tool"), content) or "").strip()
                    except Exception:
                        arch_id = ""
                clipped = content[:1600].rstrip() + f"\n…[超窗急救裁剪: 原长 {len(content)} 字" + (f", docId={arch_id}" if arch_id else "") + "]…\n" + content[-800:].lstrip()
                saved_chars += max(0, len(content) - len(clipped))
                cloned = dict(m)
                cloned["content"] = clipped
                out.append(cloned)
            else:
                out.append(m)
            continue
        if not is_tool_msg or len(content) <= min_compress_chars:
            out.append(m)
            continue

        archived_id = ""
        if callable(archive_fn):
            try:
                archived_id = str(archive_fn(str(m.get("name") or role or "tool"), content) or "").strip()
            except Exception:
                archived_id = ""

        head = content[:220].rstrip()
        tail = content[-140:].lstrip()
        mid_hits: list[str] = []
        for line in content[220:-140].splitlines():
            ls = line.strip()
            if ls and any(k in ls for k in ("Error", "ERROR", "Exception", "PASS", "REJECT", "结论", "缺失", "%", "bps", "rows")):
                mid_hits.append(ls[:140])
                if len(mid_hits) >= 2:
                    break
        mid_block = ("\n" + "\n".join(mid_hits)) if mid_hits else ""
        recall_hint = (
            f"已归档(docId={archived_id})，如需重查完整内容请调用 collab_recall_archive"
            if archived_id
            else "已精简保留首尾与关键行"
        )
        compacted = (
            f"{head}{mid_block}\n…[Microcompact: 原长 {len(content)} 字{recall_hint}]…\n{tail}"
        )
        if len(compacted) > max_old_chars + 160:
            compacted = compacted[: max_old_chars + 159] + "…"
        if len(compacted) < len(content):
            saved_chars += len(content) - len(compacted)
            cloned = dict(m)
            cloned["content"] = compacted
            out.append(cloned)
        else:
            out.append(m)
    return out, saved_chars


def should_trigger_step_handoff(
    step_guard: Any,
    run: dict[str, Any] | None,
    step_key: str,
    handoff_count: int,
    *,
    now: float | None = None,
) -> tuple[bool, str]:
    """判定单步是否临近工具/时长上限或纠偏后仍受阻且值得交棒到下一棒干净上下文。"""
    sk = str(step_key or "").strip().lower()
    if not sk.startswith(("task:", "repair:")):
        return False, ""
    max_ho = MAX_STEP_HANDOFFS if is_long_horizon_run(run) else 1
    if handoff_count >= max_ho:
        return False, ""

    cur = time.monotonic() if now is None else float(now)
    call_cnt = int(getattr(step_guard, "call_count", 0))
    consec_err = int(getattr(step_guard, "consec_errors", 0))
    pivots = int(getattr(step_guard, "pivot_count", 0))
    if consec_err >= 4:
        if call_cnt <= consec_err:
            return False, ""
        if pivots >= 1:
            return True, f"已纠偏后仍连续报错 {consec_err} 次，触发干净上下文交棒并携带避坑摘要"

    max_tools = max(1, int(getattr(step_guard, "max_tools", 60)))
    started_at = float(getattr(step_guard, "started_at", cur))
    max_sec = max(1.0, float(getattr(step_guard, "max_sec", 480.0)))

    if call_cnt >= max(8, int(max_tools * 0.88)):
        return True, f"工具调用已达 {call_cnt}/{max_tools}，触发阶段交棒以防上下文腐烂"
    elapsed = cur - started_at
    if elapsed >= max_sec * 0.85 and call_cnt >= 2:
        return True, f"单步耗时已达 {int(elapsed)}s/{int(max_sec)}s，触发阶段交棒保留进展"
    return False, ""


def build_step_handoff_prompt(
    objective: str,
    step_key: str,
    expert_name: str,
    handoff_no: int,
    max_handoffs: int,
    partial_out: str,
    tool_records: list[dict[str, Any]] | None,
    *,
    handoff_reason: str = "",
) -> str:
    """构建 DSH Step Handoff 阶段交棒提示：打包已采集证据、避坑错误与半成品，开启干净上下文继续。"""
    ok_lines: list[str] = []
    err_lines: list[str] = []
    for rec in (tool_records or [])[-20:]:
        if not isinstance(rec, dict):
            continue
        tname = str(rec.get("tool") or "tool").strip()[:60]
        res = re.sub(r"\s+", " ", str(rec.get("resultPreview") or "")).strip()[:200]
        if str(rec.get("status") or "") == "complete" and res:
            ok_lines.append(f"- [已核实] {tname}: {res}")
        elif str(rec.get("status") or "") == "error" and res and len(err_lines) < 4:
            err_lines.append(f"- [避坑] {tname}: {res[:140]}")
    ev_block = "\n".join(ok_lines[-12:]) if ok_lines else "- （前序工具证据已保存在群聊过程记录中）"
    err_block = ("\n上一棒已踩坑路径（严禁重复尝试）：\n" + "\n".join(err_lines)) if err_lines else ""
    draft_clip = str(partial_out or "").strip()[:2400]
    draft_block = f"\n上一棒已生成草稿：\n{draft_clip}" if draft_clip else ""
    return (
        f"【长任务阶段交棒 · 第 {handoff_no}/{max_handoffs} 棒】\n"
        f"@{expert_name or '专家'}（步骤 {step_key}）：{handoff_reason or '上一棒临近单步预算上限'}，系统已自动为你开启全新干净上下文接棒继续。\n"
        f"原任务目标：{str(objective or '').strip()[:360]}\n\n"
        f"上一棒已成功核实的关键证据（严禁重复执行这些已完成取证）：\n{ev_block}"
        f"{err_block}"
        f"{draft_block}\n\n"
        "请直接从上一棒未完成的缺口处继续推进，补齐剩余核查后输出完整、结构化的最终交付结果。"
    )


def _has_shell_metachars(cmd: str) -> bool:
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is not None:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in (";", "|", "`", ">", "<", "\n", "\r"):
            return True
        elif cmd[i : i + 2] in ("&&", "||", "$("):
            return True
        i += 1
    return False


def _split_verify_argv(cmd: str) -> list[str]:
    args: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in str(cmd or "").strip():
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                args.append("".join(buf))
                buf.clear()
        else:
            buf.append(ch)
    if quote is not None:
        raise ValueError("验证命令引号未闭合")
    if buf:
        args.append("".join(buf))
    return args


def _validate_python_inline_ast(code_str: str) -> tuple[bool, str]:
    try:
        tree = ast.parse(code_str, mode="exec")
    except SyntaxError as exc:
        return False, f"python -c 语法错误：{exc.msg}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0].lower()
                if root in _PY_FORBIDDEN_IMPORTS:
                    return False, f"python -c 禁止导入危险模块：{root}"
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0].lower()
            if root in _PY_FORBIDDEN_IMPORTS:
                return False, f"python -c 禁止导入危险模块：{root}"
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if fn_name in _PY_FORBIDDEN_CALLS:
                return False, f"python -c 禁止调用危险函数：{fn_name}"
            if fn_name == "open":
                for arg in node.args[1:2]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and any(m in arg.value for m in ("w", "a", "x", "+")):
                        return False, "python -c 禁止以写模式打开文件"
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        if any(m in kw.value.value for m in ("w", "a", "x", "+")):
                            return False, "python -c 禁止以写模式打开文件"
    return True, ""


def validate_verify_command(cmd: str) -> tuple[bool, str]:
    """Ralph 确定性验证命令安全校验：禁 shell 拼接、解析 argv + python -c AST 沙箱检查。"""
    c = str(cmd or "").strip()
    if not c:
        return False, "验证命令为空"
    if len(c) > 400:
        return False, "验证命令过长（>400 字符）"
    if _has_shell_metachars(c):
        return False, "验证命令禁止使用管道、重定向或命令拼接符（| / && / ; / >）"
    if _DANGEROUS_VERIFY_RE.search(c):
        return False, "验证命令包含被禁止的破坏性、网络下载或部署关键字"
    if not _ALLOWED_VERIFY_PREFIX_RE.match(c):
        return False, "验证命令不在安全允许前缀白名单内（仅支持 python/pytest/unittest/node --check/npm test/mvn test/git diff 等）"
    try:
        argv = _split_verify_argv(c)
    except ValueError as exc:
        return False, str(exc)
    if not argv:
        return False, "验证命令为空"
    if Path(argv[0]).stem.lower() in ("python", "python3") and len(argv) >= 3 and argv[1] == "-c":
        ok_ast, err_ast = _validate_python_inline_ast(argv[2])
        if not ok_ast:
            return False, err_ast
    return True, ""


def run_task_verify_command(
    board: Any,
    run: dict[str, Any],
    task_item: dict[str, Any],
    stop: threading.Event | None = None,
    *,
    timeout_sec: int = 45,
    cwd_override: str = "",
) -> dict[str, Any] | None:
    """在绑定项目工作区（或隔离 Worktree）以 shell=False 真实执行子任务的 verifyCommand，返回结构化实测结果。"""
    cmd = str((task_item or {}).get("verifyCommand") or "").strip()
    if not cmd:
        return None
    ok_safe, err_safe = validate_verify_command(cmd)
    if not ok_safe:
        return {
            "ok": False,
            "blocked": True,
            "exitCode": -1,
            "command": cmd,
            "stdout": "",
            "stderr": err_safe,
            "durationSec": 0.0,
        }
    bound = run.get("project") if isinstance(run.get("project"), dict) else None
    ov = str(cwd_override or "").strip()
    if ov and Path(ov).is_dir():
        cwd = str(Path(ov).resolve())
    else:
        cwd = str(bound.get("rootPath") or "") if bound else str(getattr(board, "repo_root", "") or ".")
    if not cwd or not Path(cwd).is_dir():
        return {
            "ok": False,
            "blocked": True,
            "exitCode": -1,
            "command": cmd,
            "stdout": "",
            "stderr": "验证工作区目录不可用",
            "durationSec": 0.0,
        }
    if stop is not None and stop.is_set():
        return {"ok": False, "exitCode": -1, "command": cmd, "stdout": "", "stderr": "已取消", "durationSec": 0.0}

    argv = _split_verify_argv(cmd)
    exe = argv[0]
    if Path(exe).stem.lower() in ("python", "python3") and sys.executable:
        argv[0] = sys.executable
    else:
        argv[0] = shutil.which(exe) or exe

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    run_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        run_kwargs["startupinfo"] = si
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        if cflags:
            run_kwargs["creationflags"] = cflags
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5, min(180, int(timeout_sec))),
            env=env,
            **run_kwargs,
        )
        dur = round(max(0.01, time.monotonic() - t0), 2)
        stdout = _redact_secrets(proc.stdout or "")[-1800:]
        stderr = _redact_secrets(proc.stderr or "")[-1800:]
        return {
            "ok": proc.returncode == 0,
            "blocked": False,
            "exitCode": int(proc.returncode),
            "command": cmd,
            "stdout": stdout,
            "stderr": stderr,
            "durationSec": dur,
        }
    except subprocess.TimeoutExpired:
        dur = round(max(0.01, time.monotonic() - t0), 2)
        return {
            "ok": False,
            "blocked": False,
            "exitCode": -1,
            "command": cmd,
            "stdout": "",
            "stderr": f"验证命令执行超时（>{timeout_sec}s）",
            "durationSec": dur,
        }
    except Exception as exc:
        dur = round(max(0.01, time.monotonic() - t0), 2)
        return {
            "ok": False,
            "blocked": False,
            "exitCode": -1,
            "command": cmd,
            "stdout": "",
            "stderr": _redact_secrets(str(exc))[:400],
            "durationSec": dur,
        }


def build_ralph_repair_prompt(
    base_prompt: str,
    prev_output: str,
    verify_res: dict[str, Any],
    round_no: int,
    max_rounds: int,
) -> str:
    """构建 Ralph 确定性验证失败后的真实 stderr 自修提示。"""
    err_txt = str(verify_res.get("stderr") or verify_res.get("stdout") or "验证命令退出码非 0").strip()[:1600]
    return (
        f"{base_prompt}\n\n"
        f"【Ralph 确定性实测未通过 · 自动自修第 {round_no}/{max_rounds} 轮】\n"
        f"验证命令：`{verify_res.get('command')}`\n"
        f"退出码：{verify_res.get('exitCode')}\n"
        f"真实输出/报错：\n```text\n{err_txt}\n```\n"
        f"上一版产出摘要：\n{str(prev_output or '')[:1200]}\n\n"
        "请根据上述真实报错立即定位并修复问题（禁止编造或跳过验证），修正后重新输出完整交付结果。"
    )
