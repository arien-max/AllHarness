"""多Agent协作 · 锚定分层智能压缩引擎（Anchored Tiered Compaction, ATC）。

对标 Claude Code Auto-Compact / Microcompact、Factory.ai Anchored Iterative Compression、
OpenAI Codex Epoch Rollover 与 MemGPT 分层工作/归档记忆 + 滑动尾窗：
1. 自动智能压缩（默认上限 3 次，可配置 0–10）+ 高水位（默认 90%）与硬上限双触发；
2. 达到自动上限后优雅暂停（errorKind=token_budget_compact_required），交由用户手动点击「智能压缩并继续」（不限次）；
3. 8 类领域感知富锚点提取、防幻觉校验与确定性回补，彻底消除量化/中文群聊保真度 0% 误报；
4. 跨轮次近期对话滑动尾窗（Recency Tail Buffer）与长效群聊记忆同步回灌，支撑真实群聊式无限续聊。
"""
from __future__ import annotations

import array
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import compaction_core, context_compressor, openai_api
from .compaction_core import (
    COMPACT_STAGES,
    CompactionCancelledError,
    emit_compact_progress,
    get_compaction_progress,
    salience_extract_lines,
    split_semantic_blocks as _split_semantic_blocks,
    strip_thinking_noise,
)
from .session_discovery import _redact_secrets

DEFAULT_MAX_AUTO_COMPACTIONS = 3
MIN_AUTO_COMPACTIONS = 0
MAX_AUTO_COMPACTIONS = 10

DEFAULT_AUTO_COMPACT_THRESHOLD_PCT = 90
MIN_AUTO_COMPACT_THRESHOLD_PCT = 50
MAX_AUTO_COMPACT_THRESHOLD_PCT = 98

MAX_CALLS_PER_EPOCH = 32
MAX_COMPACTION_HISTORY = 30

_RUN_COMPACT_LOCKS_GUARD = threading.Lock()
_RUN_COMPACT_LOCKS: dict[str, threading.Lock] = {}


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise CompactionCancelledError("用户已取消压缩")


_COMPACTION_SYSTEM_PROMPT = """你是顶级多 Agent 科研与量化协作群聊的「锚定分层无损智能压缩引擎（ATC v3 · Research-Grade Lossless Pointer Edition）」。
你的职责是将当前纪元的增量讨论、专家实验产出、Markdown 验收表、公式/SQL、成员互问与独立审计意见，零失真合并进既有的「锚定工作记忆」，产出高信噪比、可溯源到具体原文档案行号的下一纪元工作上下文。

严格遵守：
1. 原文中的文件路径、行号、实验目录（如 experiments/...）、无损档案行号指针（如 archive:cmp-...#L10-L85）、函数/类名、表/字段名（如 stock_daily_bars、hundred_day_high）、SQL/DDL 语句、数学/因子公式（如 E[net_pct|fillable]*fill_rate）、量化/性能指标及对应口径（如 OOS 净期望 -1.55%、DSR、Sharpe、IC、fill_rate、costBps、G1、P0、ADV、N=）、报错原文与审计裁定（PASS/REJECT/通过/不通过/不予放行）必须原样保留，严禁改写、四舍五入、张冠李戴或编造。
2. 严格保留证据分级标签（[A级·实测] / [B级·源码/日志] / [C级·推导/未验证]），绝对禁止把 C 级假设或上游自述拔高为实测结论。
3. 完整保留科研推演链条（核心假设 → 实验设计/样本内外切分(IS/OOS/Purged K-Fold) → 验证过程 → 阶段结论或证伪原因）以及已排除的未来函数/死胡同（如 shift(-1)、center=True），避免后续轮次失真或重复试错。
4. 仅返回严格 JSON 对象（不要包裹在多余解释中）：
{
  "goalAndScope": "核心研究/工程目标、验收红线与工作区范围",
  "summary": "高密度当前共识、关键验收表结论与核心进展综述（balanced 档建议 900-1800 字，detailed 档可至 2800 字）",
  "coreConclusions": ["[A/B/C级证据] 最核心的研究/工程结论与关键量化边界（最多12条）"],
  "researchProcess": ["假设 → 实验设计/样本切分 → 验证方法 → 发现或证伪结论（最多14条）"],
  "formulasAndSpecs": ["原样保留的核心数学公式、因子定义、关键SQL或成本/滑点/成交率口径（最多14条）"],
  "documentPointers": ["指向无损原文档案章节 archive:<id>#Lstart-Lend、源码 path:line、实验目录或知识库的精确指针（最多16条）"],
  "verifiedFacts": ["[实测/日志/代码推断/证据等级] 已核实关键事实与精确数值（最多24条）"],
  "decisions": ["已确认决策、审计裁定与硬约束（最多16条）"],
  "rejectedPaths": ["已证伪/不通过路径、未来函数陷阱与排除原因（最多12条）"],
  "activeState": "当前执行阶段、已完成子任务与紧接着要做的精确动作",
  "openQuestions": ["仍待核实/阻塞的数据缺口与最小补齐清单（最多12条）"],
  "risks": ["剩余风险、脆弱假设与样本局限（最多12条）"]
}"""

_THINK_TAG_RE = re.compile(r"<(?:think|thinking|reasoning)>[\s\S]*?</(?:think|thinking|reasoning)>", re.IGNORECASE)
_METRIC_RE = re.compile(
    r"(?:[+-]?\d+(?:,\d{3})*(?:\.\d+)?%|\b[GP]\d+\b|\b(?:ADV|OOS|IS|IC|ICIR|IR|Sharpe|DSR|MDD|WinRate|fill_rate|costBps|retentionTradeDays)\b|(?:\b(?:N|p|t)\s*[=<>\u2264\u2265]\s*[+-]?\d+(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:ms|s|m|h|KB|MB|GB|K|M|bp|bps)\b))",
    re.IGNORECASE,
)
_FORMULA_RE = re.compile(
    r"(?:E\[[^\]]{2,60}\](?:\s*[*×/+-]\s*[A-Za-z0-9_.()]+)*|\bSELECT\s+[\w*(),.\s]{4,96}\s+FROM\s+[A-Za-z_][\w.]*|\b(?:shift\s*\(\s*-\d+\s*\)|center\s*=\s*True)|\b[A-Za-z_][A-Za-z0-9_]{2,32}\s*=\s*(?:[A-Za-z0-9_(\[]+[\s*+/×÷-]+){1,5}[A-Za-z0-9_)\].%]+)",
    re.IGNORECASE,
)
_DOC_PTR_RE = re.compile(
    r"(?:archive:[A-Za-z0-9_.-]+#L\d+(?:-L?\d+)?|\[kb-[A-Za-z0-9_-]+\]|experiments/[A-Za-z0-9_./-]+|[A-Za-z0-9_./-]+\.(?:py|java|js|ts|vue|sql|md|json|jsonl)(?::\d+(?:-\d+)?)?)",
)
_BACKTICK_ID_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_./:-]{2,64})`")
_SNAKE_ID_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,5}\b")
_VERDICT_RE = re.compile(r"(?:\b(?:PASS|REJECT)\b|不予放行|予以放行|(?:A|B|C)级|\[(?:实测|日志|代码推断|猜测|阻塞|建议|阻断|A级[^\]]*|B级[^\]]*|C级[^\]]*)\])")
_KEYWORD_FALLBACK_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_./-]{3,32}")


def _run_compact_lock(run_id: str) -> threading.Lock:
    key = str(run_id or "")
    with _RUN_COMPACT_LOCKS_GUARD:
        lock = _RUN_COMPACT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _RUN_COMPACT_LOCKS[key] = lock
        return lock


def _bounded_int(value: Any, low: int, high: int, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool):
        raise ValueError("数值无效")
    num = int(value)
    if allow_zero and num == 0:
        return 0
    if not low <= num <= high:
        hint = f"0 或 {low}–{high}" if allow_zero else f"{low}–{high}"
        raise ValueError(f"数值必须在 {hint} 之间")
    return num


def _norm_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\\", "/")).strip().casefold()


_COMPACT_PROTO_RE = re.compile(
    r'^\s*\{\s*"(?:action|verdict|tasks|options|expertId)"\s*:',
    re.IGNORECASE,
)


def _clean_items(items: Any, limit: int, max_len: int = 480) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = _redact_secrets(re.sub(r"\s+", " ", str(raw or "")).strip())
        if not s or _COMPACT_PROTO_RE.match(s):
            continue
        if s.startswith("{") and ('"action"' in s[:80] or '"verdict"' in s[:80]) and ('"reason"' in s or '"tasks"' in s):
            continue
        if len(s) > max_len:
            s = s[: max_len - 1] + "…"
        k = _norm_key(s)
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def compute_compaction_budgets(run: dict[str, Any] | None, mode: str = "balanced") -> dict[str, int]:
    """根据房间 tokenBudget 与压缩档位自适应计算保留配额（对标 Claude Code / Factory.ai 窗口比例保留）。"""
    room = (run or {}).get("room") if isinstance(run, dict) else {}
    room_budget = max(4096, int((room or {}).get("tokenBudget") or 524288))
    scale = min(1.0, max(0.06, room_budget / 131_072.0))
    eff = mode if mode in ("compact", "balanced", "detailed") else "balanced"
    profiles = {
        "compact": {
            "renderMaxChars": 14_000,
            "deltaMaxChars": 48_000,
            "summaryMaxChars": 2_200,
            "callExtractChars": 4_000,
            "msgExtractChars": 1_600,
            "tailItems": 4,
            "tailItemChars": 1_200,
            "tailTotalChars": 4_800,
            "prevBlockChars": 8_000,
        },
        "balanced": {
            "renderMaxChars": 24_000,
            "deltaMaxChars": 72_000,
            "summaryMaxChars": 3_600,
            "callExtractChars": 6_000,
            "msgExtractChars": 2_200,
            "tailItems": 5,
            "tailItemChars": 1_800,
            "tailTotalChars": 8_000,
            "prevBlockChars": 12_000,
        },
        "detailed": {
            "renderMaxChars": 36_000,
            "deltaMaxChars": 100_000,
            "summaryMaxChars": 4_800,
            "callExtractChars": 8_500,
            "msgExtractChars": 3_000,
            "tailItems": 6,
            "tailItemChars": 2_400,
            "tailTotalChars": 12_000,
            "prevBlockChars": 16_000,
        },
    }[eff]
    raw_render = max(1_800, int(round(profiles["renderMaxChars"] * scale)))
    raw_tail_total = max(1_200, int(round(profiles["tailTotalChars"] * scale)))
    if room_budget < 24_000:
        raw_render = min(raw_render, max(650, int(room_budget * 0.09)))
        raw_tail_total = min(raw_tail_total, max(360, int(room_budget * 0.05)))
    return {
        "roomBudget": room_budget,
        "renderMaxChars": raw_render,
        "deltaMaxChars": max(12_000, int(round(profiles["deltaMaxChars"] * scale))),
        "summaryMaxChars": max(520 if room_budget < 24_000 else 900, min(raw_render // 2, int(round(profiles["summaryMaxChars"] * scale))) if room_budget < 24_000 else int(round(profiles["summaryMaxChars"] * scale))),
        "callExtractChars": max(1_400, int(round(profiles["callExtractChars"] * scale))),
        "msgExtractChars": max(500, int(round(profiles["msgExtractChars"] * scale))),
        "tailItems": 3 if room_budget < 24_000 else profiles["tailItems"],
        "tailItemChars": max(200 if room_budget < 24_000 else 320, min(260, int(round(profiles["tailItemChars"] * scale))) if room_budget < 24_000 else int(round(profiles["tailItemChars"] * scale))),
        "tailTotalChars": raw_tail_total,
        "prevBlockChars": max(900 if room_budget < 24_000 else 2_000, int(round(profiles["prevBlockChars"] * scale))),
    }


def parse_compaction_config(payload: dict[str, Any]) -> dict[str, int]:
    raw_max = payload.get("maxAutoCompactions", DEFAULT_MAX_AUTO_COMPACTIONS)
    raw_pct = payload.get("autoCompactThresholdPct", DEFAULT_AUTO_COMPACT_THRESHOLD_PCT)
    return {
        "maxAutoCompactions": _bounded_int(raw_max, MIN_AUTO_COMPACTIONS, MAX_AUTO_COMPACTIONS, allow_zero=True),
        "autoCompactThresholdPct": _bounded_int(raw_pct, MIN_AUTO_COMPACT_THRESHOLD_PCT, MAX_AUTO_COMPACT_THRESHOLD_PCT),
    }


def compaction_snapshot(run: dict[str, Any]) -> dict[str, Any]:
    room = run.get("room") or {}
    epoch = max(0, int(run.get("compactionEpoch") or 0))
    auto_cnt = max(0, int(run.get("autoCompactCount") or 0))
    manual_cnt = max(0, int(run.get("manualCompactCount") or 0))
    max_auto = max(0, int(room.get("maxAutoCompactions") if room.get("maxAutoCompactions") is not None else DEFAULT_MAX_AUTO_COMPACTIONS))
    from .collaboration_horizon import LONG_HORIZON_MAX_AUTO_COMPACTIONS, is_long_horizon_run
    if is_long_horizon_run(run) and max_auto > 0:
        max_auto = min(MAX_AUTO_COMPACTIONS, max(max_auto, LONG_HORIZON_MAX_AUTO_COMPACTIONS))
    pct = max(
        MIN_AUTO_COMPACT_THRESHOLD_PCT,
        min(MAX_AUTO_COMPACT_THRESHOLD_PCT, int(room.get("autoCompactThresholdPct") or DEFAULT_AUTO_COMPACT_THRESHOLD_PCT)),
    )
    calls = run.get("calls") or {}
    active_calls = sum(1 for c in calls.values() if int((c or {}).get("epoch") or 0) == epoch)
    lifetime_calls = max(len(calls), int(run.get("lifetimeCallCount") or 0))
    lifetime_tok = max(int(run.get("reservedTokens") or 0), int(run.get("lifetimeReservedTokens") or 0))
    needs_manual = bool(run.get("needsManualCompact"))
    return {
        "epoch": epoch,
        "autoCompactCount": auto_cnt,
        "maxAutoCompactions": max_auto,
        "manualCompactCount": manual_cnt,
        "thresholdPct": pct,
        "activeCalls": active_calls,
        "lifetimeCallCount": lifetime_calls,
        "lifetimeReservedTokens": lifetime_tok,
        "needsManualCompact": needs_manual,
        "canAutoCompact": auto_cnt < max_auto,
    }


def sync_compaction_fields(src: dict[str, Any] | None, dst: dict[str, Any] | None) -> bool:
    """将 src 上更高的压缩纪元、计数、历史和上下文单调合并到 dst，防止并发覆盖。"""
    if not src or not dst or src is dst:
        return False
    changed = False
    src_epoch = int(src.get("compactionEpoch") or 0)
    dst_epoch = int(dst.get("compactionEpoch") or 0)
    if src_epoch > dst_epoch:
        dst["compactionEpoch"] = src_epoch
        dst["reservedTokens"] = int(src.get("reservedTokens") or 0)
        if isinstance(src.get("compactedContext"), dict):
            dst["compactedContext"] = dict(src["compactedContext"])
        dst["needsManualCompact"] = bool(src.get("needsManualCompact"))
        changed = True
    elif src_epoch == dst_epoch and bool(src.get("needsManualCompact")) and not bool(dst.get("needsManualCompact")):
        dst["needsManualCompact"] = True
        changed = True
    for key in ("autoCompactCount", "manualCompactCount", "lifetimeReservedTokens", "lifetimeCallCount"):
        sv = int(src.get(key) or 0)
        dv = int(dst.get(key) or 0)
        if sv > dv:
            dst[key] = sv
            changed = True
    sh = src.get("compactionHistory") or []
    dh = dst.get("compactionHistory") or []
    if len(sh) > len(dh):
        dst["compactionHistory"] = list(sh)
        changed = True
    return changed


def extract_rich_anchors(raw_text: str) -> list[dict[str, str]]:
    """提取 10 类领域感知富锚点（路径/路由/命令/报错/符号/公式/指针/裁定/指标/标识符）。"""
    return compaction_core.extract_rich_anchors(
        raw_text, base_extractor=context_compressor.extract_critical_facts
    )


def validate_rich_fidelity(raw_text: str, compressed_text: str, *, mode: str = "balanced") -> dict[str, Any]:
    """扩展保真度校验：覆盖量化/中文群聊指标与标识符，同时严格保留防幻觉扣分。"""
    return compaction_core.validate_rich_fidelity(
        raw_text,
        compressed_text,
        mode=mode,
        base_extractor=context_compressor.extract_critical_facts,
    )


def _fit_section(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    if budget <= 48:
        return text[:budget]
    cut = text[: budget - 16]
    nl = cut.rfind("\n")
    if nl > int(budget * 0.65):
        cut = cut[:nl]
    return cut.rstrip() + "\n…（本栏已按配额精简）"


def render_compacted_working_block(compacted_ctx: dict[str, Any] | None, max_chars: int = 12000) -> str:
    """分栏配额渲染锚定工作记忆：绝不在末尾一刀切，保证状态/未决/风险/锚点/尾窗全部存活。"""
    if not isinstance(compacted_ctx, dict) or not compacted_ctx:
        return ""
    budget = max(800, int(max_chars or 12000))
    epoch = int(compacted_ctx.get("epoch") or 0)
    raw_sections: list[tuple[str, float, str]] = []
    if epoch > 0:
        raw_sections.append(("header", 0.03, f"## 锚定工作记忆（第 {epoch} 次智能压缩后工作窗口）"))
    if compacted_ctx.get("goalAndScope"):
        raw_sections.append(("goal", 0.05, "目标与范围：" + str(compacted_ctx["goalAndScope"]).strip()))
    if compacted_ctx.get("activeState"):
        raw_sections.append(("active", 0.07, "[当前状态与下一步]\n" + str(compacted_ctx["activeState"]).strip()))
    if compacted_ctx.get("summary"):
        raw_sections.append(("summary", 0.16, "[核心脉络与共识]\n" + str(compacted_ctx["summary"]).strip()))
    for title, field, weight in (
        ("核心研究结论", "coreConclusions", 0.12),
        ("研究推演与实验过程", "researchProcess", 0.12),
        ("核心公式/SQL/技术规格", "formulasAndSpecs", 0.10),
        ("已核实事实", "verifiedFacts", 0.14),
        ("已确认决策", "decisions", 0.09),
        ("已排除路径", "rejectedPaths", 0.05),
        ("未决问题", "openQuestions", 0.05),
        ("剩余风险", "risks", 0.04),
    ):
        vals = compacted_ctx.get(field) or []
        if vals:
            raw_sections.append((field, weight, f"[{title}]\n" + "\n".join(f"- {v}" for v in vals)))
    doc_ptrs = compacted_ctx.get("documentPointers") or []
    if doc_ptrs:
        ptr_guide = "（原对话、完整长表、全量SQL与逐字推导已100%无损归档；如需核对细节请按指针读取对应行段或检索知识库，严禁猜测编造）\n"
        raw_sections.append(("docPointers", 0.08, "[无损原文档案与具体文档指针]\n" + ptr_guide + "\n".join(f"- {p}" for p in doc_ptrs)))
    if compacted_ctx.get("entityAnchors"):
        raw_sections.append(("anchors", 0.05, "[保留关键锚点] " + " | ".join(str(x) for x in compacted_ctx["entityAnchors"][:44])))
    if compacted_ctx.get("tailBuffer"):
        raw_sections.append(("tail", 0.15, "[近期对话与产物尾窗]\n" + "\n\n".join(f"- {t}" for t in compacted_ctx["tailBuffer"][-6:])))

    full_text = "\n\n".join(sec[2] for sec in raw_sections).strip()
    if len(full_text) <= budget:
        return full_text

    sep_overhead = max(0, (len(raw_sections) - 1) * 2)
    avail = max(400, budget - sep_overhead)
    total_w = sum(sec[1] for sec in raw_sections) or 1.0
    allocs = [max(80, int(avail * (sec[1] / total_w))) for sec in raw_sections]
    for _ in range(3):
        surplus = 0
        need_idx: list[int] = []
        for idx, sec in enumerate(raw_sections):
            need = len(sec[2])
            if need < allocs[idx]:
                surplus += allocs[idx] - need
                allocs[idx] = need
            elif need > allocs[idx]:
                need_idx.append(idx)
        if surplus <= 0 or not need_idx:
            break
        need_w = sum(raw_sections[i][1] for i in need_idx) or 1.0
        for i in need_idx:
            allocs[i] += int(surplus * (raw_sections[i][1] / need_w))

    fitted = [_fit_section(sec[2], allocs[idx]) for idx, sec in enumerate(raw_sections)]
    out = "\n\n".join(p for p in fitted if p.strip()).strip()
    if len(out) > budget:
        out = out[: budget - 16].rstrip() + "\n…（已按上限精简）"
    return out


def build_recent_chat_tail(
    store: Any,
    room_id: str,
    *,
    exclude_run_id: str = "",
    after_seq: int = 0,
    max_messages: int = 5,
    max_chars: int = 4200,
    per_msg_chars: int = 1000,
) -> str:
    """读取本群近期真实可见对话尾窗，保证跨轮次如真实群聊一样连贯承接。"""
    if store is None or not room_id:
        return ""
    try:
        msgs = store.messages(room_id, tail=True, limit=40) or []
    except Exception:
        return ""
    kept: list[str] = []
    cutoff_seq = max(0, int(after_seq or 0))
    for m in reversed(msgs):
        if cutoff_seq > 0 and int(m.get("seq") or 0) <= cutoff_seq:
            continue
        if exclude_run_id and m.get("runId") == exclude_run_id:
            continue
        sender = str(m.get("sender") or "")
        if sender == "system":
            continue
        body = strip_thinking_noise(str(m.get("text") or "")).strip()
        if not body:
            continue
        who = "用户" if sender == "user" else ("验收官" if sender == "operator" else sender)
        snippet = salience_extract_lines(body, max_chars=per_msg_chars) if len(body) > per_msg_chars else body
        kept.append(f"[{who}]: {snippet}")
        if len(kept) >= max_messages:
            break
    if not kept:
        return ""
    kept.reverse()
    joined = _redact_secrets("\n".join(kept))
    if len(joined) > max_chars:
        joined = joined[-max_chars:]
    return joined


def cached_call_output(run: dict[str, Any], key: str, fingerprint: str, *, expert_id: str = "") -> str | None:
    """检查点命中复用：同指纹或前序纪元直接复用；重启后环境轻微漂移且同专家已完成产出时亦容错复用。"""
    cached = (run.get("calls") or {}).get(key)
    if not cached:
        return None
    if int(cached.get("epoch") or 0) < int(run.get("compactionEpoch") or 0) or cached.get("fingerprint") == fingerprint:
        return str(cached.get("output") or "")
    out = str(cached.get("output") or "")
    if out and cached.get("completedAt") and (not expert_id or str(cached.get("expertId") or "") == str(expert_id)):
        return out
    return None


def build_worker_memory_blocks(store: Any, room_id: str, run: dict[str, Any]) -> str:
    """拼装群聊长期记忆、当前纪元锚定工作记忆与近期群聊滑动尾窗（按房间 tokenBudget 自适应配额）。"""
    from .collaboration_memory import normalize_room_memory, render_memory_for_prompt

    blocks: list[str] = []
    budgets = compute_compaction_budgets(run, mode="balanced")
    room_mem = normalize_room_memory(store.get("room_memory", room_id), room_id)
    comp_block = render_compacted_working_block(run.get("compactedContext"), max_chars=budgets["renderMaxChars"])
    if comp_block:
        # 已有锚定工作记忆时仅保留置顶约束与硬规则，避免与完整长期记忆重复注入两遍。
        pin_parts: list[str] = []
        if room_mem.get("pinnedNotes"):
            pin_parts.append("[置顶约束/用户偏好]\n" + str(room_mem["pinnedNotes"]).strip())
        if room_mem.get("constraints"):
            pin_parts.append("[硬规则与边界]\n" + "\n".join(f"- {x}" for x in room_mem["constraints"]))
        pin_text = "\n".join(pin_parts).strip()[:2400]
        if pin_text:
            blocks.append("\n群聊硬约束与置顶记忆：\n" + pin_text)
        blocks.append("\n" + comp_block)
    else:
        mem_budget = max(4200, min(12000, budgets["renderMaxChars"] // 2))
        mem_block = render_memory_for_prompt(room_mem, max_chars=mem_budget)
        if mem_block:
            blocks.append("\n群聊长期记忆（已由上下文压缩引擎提炼，跨轮次共享）：\n" + mem_block)
    tail_block = build_recent_chat_tail(
        store,
        room_id,
        exclude_run_id=str(run.get("id") or ""),
        after_seq=max(0, int(room_mem.get("contextClearedUpToSeq") or 0)),
        max_messages=budgets["tailItems"],
        max_chars=budgets["tailTotalChars"] // 2,
        per_msg_chars=max(500, budgets["tailItemChars"] // 2),
    )
    if tail_block:
        blocks.append("\n近期群聊对话尾窗（保持跨轮次上下文连贯）：\n" + tail_block)
    return "".join(blocks)


def build_compaction_delta(
    run: dict[str, Any],
    store: Any,
    prev_state: dict[str, Any] | None,
    *,
    max_chars: int = 48000,
    budgets: dict[str, int] | None = None,
) -> tuple[str, list[str], int]:
    """仅收集上一纪元之后的新增调用、台账、澄清与消息，保持 O(delta) 开销并按预算保留完整表格与关键结论。"""
    b = budgets or compute_compaction_budgets(run, mode="balanced")
    eff_max_chars = max(max_chars, b["deltaMaxChars"]) if budgets is not None else max_chars
    prev = prev_state if isinstance(prev_state, dict) else {}
    covered_keys = set(str(k) for k in (prev.get("compactedCallKeys") or []))
    last_seq = int(prev.get("compactedUpToSeq") or 0)
    parts: list[str] = []

    prev_block = render_compacted_working_block(prev, max_chars=b["prevBlockChars"])
    if prev_block:
        parts.append(prev_block)
    else:
        obj = str(run.get("objective") or "").strip()
        if obj:
            parts.append("## 原始任务目标\n" + obj[:2000])

    ledger = run.get("ledger") if isinstance(run.get("ledger"), dict) else {}
    if any(ledger.get(k) for k in ("intent", "facts", "decisions", "openQuestions", "assumptions")):
        lines = ["## 任务台账"]
        if ledger.get("intent"):
            lines.append("意图：" + str(ledger["intent"])[:400])
        for label, key in (("事实", "facts"), ("决策", "decisions"), ("假设", "assumptions"), ("疑问", "openQuestions")):
            if ledger.get(key):
                lines.append(f"{label}：" + "；".join(str(x)[:280] for x in (ledger.get(key) or [])[:16]))
        parts.append("\n".join(lines))

    new_call_keys: list[str] = []
    call_lines: list[str] = []
    team = run.get("team") or {}
    call_items = [(k, v) for k, v in (run.get("calls") or {}).items() if k not in covered_keys]
    for idx, (ckey, cval) in enumerate(call_items):
        new_call_keys.append(ckey)
        exp_name = str((team.get((cval or {}).get("expertId")) or {}).get("name") or (cval or {}).get("expertId") or ckey)
        out = strip_thinking_noise(str((cval or {}).get("output") or ""))
        if out:
            # 最近 2 个调用给更高保留配额（保护刚刚产出的验收表/SQL/审计结论）
            is_recent = idx >= max(0, len(call_items) - 2)
            cap = int(b["callExtractChars"] * 1.45) if is_recent else b["callExtractChars"]
            call_lines.append(f"### 调用 {ckey}（{exp_name}）\n" + salience_extract_lines(out, max_chars=cap))
    if call_lines:
        parts.append("## 本纪元新增专家与主理人产出\n" + "\n\n".join(call_lines))

    review = run.get("review") if isinstance(run.get("review"), dict) else {}
    if review:
        rev_lines = [
            "## 独立审计状态",
            f"结论：{review.get('verdict', '')}",
            "发现：" + "；".join(str(x)[:360] for x in (review.get("findings") or [])[:10]),
        ]
        if review.get("limitations"):
            rev_lines.append("局限：" + "；".join(str(x)[:300] for x in (review.get("limitations") or [])[:8]))
        parts.append("\n".join(rev_lines))

    max_seq = last_seq
    if store is not None and run.get("roomId"):
        try:
            msgs = store.messages(run["roomId"], after=last_seq, limit=160) or []
        except Exception:
            msgs = []
        run_msgs = [m for m in msgs if m.get("runId") == run.get("id") and m.get("sender") != "system"]
        if msgs:
            max_seq = max([last_seq] + [int(m.get("seq") or 0) for m in msgs])
        if run_msgs:
            m_lines = ["## 本纪元群聊增量对话"]
            recent_msgs = run_msgs[-24:]
            for idx, m in enumerate(recent_msgs):
                who = "用户" if m.get("sender") == "user" else str((team.get(m.get("sender")) or {}).get("name") or m.get("sender"))
                cap = int(b["msgExtractChars"] * 1.4) if idx >= max(0, len(recent_msgs) - 3) else b["msgExtractChars"]
                txt = salience_extract_lines(str(m.get("text") or ""), max_chars=cap)
                if txt:
                    m_lines.append(f"[{who}]: {txt}")
            if len(m_lines) > 1:
                parts.append("\n\n".join(m_lines))

    joined = _redact_secrets("\n\n".join(p for p in parts if p.strip()))
    if len(joined) > eff_max_chars:
        head = int(eff_max_chars * 0.35)
        tail = eff_max_chars - head - 36
        joined = joined[:head] + "\n…[中段增量按预算折叠]…\n" + joined[-tail:]
    return joined, new_call_keys, max_seq


def _collect_unclipped_anchor_source(run: dict[str, Any], new_call_keys: list[str], delta_text: str) -> str:
    """收集未经截断的本纪元原始产出用于真实保真度锚点提取（防止截断后再自测产生虚假高分）。"""
    parts: list[str] = [delta_text]
    calls = run.get("calls") or {}
    for ck in new_call_keys[-12:]:
        out = strip_thinking_noise(str((calls.get(ck) or {}).get("output") or ""))
        if out:
            parts.append(out[:14000])
    combined = "\n\n".join(parts)
    return combined[:120000]


def _resolve_fallback_room_provider(board: Any, run: dict[str, Any]) -> dict[str, Any] | None:
    """当未单独配置 compress provider 时，回退复用房间主理人或执行专家的 API provider，避免直接退化为纯规则提炼。"""
    openai_store = getattr(getattr(board, "runner", None), "openai_store", None)
    if openai_store is None:
        return None
    team = run.get("team") if isinstance(run.get("team"), dict) else {}
    room = run.get("room") if isinstance(run.get("room"), dict) else {}
    candidate_ids: list[str] = []
    lead_id = str(room.get("leadId") or "")
    if lead_id and lead_id in team:
        candidate_ids.append(lead_id)
    for eid in team:
        if eid not in candidate_ids:
            candidate_ids.append(eid)
    for eid in candidate_ids:
        exp = team.get(eid) or {}
        if str(exp.get("backend") or "api") != "api":
            continue
        pid = str(exp.get("providerId") or "").strip()
        if not pid:
            continue
        try:
            prov = openai_store.get_provider(pid, include_secret=True)
        except Exception:
            prov = None
        if isinstance(prov, dict):
            url = str(prov.get("baseUrl") or "").strip().lower()
            if url.startswith("http://") or url.startswith("https://"):
                return dict(prov)
    return None


def _deterministic_extract_structured(
    run: dict[str, Any],
    prev: dict[str, Any],
    delta_text: str,
    new_call_keys: list[str],
    budgets: dict[str, int],
    archive_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Tier 1 确定性科研级九维提炼：从台账/审计/专家产出/表格/SQL中提取核心结论、研究过程、公式规格、文档指针与分级事实。"""
    new_conclusions: list[str] = []
    new_process: list[str] = []
    new_formulas: list[str] = []
    new_pointers: list[str] = []
    new_facts: list[str] = []
    new_decisions: list[str] = []
    new_rejected: list[str] = []
    new_open: list[str] = []
    new_risks: list[str] = []

    if isinstance(archive_doc, dict) and archive_doc.get("archiveId"):
        aid = str(archive_doc["archiveId"])
        rel_p = str(archive_doc.get("mirrorRelPath") or archive_doc.get("relPath") or "")
        for sp in (archive_doc.get("sectionPointers") or [])[:12]:
            if isinstance(sp, dict) and sp.get("pointer"):
                new_pointers.append(str(sp["pointer"]))
        if not new_pointers and rel_p:
            new_pointers.append(f"archive:{aid}#L1-L{max(1, int(archive_doc.get('lineCount') or 1))} ({rel_p})")

    ledger = run.get("ledger") if isinstance(run.get("ledger"), dict) else {}
    new_facts.extend(str(x) for x in (ledger.get("facts") or []) if str(x).strip())
    new_decisions.extend(str(x) for x in (ledger.get("decisions") or []) if str(x).strip())
    new_open.extend(str(x) for x in (ledger.get("openQuestions") or []) if str(x).strip())
    new_risks.extend(str(x) for x in (ledger.get("assumptions") or []) if str(x).strip())

    review = run.get("review") if isinstance(run.get("review"), dict) else {}
    if review:
        verdict = str(review.get("verdict") or "").strip()
        if verdict:
            new_decisions.append(f"独立审计裁定：{verdict}")
            new_conclusions.append(f"[独立审计裁定] {verdict}")
        for f in review.get("findings") or []:
            fs = str(f).strip()
            if fs:
                new_facts.append(f"[审计:{verdict or 'REVIEW'}] {fs}")
                if any(k in fs for k in ("不通过", "不予放行", "REJECT", "失败", "不成立")):
                    new_rejected.append(fs)
        for lim in review.get("limitations") or []:
            if str(lim).strip():
                new_risks.append(str(lim).strip())

    calls = run.get("calls") or {}
    scan_sources: list[str] = []
    for ck in new_call_keys:
        out = strip_thinking_noise(str((calls.get(ck) or {}).get("output") or ""))
        if out:
            scan_sources.append(out)
    scan_sources.append(delta_text)

    concl_kw = ("核心结论", "最终结论", "阶段结论", "总体自检", "结论：", "结论:", "可支撑", "不可支撑", "引用强度")
    proc_kw = ("假设", "实验", "样本外", "样本内", "Purged", "K-Fold", "Embargo", "切分", "验证", "复算", "回测", "对照", "证伪", "推导")
    form_kw = ("SELECT ", "FROM ", "WHERE ", "GROUP BY", "E[", "Sharpe", "DSR", "fill_rate", "costBps", "净期望", "滑点", "手续费", "公式")
    fact_kw = ("[实测]", "[日志]", "[代码推断]", "实测", "通过", "A级", "B级", "C级", "已核实", "结论", "可用引用强度")
    dec_kw = ("决定", "裁定", "不予放行", "予以放行", "必须", "禁止", "不得", "维持", "二选一", "采用", "红线")
    rej_kw = ("排除", "废弃", "不可行", "否决", "不通过", "不成立", "REJECT", "不得表述为", "不得改写为", "shift(-", "center=True", "未来函数")
    open_kw = ("未验证", "缺口", "阻塞", "待核实", "需请", "提供", "P0", "G1", "待补齐", "无证据")
    risk_kw = ("风险", "局限", "不足", "缺失", "未覆盖", "隐患", "样本不足", "脆弱假设")

    for src in scan_sources:
        for blk_kind, blk_txt in _split_semantic_blocks(src, max_block_chars=600):
            if blk_kind == "code":
                first_body = " ".join(ln.strip() for ln in blk_txt.splitlines() if not ln.strip().startswith("```"))[:420]
                if first_body and any(k in first_body.upper() for k in ("SELECT ", "FROM ", "DEF ", "RETURN ", "SHARPE", "SHIFT(", "E[")):
                    new_formulas.append(first_body)
        for raw_ln in src.splitlines():
            ln = raw_ln.strip()
            if len(ln) < 8 or ln.startswith("## 锚定工作记忆") or ln.startswith("---"):
                continue
            if re.fullmatch(r"[\|\s:-]+", ln):
                continue
            clean_ln = re.sub(r"^\s*[-*]\s*", "", ln)
            if len(clean_ln) > 440:
                clean_ln = clean_ln[:439] + "…"
            if any(k in clean_ln for k in concl_kw):
                new_conclusions.append(clean_ln)
            if any(k in clean_ln for k in proc_kw):
                new_process.append(clean_ln)
            if any(k in clean_ln for k in form_kw) or _FORMULA_RE.search(clean_ln):
                new_formulas.append(clean_ln)
            for pm in _DOC_PTR_RE.finditer(clean_ln):
                ptr_val = pm.group(0).strip()
                if len(ptr_val) >= 5:
                    new_pointers.append(ptr_val)
            if any(k in clean_ln for k in rej_kw):
                new_rejected.append(clean_ln)
            if any(k in clean_ln for k in dec_kw):
                new_decisions.append(clean_ln)
            if any(k in clean_ln for k in open_kw) or clean_ln.endswith(("?", "？")):
                new_open.append(clean_ln)
            if any(k in clean_ln for k in risk_kw):
                new_risks.append(clean_ln)
            if any(k in clean_ln for k in fact_kw) or (_METRIC_RE.search(clean_ln) and (_SNAKE_ID_RE.search(clean_ln) or "|" in clean_ln)):
                new_facts.append(clean_ln)

    tasks = run.get("tasks") or []
    results = run.get("results") or {}
    pending_tasks = [str(t.get("id") or "") for t in tasks if isinstance(t, dict) and str(t.get("id") or "") not in results]
    active_tail = f"；待完成子任务={','.join(pending_tasks[:6])}" if pending_tasks else ""
    return {
        "goalAndScope": str(prev.get("goalAndScope") or run.get("objective") or "")[:360],
        "summary": salience_extract_lines(delta_text, max_chars=budgets["summaryMaxChars"]),
        "coreConclusions": _clean_items(new_conclusions + list(prev.get("coreConclusions") or []), 14),
        "researchProcess": _clean_items(new_process + list(prev.get("researchProcess") or []), 16),
        "formulasAndSpecs": _clean_items(new_formulas + list(prev.get("formulasAndSpecs") or []), 16, max_len=520),
        "documentPointers": _clean_items(new_pointers + list(prev.get("documentPointers") or []), 20, max_len=320),
        "verifiedFacts": _clean_items(new_facts + list(prev.get("verifiedFacts") or []), 24),
        "decisions": _clean_items(new_decisions + list(prev.get("decisions") or []), 16),
        "rejectedPaths": _clean_items(new_rejected + list(prev.get("rejectedPaths") or []), 12),
        "activeState": f"阶段={run.get('phase') or 'execute'}；已完成 {len(results)}/{len(tasks)} 个子任务{active_tail}",
        "openQuestions": _clean_items(new_open + list(prev.get("openQuestions") or []), 12),
        "risks": _clean_items(new_risks + list(prev.get("risks") or []), 12),
    }


def _extract_json_dict(raw: str) -> dict[str, Any] | None:
    s = strip_thinking_noise(raw)
    if not s:
        return None
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start, end = s.find("{"), s.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def compact_anchored_state(
    board: Any,
    store: Any,
    run: dict[str, Any],
    *,
    mode: str = "balanced",
    prefs: dict[str, Any] | None = None,
    focus_note: str = "",
    allow_llm: bool = True,
    llm_timeout_sec: float = 45.0,
    complete_fn: Callable[[list[dict[str, str]]], str] | None = None,
    archive_doc: dict[str, Any] | None = None,
    progress_cb: Callable[[str, int, str, dict[str, Any] | None], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """执行单轮锚定增量压缩（ATC v3）：科研九维提炼、无损档案行号指针绑定、流式进度反馈与真保真度回补。"""
    t0 = time.monotonic()
    from .collaboration_memory import _resolve_compressor_provider_secret, resolve_compressor_info

    def _p(stage: str, pct: int, msg: str, extra: dict[str, Any] | None = None) -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, pct, msg, extra)
            except Exception:
                pass

    info = resolve_compressor_info(board, store=store, prefs=prefs)
    eff_mode = mode if mode in ("compact", "balanced", "detailed") else info.get("mode", "balanced")
    budgets = compute_compaction_budgets(run, mode=eff_mode)

    prev = run.get("compactedContext") if isinstance(run.get("compactedContext"), dict) else {}
    delta_text, new_call_keys, max_seq = build_compaction_delta(run, store, prev, budgets=budgets)
    if not delta_text.strip():
        delta_text = str(run.get("objective") or "")[:2000]

    anchor_source = _collect_unclipped_anchor_source(run, new_call_keys, delta_text)
    rich_anchors = extract_rich_anchors(anchor_source)
    anchor_strs = [f"{a['kind']}: {a['text']}" for a in rich_anchors[:44]]
    _p(
        "anchors",
        38,
        f"已锁定 {len(rich_anchors)} 个高价值科研/代码锚点（公式·指标·SQL·证据等级·路径）",
        {"anchorCount": len(rich_anchors), "rawChars": len(anchor_source)},
    )

    extracted: dict[str, Any] | None = None
    used_backend = "deterministic"
    used_model = "atc-salience-v3"
    fallback_reason = ""

    arch_hint = ""
    if isinstance(archive_doc, dict) and archive_doc.get("archiveId"):
        ptr_preview = [str(sp.get("pointer") or "") for sp in (archive_doc.get("sectionPointers") or [])[:10] if isinstance(sp, dict) and sp.get("pointer")]
        if ptr_preview:
            arch_hint = "\n本次已生成的无损原文档案章节指针（请在 documentPointers 中优先引用对应行段）：\n" + "\n".join(f"- {p}" for p in ptr_preview)

    focus_line = f"\n重点保留说明：{focus_note.strip()}" if str(focus_note or "").strip() else ""
    messages = [
        {"role": "system", "content": _COMPACTION_SYSTEM_PROMPT},
        {"role": "user", "content": f"压缩档位：{eff_mode}。{focus_line}{arch_hint}\n\n请合并以下上下文：\n{delta_text}"},
    ]

    if complete_fn is not None:
        try:
            _p("distill", 50, "正在执行自定义压缩器九维无损提炼…", None)
            parsed = _extract_json_dict(complete_fn(messages))
            if parsed:
                extracted = parsed
                used_backend = "custom"
                used_model = str(info.get("model") or "custom-compactor")
        except Exception as exc:
            fallback_reason = str(exc)[:180]
    elif allow_llm and info.get("backend") in ("api", "auto", "structural"):
        provider = None
        if info.get("backend") == "api":
            provider = _resolve_compressor_provider_secret(board, info.get("providerId") or "")
        if provider is None and info.get("backend") != "instant":
            provider = _resolve_fallback_room_provider(board, run)
        if provider:
            try:
                max_tok = max(4096, min(8192, context_compressor.compression_output_budget(provider, eff_mode)))
                model_label = str(provider.get("model") or info.get("model") or "API")
                streamed_chars = 0
                thought_chars = 0
                last_tick = [0.0]

                def _on_compact_thought(chunk: str) -> None:
                    nonlocal thought_chars
                    _check_cancelled(cancel_event)
                    thought_chars += len(chunk or "")
                    now_m = time.monotonic()
                    if (now_m - last_tick[0]) >= 0.2:
                        last_tick[0] = now_m
                        dyn_pct = min(56, 45 + int(min(11, thought_chars / 120)))
                        _p(
                            "distill",
                            dyn_pct,
                            f"ATC v3+ 压缩模型深度推理中（{model_label} · 已思考 {thought_chars:,} 字）…",
                            {"streamedChars": streamed_chars, "thoughtChars": thought_chars, "model": model_label},
                        )

                def _on_compact_delta(chunk: str) -> None:
                    nonlocal streamed_chars
                    _check_cancelled(cancel_event)
                    streamed_chars += len(chunk or "")
                    now_m = time.monotonic()
                    if (now_m - last_tick[0]) >= 0.15:
                        last_tick[0] = now_m
                        dyn_pct = min(84, 52 + int(min(32, streamed_chars / 55)))
                        _p(
                            "distill",
                            dyn_pct,
                            f"ATC v3+ 正在流式提炼核心结论、研究过程与公式指针（{model_label} · 已生成 {streamed_chars:,} 字）…",
                            {"streamedChars": streamed_chars, "thoughtChars": thought_chars, "model": model_label},
                        )

                _p("distill", 45, f"正在调用 {model_label} 执行 ATC v3+ 九维科研无损提炼…", {"model": model_label, "streamedChars": 0})
                res = openai_api.stream_chat_completion(
                    provider,
                    messages,
                    max_tokens=max_tok,
                    timeout_sec=max(8.0, float(llm_timeout_sec)),
                    on_delta=_on_compact_delta,
                    on_thought=_on_compact_thought,
                    cancel_event=cancel_event,
                )
                _check_cancelled(cancel_event)
                parsed = _extract_json_dict(str(res.get("text") or res.get("content") or ""))
                if parsed:
                    extracted = parsed
                    used_backend = "api"
                    used_model = str(res.get("model") or provider.get("model") or info.get("model") or "")
                else:
                    fallback_reason = "压缩模型未返回有效 JSON，已自动切换 ATC v3 确定性科研提炼"
            except Exception as exc:
                fallback_reason = str(exc)[:180]
        else:
            _p("distill", 62, "未配置在线压缩 API，正在执行 ATC v3 块感知确定性科研提炼…", {"model": used_model})
    else:
        _p("distill", 62, "正在执行 ATC v3 块感知确定性科研提炼（完整保护 Markdown 表与 SQL/公式）…", {"model": used_model})

    # 原生滑动尾窗保护（对标 Claude Code Protected Tail）：同时保护近期群聊消息与本 run 最新完成的专家调用产物
    tail_buf: list[str] = []
    team = run.get("team") or {}
    if store is not None and run.get("roomId"):
        try:
            recent = [m for m in (store.messages(run["roomId"], tail=True, limit=24) or []) if m.get("sender") != "system"]
            for m in recent[-budgets["tailItems"]:]:
                txt = salience_extract_lines(str(m.get("text") or ""), max_chars=budgets["tailItemChars"])
                if txt:
                    who = "用户" if m.get("sender") == "user" else str((team.get(m.get("sender")) or {}).get("name") or m.get("sender") or "")
                    tail_buf.append(f"[{who}]: {txt}")
        except Exception:
            pass
    # 若群聊消息不足，补充本 run 最近 2 次专家调用产出，确保 t12 能直接看到 t11 的核心结论/表格
    if new_call_keys:
        calls = run.get("calls") or {}
        for ck in new_call_keys[-2:]:
            cval = calls.get(ck) or {}
            out = strip_thinking_noise(str(cval.get("output") or ""))
            if not out:
                continue
            exp_name = str((team.get(cval.get("expertId")) or {}).get("name") or cval.get("expertId") or ck)
            snippet = salience_extract_lines(out, max_chars=budgets["tailItemChars"])
            entry = f"[调用 {ck} · {exp_name}]: {snippet}"
            if _norm_key(snippet[:80]) not in {_norm_key(t[:80]) for t in tail_buf}:
                tail_buf.append(entry)
    tail_buf = tail_buf[-max(4, budgets["tailItems"]):]

    det_struct = _deterministic_extract_structured(run, prev, delta_text, new_call_keys, budgets, archive_doc=archive_doc)
    if extracted is None:
        extracted = det_struct

    next_epoch = int(run.get("compactionEpoch") or 0) + 1
    covered = list(dict.fromkeys(list(prev.get("compactedCallKeys") or []) + new_call_keys))[-200:]
    # 新鲜度优先合并（新纪元在前，旧纪元在后），避免旧纪元塞满配额挤掉最新事实与裁定
    state_obj: dict[str, Any] = {
        "epoch": next_epoch,
        "algorithm": "atc-v3-lossless-pointer",
        "goalAndScope": _redact_secrets(str(extracted.get("goalAndScope") or prev.get("goalAndScope") or run.get("objective") or "").strip())[:400],
        "summary": _redact_secrets(str(extracted.get("summary") or det_struct["summary"] or "").strip())[: budgets["summaryMaxChars"]],
        "coreConclusions": _clean_items(
            (extracted.get("coreConclusions") if isinstance(extracted.get("coreConclusions"), list) else [])
            + det_struct["coreConclusions"]
            + (prev.get("coreConclusions") or []),
            14,
        ),
        "researchProcess": _clean_items(
            (extracted.get("researchProcess") if isinstance(extracted.get("researchProcess"), list) else [])
            + det_struct["researchProcess"]
            + (prev.get("researchProcess") or []),
            16,
        ),
        "formulasAndSpecs": _clean_items(
            (extracted.get("formulasAndSpecs") if isinstance(extracted.get("formulasAndSpecs"), list) else [])
            + det_struct["formulasAndSpecs"]
            + (prev.get("formulasAndSpecs") or []),
            16,
            max_len=520,
        ),
        "documentPointers": _clean_items(
            det_struct["documentPointers"][:6]
            + (extracted.get("documentPointers") if isinstance(extracted.get("documentPointers"), list) else [])
            + det_struct["documentPointers"][6:]
            + (prev.get("documentPointers") or []),
            20,
            max_len=320,
        ),
        "verifiedFacts": _clean_items(
            (extracted.get("verifiedFacts") if isinstance(extracted.get("verifiedFacts"), list) else [])
            + det_struct["verifiedFacts"]
            + (prev.get("verifiedFacts") or []),
            24,
        ),
        "decisions": _clean_items(
            (extracted.get("decisions") if isinstance(extracted.get("decisions"), list) else [])
            + det_struct["decisions"]
            + (prev.get("decisions") or []),
            16,
        ),
        "rejectedPaths": _clean_items(
            (extracted.get("rejectedPaths") if isinstance(extracted.get("rejectedPaths"), list) else [])
            + det_struct["rejectedPaths"]
            + (prev.get("rejectedPaths") or []),
            12,
        ),
        "activeState": _redact_secrets(str(extracted.get("activeState") or det_struct["activeState"] or "").strip())[:600],
        "openQuestions": _clean_items(
            (extracted.get("openQuestions") if isinstance(extracted.get("openQuestions"), list) else det_struct["openQuestions"]),
            12,
        ),
        "risks": _clean_items(
            (extracted.get("risks") if isinstance(extracted.get("risks"), list) else [])
            + det_struct["risks"]
            + (prev.get("risks") or []),
            12,
        ),
        "entityAnchors": _clean_items(anchor_strs + list(prev.get("entityAnchors") or []), 48, max_len=220),
        "tailBuffer": tail_buf,
        "compactedCallKeys": covered,
        "compactedUpToSeq": max_seq,
        "model": used_model,
        "backend": used_backend,
        "fallbackReason": fallback_reason,
    }
    if isinstance(archive_doc, dict) and archive_doc.get("archiveId"):
        state_obj["archiveDoc"] = {
            k: archive_doc.get(k)
            for k in ("archiveId", "relPath", "mirrorRelPath", "lineCount", "rawChars", "upToSeq", "epoch", "sectionCount", "kbChunks", "createdAt", "sectionPointers")
            if k in archive_doc
        }

    _check_cancelled(cancel_event)
    _p("verify", 88, "正在执行跨源真保真度校验与缺失公式/指标确定性回补…", None)
    rendered = render_compacted_working_block(state_obj, max_chars=budgets["renderMaxChars"])
    fidelity = validate_rich_fidelity(anchor_source, rendered, mode=eff_mode)
    missing_high = [
        m for m in (fidelity.get("missingFacts") or [])
        if m.get("kind") in ("formula", "doc_ptr", "path", "route", "metric", "identifier", "verdict", "error")
    ]
    if missing_high:
        formula_bf = [m["text"] for m in missing_high if m.get("kind") == "formula"]
        ptr_bf = [m["text"] for m in missing_high if m.get("kind") in ("doc_ptr", "path")]
        if formula_bf:
            state_obj["formulasAndSpecs"] = _clean_items(formula_bf + state_obj["formulasAndSpecs"], 18, max_len=520)
        if ptr_bf:
            state_obj["documentPointers"] = _clean_items(state_obj["documentPointers"] + ptr_bf, 22, max_len=320)
        backfill = [f"{m['kind']}: {m['text']}" for m in missing_high]
        state_obj["entityAnchors"] = _clean_items(backfill + state_obj["entityAnchors"], 52, max_len=220)
        rendered = render_compacted_working_block(state_obj, max_chars=int(budgets["renderMaxChars"] * 1.12))
        fidelity = validate_rich_fidelity(anchor_source, rendered, mode=eff_mode)

    carryover_tokens = max(64, context_compressor.estimate_tokens(rendered))
    state_obj["renderedText"] = rendered
    state_obj["carryoverTokens"] = carryover_tokens
    state_obj["fidelity"] = fidelity
    state_obj["durationMs"] = int(round((time.monotonic() - t0) * 1000))
    state_obj["updatedAt"] = time.time()
    return state_obj


def repack_prompt_with_compaction(prompt: str, compacted_ctx: dict[str, Any], target_chars: int) -> str:
    """在保留用户核心目标头部、当前指令尾部与输出契约的前提下，对超长提示词进行紧凑重打包。"""
    body = str(prompt or "")
    if len(body) <= target_chars:
        return body
    head_anchor = ""
    if "【任务焦点红线】" in body or "用户任务：" in body:
        head_anchor = body[: min(len(body), max(240, int(target_chars * 0.20)))].strip()
    head_len = len(head_anchor) + (2 if head_anchor else 0)
    header_lbl = "## 当前指令与输出契约\n"
    block_budget = max(300, int((target_chars - head_len) * 0.35))
    block = render_compacted_working_block(compacted_ctx, max_chars=block_budget)
    if not block:
        return salience_extract_lines(body, max_chars=target_chars)
    block_len = len(block) + 2
    tail_budget = max(320, target_chars - head_len - block_len - len(header_lbl))
    tail = body[-tail_budget:]
    parts = [p for p in (head_anchor, block, f"{header_lbl}{tail}") if p]
    return "\n\n".join(parts)[:target_chars]


def _safe_slug(val: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(val or "").strip()).strip("-.")
    return cleaned[:72] or fallback


def _archive_base_dir(board: Any) -> Path | None:
    bdir = getattr(board, "dir", None) if board is not None else None
    if bdir:
        return Path(bdir) / "compaction_archives"
    storage = getattr(board, "storage", None) if board is not None else None
    db_path = getattr(storage, "db_path", None) if storage is not None else None
    if db_path:
        return Path(db_path).parent / "compaction_archives"
    return None


def write_lossless_compaction_archive(
    board: Any,
    store: Any,
    room: dict[str, Any] | None,
    run: dict[str, Any] | None,
    *,
    epoch: int = 1,
    trigger: str = "manual",
) -> tuple[dict[str, Any] | None, str]:
    """生成 100% 不截断的无损研究原文档案 (.md)，记录每个专家调用、表格、SQL 与原始对话的精确行号范围。"""
    room_obj = room if isinstance(room, dict) else {}
    room_id = str(room_obj.get("id") or (run or {}).get("roomId") or "").strip()
    raw_team = run.get("team") if isinstance(run, dict) else None
    team: dict[str, Any] = raw_team if isinstance(raw_team, dict) else {}
    if not team and store is not None:
        try:
            team = {str(e.get("id") or ""): e for e in (store.list("expert", include_archived=True) or []) if isinstance(e, dict)}
        except Exception:
            team = {}

    now_ts = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now_ts))
    digest_seed = f"{room_id}:{ (run or {}).get('id') or '' }:{epoch}:{now_ts}"
    short_h = hashlib.sha256(digest_seed.encode("utf-8")).hexdigest()[:8]
    archive_id = f"cmp-e{max(1, int(epoch))}-{stamp}-{short_h}"
    safe_room = _safe_slug(room_id, "room")
    rel_path = f"compaction_archives/{safe_room}/{archive_id}.md"

    doc_lines: list[str] = []
    sections: list[dict[str, Any]] = []

    def _append_section(sec_id: str, sec_kind: str, title: str, body_text: str) -> None:
        clean_body = _redact_secrets(str(body_text or "").rstrip())
        if not clean_body:
            return
        start_ln = len(doc_lines) + 1
        doc_lines.append(f"## {title}")
        doc_lines.extend(clean_body.splitlines())
        end_ln = len(doc_lines)
        doc_lines.append("")
        sections.append(
            {
                "id": sec_id[:80],
                "kind": sec_kind,
                "title": title[:160],
                "startLine": start_ln,
                "endLine": end_ln,
            }
        )

    room_name = str(room_obj.get("name") or room_id[:12] or "协作群聊")
    doc_lines.extend(
        [
            f"# 无损科研与多Agent协作原文档案 · {room_name}",
            f"- 档案编号 (`archiveId`): `{archive_id}`",
            f"- 群聊 ID: `{room_id}` | 触发方式: `{trigger}` | 压缩纪元: `E{max(1, int(epoch))}`",
            f"- 归档时间: `{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_ts))}`",
            "- 说明: 本文档 100% 完整保存压缩前的原始研究目标、台账、全部专家调用产出（含完整 Markdown 表格、SQL、公式与代码）及群聊对话，供人类研究员审阅与 Agent 按 `#Lstart-Lend` 行号指针精准调阅。",
            "",
        ]
    )

    if isinstance(run, dict):
        obj = str(run.get("objective") or "").strip()
        if obj:
            _append_section("objective", "objective", "1. 原始任务目标与验收边界", obj)
        ledger = run.get("ledger") if isinstance(run.get("ledger"), dict) else {}
        if any(ledger.get(k) for k in ("intent", "facts", "decisions", "assumptions", "openQuestions")):
            l_buf: list[str] = []
            if ledger.get("intent"):
                l_buf.append("意图：" + str(ledger["intent"]))
            for lbl, k in (("已核实事实", "facts"), ("已确认决策", "decisions"), ("前置假设", "assumptions"), ("待解疑问", "openQuestions")):
                vals = ledger.get(k)
                if isinstance(vals, (list, tuple)) and vals:
                    l_buf.append(f"### {lbl}\n" + "\n".join(f"- {v}" for v in vals))
            if l_buf:
                _append_section("ledger", "ledger", "2. 结构化任务台账", "\n\n".join(l_buf))

        calls = run.get("calls")
        if isinstance(calls, dict):
            for idx, (ck, raw_cval) in enumerate(calls.items(), start=1):
                cval = raw_cval if isinstance(raw_cval, dict) else {}
                out = strip_thinking_noise(str(cval.get("output") or ""))
                if not out:
                    continue
                exp_id = str(cval.get("expertId") or "")
                exp_meta = team.get(exp_id)
                exp_name = str((exp_meta.get("name") if isinstance(exp_meta, dict) else "") or exp_id or ck)
                _append_section(f"call:{ck}", "call", f"专家调用产出 [{idx}] · {ck}（{exp_name}）", out)

        review = run.get("review") if isinstance(run.get("review"), dict) else {}
        if review:
            r_buf = [f"- 裁定 (`verdict`): `{review.get('verdict', '')}`"]
            findings = review.get("findings")
            if isinstance(findings, (list, tuple)):
                for f in findings:
                    r_buf.append(f"- 审计发现: {f}")
            limitations = review.get("limitations")
            if isinstance(limitations, (list, tuple)):
                for lim in limitations:
                    r_buf.append(f"- 审计局限: {lim}")
            _append_section("review", "review", "独立审计完整记录", "\n".join(r_buf))

    max_seq = 0
    if store is not None and room_id:
        try:
            # 读取最多 200 条历史群聊消息（不截断单条消息中的长表、SQL与公式）
            msgs = store.messages(room_id, tail=True, limit=200) or []
            if msgs:
                max_seq = max(int(m.get("seq") or 0) for m in msgs)
            dialog = [m for m in msgs if m.get("sender") != "system" and str(m.get("text") or "").strip()]
            if dialog:
                d_lines: list[str] = []
                for m in dialog:
                    seq_n = int(m.get("seq") or 0)
                    sender = str(m.get("sender") or "")
                    who = "用户" if sender == "user" else ("人工验收" if sender == "operator" else str((team.get(sender) or {}).get("name") or sender))
                    txt = strip_thinking_noise(str(m.get("text") or ""))
                    if txt:
                        d_lines.append(f"### [seq #{seq_n}] {who}\n{txt}")
                if d_lines:
                    _append_section("dialogue", "dialogue", "群聊完整原始对话流（100% 不截断）", "\n\n".join(d_lines))
        except Exception:
            pass

    full_markdown = "\n".join(doc_lines).strip() + "\n"
    total_lines = full_markdown.count("\n")

    mirror_rel_path = ""
    proj_id = str(room_obj.get("projectId") or "").strip()
    if proj_id and board is not None and hasattr(board, "storage") and hasattr(board.storage, "get_project"):
        try:
            proj = board.storage.get_project(proj_id) or {}
            root_p = Path(str(proj.get("rootPath") or ""))
            if root_p.is_absolute() and root_p.is_dir():
                mirror_rel = Path(".allharness") / "compaction_archives" / safe_room / f"{archive_id}.md"
                target_mirror = root_p / mirror_rel
                target_mirror.parent.mkdir(parents=True, exist_ok=True)
                target_mirror.write_text(full_markdown, encoding="utf-8")
                mirror_rel_path = str(mirror_rel).replace("\\", "/")
        except Exception:
            mirror_rel_path = ""

    display_path = mirror_rel_path or rel_path
    for sp in sections:
        sp["pointer"] = f"archive:{archive_id}#L{sp['startLine']}-L{sp['endLine']} ({display_path} · {sp['title'][:48]})"

    base_dir = _archive_base_dir(board)
    saved_abs = ""
    if base_dir is not None:
        try:
            out_file = base_dir / safe_room / f"{archive_id}.md"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(full_markdown, encoding="utf-8")
            saved_abs = str(out_file)
            meta_file = base_dir / safe_room / f"{archive_id}.meta.json"
            meta_file.write_text(
                json.dumps(
                    {
                        "archiveId": archive_id,
                        "roomId": room_id,
                        "epoch": max(1, int(epoch)),
                        "relPath": rel_path,
                        "mirrorRelPath": mirror_rel_path,
                        "lineCount": total_lines,
                        "rawChars": len(full_markdown),
                        "upToSeq": max_seq,
                        "createdAt": now_ts,
                        "sections": sections,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            with _ARCHIVE_CACHE_LOCK:
                _ARCHIVE_META_CACHE.pop(str(base_dir / safe_room), None)
        except Exception:
            saved_abs = ""

    if not saved_abs and not mirror_rel_path:
        return None, full_markdown[:60000]

    archive_meta = {
        "archiveId": archive_id,
        "roomId": room_id,
        "epoch": max(1, int(epoch)),
        "relPath": rel_path,
        "mirrorRelPath": mirror_rel_path,
        "lineCount": total_lines,
        "rawChars": len(full_markdown),
        "upToSeq": max_seq,
        "sectionCount": len(sections),
        "sectionPointers": sections[:20],
        "createdAt": now_ts,
    }
    return archive_meta, full_markdown[:60000]


_ARCHIVE_CACHE_LOCK = threading.RLock()
_ARCHIVE_IO_POOL: ThreadPoolExecutor | None = None
_ARCHIVE_META_CACHE: OrderedDict[str, tuple[tuple[Any, ...], dict[str, Any]]] = OrderedDict()
_ARCHIVE_OFFSET_CACHE: OrderedDict[str, tuple[tuple[int, int], tuple[int, array.array]]] = OrderedDict()
_ARCHIVE_META_MAX = 64
_ARCHIVE_OFFSET_MAX = 32


def _get_archive_io_pool() -> ThreadPoolExecutor:
    global _ARCHIVE_IO_POOL
    with _ARCHIVE_CACHE_LOCK:
        if _ARCHIVE_IO_POOL is None:
            workers = min(8, max(4, os.cpu_count() or 4))
            _ARCHIVE_IO_POOL = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mas-arch-io")
        return _ARCHIVE_IO_POOL


def _scan_chunk_newlines(args: tuple[str, int, int]) -> list[int]:
    path_str, start_off, end_off = args
    with open(path_str, "rb") as fp:
        fp.seek(start_off)
        buf = fp.read(end_off - start_off)
    hits: list[int] = []
    pos = 0
    while True:
        idx = buf.find(b"\n", pos)
        if idx < 0:
            break
        hits.append(start_off + idx)
        pos = idx + 1
    return hits


def _build_line_offsets_fast(path: Path, size: int) -> tuple[int, array.array, int]:
    if size <= 0:
        return 0, array.array("Q", [0]), 1
    n_chunks = 1 if size < 196608 else min(8, max(2, size // 131072))
    step = (size + n_chunks - 1) // n_chunks
    path_str = str(path)
    ranges = [(path_str, i * step, min(size, (i + 1) * step)) for i in range(n_chunks) if i * step < size]
    if len(ranges) > 1:
        chunk_hits = list(_get_archive_io_pool().map(_scan_chunk_newlines, ranges))
    else:
        chunk_hits = [_scan_chunk_newlines(ranges[0])]
    offsets = array.array("Q", [0])
    for hits in chunk_hits:
        for nl_pos in hits:
            nxt = nl_pos + 1
            if nxt < size:
                offsets.append(nxt)
    offsets.append(size)
    return len(offsets) - 1, offsets, len(ranges)


def _get_or_build_line_offsets(path: Path, mtime_ns: int, size: int) -> tuple[int, array.array, bool, int]:
    key = str(path)
    sig = (mtime_ns, size)
    with _ARCHIVE_CACHE_LOCK:
        hit = _ARCHIVE_OFFSET_CACHE.get(key)
        if hit and hit[0] == sig:
            _ARCHIVE_OFFSET_CACHE.move_to_end(key)
            return hit[1][0], hit[1][1], True, 1
    total_ln, offsets, workers_used = _build_line_offsets_fast(path, size)
    with _ARCHIVE_CACHE_LOCK:
        _ARCHIVE_OFFSET_CACHE[key] = (sig, (total_ln, offsets))
        _ARCHIVE_OFFSET_CACHE.move_to_end(key)
        while len(_ARCHIVE_OFFSET_CACHE) > _ARCHIVE_OFFSET_MAX:
            _ARCHIVE_OFFSET_CACHE.popitem(last=False)
    return total_ln, offsets, False, workers_used


def _read_single_archive_meta(args: tuple[str, str, str, int, int, float]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    room_dir_str, safe_room, aid, _mtime_ns, size, mtime_sec = args
    meta_p = Path(room_dir_str) / f"{aid}.meta.json"
    meta_obj: dict[str, Any] = {}
    if meta_p.is_file():
        try:
            meta_obj = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            meta_obj = {}
    entry = {
        "archiveId": aid,
        "epoch": int(meta_obj.get("epoch") or 0),
        "lineCount": int(meta_obj.get("lineCount") or 0),
        "rawChars": int(meta_obj.get("rawChars") or size),
        "relPath": str(meta_obj.get("relPath") or f"compaction_archives/{safe_room}/{aid}.md"),
        "mirrorRelPath": str(meta_obj.get("mirrorRelPath") or ""),
        "createdAt": float(meta_obj.get("createdAt") or mtime_sec),
    }
    sections = list(meta_obj.get("sections") or [])
    return entry, sections


def _load_room_archives_index_fast(room_dir: Path, safe_room: str) -> dict[str, Any]:
    entries: list[tuple[str, int, int, float]] = []
    with os.scandir(room_dir) as it:
        for de in it:
            if de.name.startswith("cmp-") and de.name.endswith(".md") and de.is_file():
                st = de.stat()
                entries.append((de.name[:-3], st.st_mtime_ns, st.st_size, st.st_mtime))
    entries.sort(key=lambda x: x[1], reverse=True)
    top = entries[:20]
    sig = tuple((aid, mt, sz) for aid, mt, sz, _ in top)
    cache_key = str(room_dir)
    with _ARCHIVE_CACHE_LOCK:
        hit = _ARCHIVE_META_CACHE.get(cache_key)
        if hit and hit[0] == sig:
            _ARCHIVE_META_CACHE.move_to_end(cache_key)
            return hit[1]
    if not top:
        res = {"archives": [], "sectionsById": {}, "fileMeta": {}}
        return res
    tasks = [(cache_key, safe_room, aid, mt, sz, m_sec) for aid, mt, sz, m_sec in top]
    if len(tasks) > 1:
        parsed = list(_get_archive_io_pool().map(_read_single_archive_meta, tasks))
    else:
        parsed = [_read_single_archive_meta(tasks[0])]
    archives_index: list[dict[str, Any]] = []
    sections_by_id: dict[str, list[dict[str, Any]]] = {}
    file_meta: dict[str, tuple[int, int]] = {}
    for (aid, mt, sz, _), (entry, secs) in zip(top, parsed):
        archives_index.append(entry)
        sections_by_id[aid] = secs
        file_meta[aid] = (mt, sz)
    res = {"archives": archives_index, "sectionsById": sections_by_id, "fileMeta": file_meta}
    with _ARCHIVE_CACHE_LOCK:
        _ARCHIVE_META_CACHE[cache_key] = (sig, res)
        _ARCHIVE_META_CACHE.move_to_end(cache_key)
        while len(_ARCHIVE_META_CACHE) > _ARCHIVE_META_MAX:
            _ARCHIVE_META_CACHE.popitem(last=False)
    return res


def _read_line_slice_fast(target_md: Path, offsets: array.array, total_ln: int, s_ln: int, e_ln: int) -> tuple[str, str]:
    if total_ln <= 0:
        return "", ""
    b_start = offsets[s_ln - 1]
    b_end = offsets[e_ln]
    with open(target_md, "rb") as fp:
        fp.seek(b_start)
        raw_bytes = fp.read(max(0, b_end - b_start))
    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    numbered = "\n".join(f"{s_ln + idx}: {ln}" for idx, ln in enumerate(lines))
    return numbered, "\n".join(lines)


def _search_chunk_lines(args: tuple[str, int, int, int, str, int]) -> list[dict[str, Any]]:
    path_str, b_start, b_end, start_ln, q_low, max_hits = args
    with open(path_str, "rb") as fp:
        fp.seek(b_start)
        raw_bytes = fp.read(max(0, b_end - b_start))
    hits: list[dict[str, Any]] = []
    for idx, line in enumerate(raw_bytes.decode("utf-8", errors="replace").splitlines()):
        if q_low in line.lower():
            hits.append({"line": start_ln + idx, "preview": line[:200]})
            if len(hits) >= max_hits:
                break
    return hits


def _search_archive_fast(target_md: Path, offsets: array.array, total_ln: int, query: str, limit: int = 80) -> list[dict[str, Any]]:
    q_low = str(query or "").strip().lower()
    if not q_low or total_ln <= 0:
        return []
    n_workers = 1 if total_ln < 1000 else min(8, max(2, total_ln // 1000))
    step = (total_ln + n_workers - 1) // n_workers
    path_str = str(target_md)
    tasks = []
    for i in range(n_workers):
        s_idx = i * step
        if s_idx >= total_ln:
            break
        e_idx = min(total_ln, (i + 1) * step)
        tasks.append((path_str, offsets[s_idx], offsets[e_idx], s_idx + 1, q_low, limit))
    if len(tasks) > 1:
        chunk_results = list(_get_archive_io_pool().map(_search_chunk_lines, tasks))
    else:
        chunk_results = [_search_chunk_lines(tasks[0])]
    merged: list[dict[str, Any]] = []
    for sub in chunk_results:
        for item in sub:
            merged.append(item)
            if len(merged) >= limit:
                return merged
    return merged


def read_lossless_compaction_archive(
    board: Any,
    room_id: str,
    archive_id: str = "",
    *,
    start_line: int = 1,
    end_line: int = 400,
    query: str = "",
) -> dict[str, Any]:
    """按精确行号区间多线程极速读取群聊的无损研究原文档案及章节目录（防路径穿越）。"""
    t0 = time.perf_counter()
    rid = str(room_id or "").strip()
    if not rid:
        raise ValueError("缺少 roomId")
    base_dir = _archive_base_dir(board)
    safe_room = _safe_slug(rid, "room")
    room_dir = (base_dir / safe_room) if base_dir is not None else None
    if room_dir is None or not room_dir.is_dir():
        return {"roomId": rid, "archiveId": "", "exists": False, "totalLines": 0, "content": "", "sections": [], "archives": []}

    idx_data = _load_room_archives_index_fast(room_dir, safe_room)
    archives_index = idx_data["archives"]
    if not archives_index:
        return {"roomId": rid, "archiveId": "", "exists": False, "totalLines": 0, "content": "", "sections": [], "archives": []}

    req_id = _safe_slug(archive_id, "") if archive_id else ""
    chosen_meta = next((a for a in archives_index if a["archiveId"] == req_id), None) if req_id else archives_index[0]
    if chosen_meta is None:
        raise ValueError("指定的无损原文档案不存在")

    chosen_id = chosen_meta["archiveId"]
    target_md = room_dir / f"{chosen_id}.md"
    mt_ns, file_sz = idx_data["fileMeta"].get(chosen_id, (0, 0))
    if mt_ns == 0:
        st_now = target_md.stat()
        mt_ns, file_sz = st_now.st_mtime_ns, st_now.st_size
    total_ln, offsets, cache_hit, workers_used = _get_or_build_line_offsets(target_md, mt_ns, file_sz)
    s_ln = max(1, min(max(1, total_ln), int(start_line or 1)))
    e_ln = max(s_ln, min(total_ln, min(s_ln + 799, int(end_line or (s_ln + 399)))))
    sliced, raw_slice = _read_line_slice_fast(target_md, offsets, total_ln, s_ln, e_ln)
    q_clean = str(query or "").strip()[:120]
    matches = _search_archive_fast(target_md, offsets, total_ln, q_clean) if q_clean else []

    return {
        "roomId": rid,
        "archiveId": chosen_id,
        "exists": True,
        "relPath": chosen_meta["relPath"],
        "mirrorRelPath": chosen_meta["mirrorRelPath"],
        "totalLines": total_ln,
        "startLine": s_ln,
        "endLine": e_ln,
        "hasMore": e_ln < total_ln,
        "content": sliced,
        "rawSlice": raw_slice,
        "sections": idx_data["sectionsById"].get(chosen_id, []),
        "archives": archives_index,
        "query": q_clean,
        "matches": matches,
        "readMs": round((time.perf_counter() - t0) * 1000.0, 2),
        "cacheHit": cache_hit,
        "workers": workers_used,
        "fileBytes": file_sz,
    }


def _collect_room_raw_transcript(store: Any, room_id: str, run: dict[str, Any] | None = None, max_chars: int = 48000) -> str:
    """Collect pre-compaction raw dialogue and expert outputs for Knowledge Base archival."""
    parts: list[str] = []
    raw_team = run.get("team") if isinstance(run, dict) else None
    team: dict[str, Any] = raw_team if isinstance(raw_team, dict) else {}
    if isinstance(run, dict):
        obj = str(run.get("objective") or "").strip()
        if obj:
            parts.append("## 任务目标\n" + obj[:2000])
        calls = run.get("calls")
        if isinstance(calls, dict):
            for ck, raw_cval in list(calls.items())[-14:]:
                cval = raw_cval if isinstance(raw_cval, dict) else {}
                out = strip_thinking_noise(str(cval.get("output") or ""))
                if not out:
                    continue
                exp_id = cval.get("expertId")
                exp_meta = team.get(exp_id)
                exp_name = str((exp_meta.get("name") if isinstance(exp_meta, dict) else "") or exp_id or ck)
                parts.append(f"### 调用 {ck}（{exp_name}）\n" + out[:6000])
    if store is not None and room_id:
        try:
            msgs = store.messages(room_id, tail=True, limit=100) or []
            dialog = [m for m in msgs if m.get("sender") != "system" and str(m.get("text") or "").strip()]
            if dialog:
                lines = ["## 群聊原始对话记录"]
                for m in dialog[-60:]:
                    sender = str(m.get("sender") or "")
                    who = "用户" if sender == "user" else str((team.get(sender) or {}).get("name") or sender)
                    txt = strip_thinking_noise(str(m.get("text") or ""))
                    if txt:
                        lines.append(f"[{who}]: {txt[:2400]}")
                if len(lines) > 1:
                    parts.append("\n\n".join(lines))
        except Exception:
            pass
    joined = _redact_secrets("\n\n".join(p for p in parts if p.strip()))
    return joined[:max_chars]


def execute_smart_compaction(
    service: Any,
    run: dict[str, Any],
    *,
    kind: str = "auto",
    trigger: str = "",
    mode: str = "",
    focus_note: str = "",
    prefs: dict[str, Any] | None = None,
    allow_llm: bool = True,
    preserve_terminal: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """对单次 run 执行 6 阶段实时进度广播、100%无损原文档案落盘、知识库索引、ATC v3+ 九维提炼与工作纪元滚动。"""
    _check_cancelled(cancel_event)
    run_id = str(run["id"])
    with service.lock:
        latest = service.store.get("run", run_id) or run
        snapshot = json.loads(json.dumps(latest, ensure_ascii=False))
        sync_compaction_fields(run, snapshot)

    room_id = str(snapshot.get("roomId") or "")
    prev_ctx = snapshot.get("compactedContext") if isinstance(snapshot.get("compactedContext"), dict) else {}
    prev_seq = int(prev_ctx.get("compactedUpToSeq") or 0)
    prev_carry = int(prev_ctx.get("carryoverTokens") or 0)
    room_window_tok = 0
    if room_id and hasattr(service.store, "room_context_stats"):
        try:
            delta_st = service.store.room_context_stats(room_id, after_seq=prev_seq)
            room_window_tok = (prev_carry + int(delta_st.get("estTokens") or 0)) if prev_seq > 0 else int(delta_st.get("estTokens") or 0)
        except Exception:
            room_window_tok = 0

    before_tokens = max(int(snapshot.get("reservedTokens") or 0), room_window_tok)
    before_calls = sum(1 for c in (snapshot.get("calls") or {}).values() if int((c or {}).get("epoch") or 0) == int(snapshot.get("compactionEpoch") or 0))
    next_ep = int(snapshot.get("compactionEpoch") or 0) + 1

    emit_compact_progress(
        service.board,
        room_id,
        run_id,
        "collect",
        10,
        f"正在扫描群聊增量记录与专家调用上下文（当前活跃窗口约 {before_tokens:,} tok）…",
        beforeTokens=before_tokens,
        compactionKind=kind,
    )

    room_obj = service.store.get("room", room_id) or snapshot.get("room") or {}
    emit_compact_progress(
        service.board,
        room_id,
        run_id,
        "archive",
        20,
        "正在生成 100% 不截断无损研究原文档案 (.md) 与精确行号指针…",
        beforeTokens=before_tokens,
    )
    archive_doc, full_archive_text = write_lossless_compaction_archive(
        service.board,
        service.store,
        room_obj,
        snapshot,
        epoch=next_ep,
        trigger=trigger or kind,
    )
    raw_archive_source = _collect_room_raw_transcript(service.store, room_id, snapshot) or full_archive_text

    kb_archive: dict[str, Any] | None = None
    try:
        from . import kb_curator
        arch_ref = str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or "")
        ptr_refs = [str(sp.get("pointer") or "") for sp in ((archive_doc or {}).get("sectionPointers") or [])[:8] if isinstance(sp, dict) and sp.get("pointer")]
        kb_archive = kb_curator.archive_compaction_raw_to_kb(
            service.board,
            room_obj,
            raw_text=raw_archive_source,
            compaction_epoch=next_ep,
            run_id=run_id,
            summary=focus_note or str(snapshot.get("objective") or "")[:180],
            extra_tags=[f"trigger:{trigger or kind}", "atc-v3"],
            archive_ref=arch_ref,
            file_refs=ptr_refs,
        )
        if archive_doc and kb_archive and kb_archive.get("chunks"):
            archive_doc["kbChunks"] = int(kb_archive["chunks"])
    except Exception:
        kb_archive = None
    try:
        from . import collaboration_hermes
        collaboration_hermes.index_compaction_archive(service.board, room_id, archive_doc, full_room_md)
    except Exception:
        pass

    emit_compact_progress(
        service.board,
        room_id,
        run_id,
        "archive",
        30,
        f"原文无损档案已落盘（{(archive_doc or {}).get('lineCount') or 0} 行"
        + (f" · 知识库索引 {kb_archive.get('chunks')} 片" if isinstance(kb_archive, dict) and kb_archive.get("chunks") else "")
        + "）",
        archiveId=(archive_doc or {}).get("archiveId") or "",
        archiveRelPath=(archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or "",
        kbChunks=int((kb_archive or {}).get("chunks") or 0),
    )

    def _on_inner_progress(st_name: str, st_pct: int, st_msg: str, st_extra: dict[str, Any] | None = None) -> None:
        emit_compact_progress(service.board, room_id, run_id, st_name, st_pct, st_msg, **(st_extra or {}))

    _check_cancelled(cancel_event)
    compacted_ctx = compact_anchored_state(
        service.board,
        service.store,
        snapshot,
        mode=mode or "balanced",
        prefs=prefs,
        focus_note=focus_note,
        allow_llm=allow_llm,
        llm_timeout_sec=45.0 if kind == "auto" else 60.0,
        archive_doc=archive_doc,
        progress_cb=_on_inner_progress,
        cancel_event=cancel_event,
    )
    _check_cancelled(cancel_event)
    if kb_archive:
        compacted_ctx["kbArchive"] = kb_archive
    # 仅覆盖本次压缩档案实际扫描到的 upToSeq，严禁盲目跨过后台压缩期间并发到达的新消息
    if archive_doc and int(archive_doc.get("upToSeq") or 0) > int(compacted_ctx.get("compactedUpToSeq") or 0):
        compacted_ctx["compactedUpToSeq"] = int(archive_doc["upToSeq"])

    after_tokens = int(compacted_ctx.get("carryoverTokens") or 0)
    reduction_pct = round(max(0.0, (1.0 - (after_tokens / max(1, before_tokens))) * 100.0), 1) if before_tokens > 0 else 0.0

    with service.lock:
        current = service.store.get("run", run_id) or run
        sync_compaction_fields(run, current)
        prev_epoch = int(current.get("compactionEpoch") or 0)
        new_epoch = prev_epoch + 1
        current["compactionEpoch"] = new_epoch
        if kind == "auto":
            current["autoCompactCount"] = int(current.get("autoCompactCount") or 0) + 1
        else:
            current["manualCompactCount"] = int(current.get("manualCompactCount") or 0) + 1
        current["lifetimeReservedTokens"] = max(int(current.get("lifetimeReservedTokens") or 0), before_tokens, int(current.get("reservedTokens") or 0))
        current["lifetimeCallCount"] = max(int(current.get("lifetimeCallCount") or 0), len(current.get("calls") or {}))
        inflight_resv = sum(
            max(0, int((v or {}).get("reservedTokens") or 0))
            for v in (current.get("inFlightMap") or {}).values()
            if isinstance(v, dict)
        )
        base_carry = min(after_tokens, max(64, int((current.get("room") or {}).get("tokenBudget") or 524288) // 4))
        current["reservedTokens"] = base_carry + inflight_resv
        current["needsManualCompact"] = False
        current["compactedContext"] = compacted_ctx
        if not preserve_terminal and current.get("status") == "failed" and (
            current.get("errorKind") in ("token_budget_compact_required", "token_budget")
            or "预算耗尽" in str(current.get("error") or "")
            or "token" in str(current.get("error") or "").lower()
        ):
            current["error"] = ""
            current["errorKind"] = ""

        hist_entry = {
            "epoch": new_epoch,
            "kind": kind,
            "trigger": trigger or kind,
            "beforeTokens": before_tokens,
            "afterTokens": after_tokens,
            "beforeCalls": before_calls,
            "reductionPct": reduction_pct,
            "fidelity": compacted_ctx.get("fidelity"),
            "model": compacted_ctx.get("model") or "",
            "backend": compacted_ctx.get("backend") or "",
            "durationMs": compacted_ctx.get("durationMs") or 0,
            "kbArchive": kb_archive,
            "archiveDoc": {
                k: (archive_doc or {}).get(k)
                for k in ("archiveId", "relPath", "mirrorRelPath", "lineCount", "rawChars", "sectionCount")
                if archive_doc and k in archive_doc
            } if archive_doc else None,
            "at": time.time(),
        }
        hist = list(current.get("compactionHistory") or [])
        hist.append(hist_entry)
        current["compactionHistory"] = hist[-MAX_COMPACTION_HISTORY:]
        saved = service.store.save("run", current)
        run.update(saved)

    snap = compaction_snapshot(saved)
    fid = compacted_ctx.get("fidelity") or {}
    tag = f"自动智能压缩 ({snap['autoCompactCount']}/{snap['maxAutoCompactions']})" if kind == "auto" else f"手动智能压缩 (第 {snap['manualCompactCount']} 次)"
    fact_n = (
        len(compacted_ctx.get("coreConclusions") or [])
        + len(compacted_ctx.get("verifiedFacts") or [])
        + len(compacted_ctx.get("decisions") or [])
    )
    proc_n = len(compacted_ctx.get("researchProcess") or []) + len(compacted_ctx.get("formulasAndSpecs") or [])
    fid_str = f" · 保真度 {fid.get('score')}%" if fid.get("factCount") else ""
    arch_id = str((archive_doc or {}).get("archiveId") or "")
    arch_str = f" · 无损原文档案 `{arch_id}`({(archive_doc or {}).get('lineCount') or 0}行)" if arch_id else ""
    kb_str = (
        f" · 知识库({kb_archive.get('projectKey')}, {kb_archive.get('chunks')}片)"
        if isinstance(kb_archive, dict) and kb_archive.get("chunks")
        else ""
    )
    dur_s = round((compacted_ctx.get("durationMs") or 0) / 1000.0, 2)
    msg = (
        f"⚡ {tag} [ATC v3 科研无损版]：{before_tokens:,} → {after_tokens:,} tok"
        f"（释放 {reduction_pct}% · 保留 {fact_n} 条核心结论/事实 + {proc_n} 条研究过程/公式{fid_str}{arch_str}{kb_str} · {dur_s}s）。"
    )
    service.store.message(
        saved["roomId"],
        "system",
        msg,
        runId=run_id,
        step="compact",
        archiveId=arch_id,
        archiveRelPath=str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or ""),
    )

    try:
        from .collaboration_memory import merge_compacted_state_into_room_memory
        merge_compacted_state_into_room_memory(
            service.store,
            saved["roomId"],
            compacted_ctx,
            model=compacted_ctx.get("model") or "",
            backend=compacted_ctx.get("backend") or "",
        )
    except Exception:
        pass

    emit_compact_progress(
        service.board,
        room_id,
        run_id,
        "done",
        100,
        f"压缩完成：{before_tokens:,} → {after_tokens:,} tok（释放 {reduction_pct}% · 保真度 {fid.get('score', 100)}%）",
        status="done",
        beforeTokens=before_tokens,
        afterTokens=after_tokens,
        reductionPct=reduction_pct,
        fidelityScore=fid.get("score", 100),
        archiveId=arch_id,
        archiveLineCount=int((archive_doc or {}).get("lineCount") or 0),
        kbChunks=int((kb_archive or {}).get("chunks") or 0),
    )
    return hist_entry


def prepare_call_budget_or_compact(
    service: Any,
    run: dict[str, Any],
    expert_id: str,
    expert: dict[str, Any],
    key: str,
    system: str,
    prompt: str,
    *,
    max_out: int,
    expert_total_limit: int,
    tools_tokens: int = 0,
    provider_context_tokens: int = 0,
) -> tuple[str, int, int]:
    """在每次模型调用前校验工作窗口与专家预算；超限/高水位时自动触发智能压缩（最多 N 次）。"""
    effective_prompt = prompt
    eff_single_limit = min(expert_total_limit, provider_context_tokens) if provider_context_tokens > 0 else expert_total_limit
    t_tok = max(0, int(tools_tokens or 0))

    def _measure(p_text: str) -> tuple[int, int, int, int, int, int]:
        raw_chars = len(system) + len(p_text)
        raw_bytes = len((system + p_text).encode("utf-8"))
        est_in = max(raw_chars // 2, raw_bytes // 3) + t_tok
        resv = est_in + max_out + 1024
        cur_epoch = int(run.get("compactionEpoch") or 0)
        calls = run.get("calls") or {}
        act_calls = sum(1 for c in calls.values() if int((c or {}).get("epoch") or 0) == cur_epoch)
        exp_used = sum(
            int((c or {}).get("reservedTokens") or 0)
            for c in calls.values()
            if (c or {}).get("expertId") == expert_id and int((c or {}).get("epoch") or 0) == cur_epoch
        )
        room_budget = int((run.get("room") or {}).get("tokenBudget") or 524288)
        return est_in, resv, cur_epoch, act_calls, exp_used, room_budget

    with service.lock:
        current_store = service.store.get("run", run["id"])
        if current_store:
            sync_compaction_fields(current_store, run)
        est_in, reserve, seen_epoch, active_calls, expert_used, room_budget = _measure(effective_prompt)
        snap = compaction_snapshot(run)
        hard_room = (run["reservedTokens"] + reserve > room_budget) or (active_calls >= MAX_CALLS_PER_EPOCH)
        hard_expert = (expert_used + reserve > expert_total_limit)
        hard_single = (reserve > eff_single_limit)
        carry_floor = int((run.get("compactedContext") or {}).get("carryoverTokens") or 0)
        proactive_used = (run["reservedTokens"] + est_in) if room_budget >= 65536 else (run["reservedTokens"] + reserve)
        proactive = (
            snap["canAutoCompact"]
            and (active_calls > 0 or run["reservedTokens"] > carry_floor)
            and (proactive_used >= int(room_budget * snap["thresholdPct"] / 100))
        )
        need_compact = hard_room or hard_expert or hard_single or proactive

        if not need_compact:
            return effective_prompt, est_in, reserve

        # 保护极端小预算无历史可压缩场景（如 test_token_budget_fails_closed 中 tokenBudget=1）
        if active_calls == 0 and run["reservedTokens"] == 0 and not hard_single:
            if hard_room:
                raise ValueError("任务 token/调用次数预算耗尽")

    if snap["canAutoCompact"] and (active_calls > 0 or run["reservedTokens"] > 0 or len(effective_prompt) > 4000):
        compact_lock = _run_compact_lock(run["id"])
        with compact_lock:
            do_compact_flag = False
            reason = ""
            with service.lock:
                latest = service.store.get("run", run["id"])
                if latest:
                    sync_compaction_fields(latest, run)
                if int(run.get("compactionEpoch") or 0) > seen_epoch:
                    est_in, reserve, _, active_calls, expert_used, room_budget = _measure(effective_prompt)
                else:
                    do_compact_flag = True
                    reason = (
                        "proactive_high_water" if proactive and not (hard_room or hard_expert or hard_single)
                        else ("call_count_limit" if active_calls >= MAX_CALLS_PER_EPOCH else "token_budget_limit")
                    )
            if do_compact_flag:
                execute_smart_compaction(service, run, kind="auto", trigger=reason, allow_llm=True)

        with service.lock:
            latest = service.store.get("run", run["id"])
            if latest:
                sync_compaction_fields(latest, run)
            est_in, reserve, _, active_calls, expert_used, room_budget = _measure(effective_prompt)
            if (reserve > eff_single_limit or run["reservedTokens"] + reserve > room_budget) and isinstance(run.get("compactedContext"), dict):
                target_tok = max(1024, min(eff_single_limit, room_budget - run["reservedTokens"]) - max_out - 1200 - t_tok)
                effective_prompt = repack_prompt_with_compaction(effective_prompt, run["compactedContext"], max(1600, int(target_tok * 2)))
                est_in, reserve, _, active_calls, expert_used, room_budget = _measure(effective_prompt)

    with service.lock:
        est_in, reserve, _, active_calls, expert_used, room_budget = _measure(effective_prompt)
        snap_after = compaction_snapshot(run)
        if reserve > eff_single_limit or expert_used + reserve > expert_total_limit or run["reservedTokens"] + reserve > room_budget or active_calls >= MAX_CALLS_PER_EPOCH:
            if not snap_after["canAutoCompact"] and snap_after["maxAutoCompactions"] > 0:
                run["errorKind"] = "token_budget_compact_required"
                run["needsManualCompact"] = True
                service.store.save("run", run)
                raise ValueError(
                    f"已达到自动智能压缩上限（{snap_after['autoCompactCount']}/{snap_after['maxAutoCompactions']}），"
                    "任务 token/调用次数预算已满；请点击「智能压缩并继续」手动压缩保留有效信息后继续会话"
                )
            if reserve > eff_single_limit:
                limit_k = max(1, round(eff_single_limit / 1024))
                raise ValueError(f"单次上下文超过专家总 token 限制（{limit_k}K），请拆分任务或缩短输入；原文未被静默截断")
            if expert_used + reserve > expert_total_limit:
                limit_k = max(1, round(expert_total_limit / 1024))
                raise ValueError(f"专家「{expert.get('name') or expert_id}」累计 token 超过其总限制（{limit_k}K）")
            raise ValueError("任务 token/调用次数预算耗尽")
        return effective_prompt, est_in, reserve


def handle_control_compaction(
    service: Any,
    run: dict[str, Any],
    action: str,
    payload: dict[str, Any],
    conflict_cls: type[Exception],
) -> tuple[dict[str, Any], str, bool, dict[str, Any] | None]:
    """处理 control(action='compact')：支持失败恢复、在线压缩及等待态压缩。"""
    if action != "compact":
        return run, action, False, None
    if run.get("status") in ("completed", "cancelled", "rejected"):
        raise conflict_cls("已结束的任务不能压缩继续")
    mode = str(payload.get("mode") or "").strip().lower()
    focus_note = str(payload.get("focusNote") or "").strip()[:400]
    prefs = payload.get("compressionConfig") if isinstance(payload.get("compressionConfig"), dict) else None
    run_lock = _run_compact_lock(run["id"])
    with run_lock:
        execute_smart_compaction(
            service,
            run,
            kind="manual",
            trigger="manual_control",
            mode=mode,
            focus_note=focus_note,
            prefs=prefs,
            allow_llm=True,
        )
    latest = service.store.get("run", run["id"]) or run
    if latest["id"] in service.workers:
        return latest, action, True, latest
    if latest.get("status") not in ("failed", "interrupted") or payload.get("autoResume") is False:
        return latest, action, True, latest
    return latest, "resume", True, None


def manual_compact_session(
    service: Any,
    payload: dict[str, Any],
    *,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """API 入口：对群聊或指定任务执行手动智能压缩，并同步提炼长期记忆。"""
    from .collaboration_memory import distill_memory, normalize_room_memory, resolve_compressor_info, save_compression_prefs

    room_id = str(payload.get("roomId") or "").strip()
    if not room_id or not service.store.get("room", room_id):
        raise ValueError("群聊不存在")
    prefs = payload.get("compressionConfig") if isinstance(payload.get("compressionConfig"), dict) else None
    if prefs:
        save_compression_prefs(service.store, prefs)
    mode = str(payload.get("mode") or "").strip().lower()
    focus_note = str(payload.get("focusNote") or "").strip()[:400]
    run_id = str(payload.get("runId") or "").strip()

    target_run = service.store.get("run", run_id) if run_id else None
    if target_run is None:
        runs = service.store.runs(room_id=room_id, limit=1, include_archived=False)
        target_run = runs[0] if runs else None

    report: dict[str, Any] | None = None
    resumed_run: dict[str, Any] | None = None
    kb_archive: dict[str, Any] | None = None
    archive_doc: dict[str, Any] | None = None
    try:
        if target_run and target_run.get("roomId") == room_id:
            is_terminal = target_run.get("status") in ("completed", "cancelled", "rejected")
            with _run_compact_lock(target_run["id"]):
                report = execute_smart_compaction(
                    service,
                    target_run,
                    kind="manual",
                    trigger="manual_api",
                    mode=mode,
                    focus_note=focus_note,
                    prefs=prefs,
                    allow_llm=True,
                    preserve_terminal=is_terminal,
                    cancel_event=cancel_event,
                )
            kb_archive = (report or {}).get("kbArchive")
            archive_doc = (report or {}).get("archiveDoc")
            resumed_run = service.store.get("run", target_run["id"])
            if not is_terminal and payload.get("autoResume") is True and resumed_run and resumed_run.get("status") in ("failed", "interrupted"):
                resumed_run = service.control({"runId": resumed_run["id"], "action": "resume"})
            memory = normalize_room_memory(service.store.get("room_memory", room_id), room_id)
        else:
            room_obj = service.store.get("room", room_id) or {}
            room_mem = normalize_room_memory(service.store.get("room_memory", room_id), room_id)
            manual_epoch = max(1, int(room_mem.get("compactionEpoch") or 1))
            ctx_st = service.store.room_context_stats(room_id) if hasattr(service.store, "room_context_stats") else {}
            before_tok = int(ctx_st.get("estTokens") or 0)
            emit_compact_progress(service.board, room_id, "", "collect", 12, f"正在扫描群聊历史对话（约 {before_tok:,} tok）…", beforeTokens=before_tok)
            archive_doc, full_room_md = write_lossless_compaction_archive(
                service.board, service.store, room_obj, None, epoch=manual_epoch, trigger="manual_room_compact"
            )
            raw_room_text = _collect_room_raw_transcript(service.store, room_id, None) or full_room_md
            try:
                from . import kb_curator
                if raw_room_text:
                    arch_ref = str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or "")
                    ptr_refs = [str(sp.get("pointer") or "") for sp in ((archive_doc or {}).get("sectionPointers") or [])[:8] if isinstance(sp, dict) and sp.get("pointer")]
                    kb_archive = kb_curator.archive_compaction_raw_to_kb(
                        service.board,
                        room_obj,
                        raw_text=raw_room_text,
                        compaction_epoch=manual_epoch,
                        run_id="",
                        summary=focus_note or f"群聊手动上下文压缩归档（{room_obj.get('name') or room_id[:8]}）",
                        extra_tags=["trigger:manual_room_compact", "atc-v3"],
                        archive_ref=arch_ref,
                        file_refs=ptr_refs,
                    )
            except Exception:
                kb_archive = None
            emit_compact_progress(
                service.board,
                room_id,
                "",
                "archive",
                32,
                f"无损研究原文档案已生成（{(archive_doc or {}).get('lineCount') or 0} 行）",
                archiveId=(archive_doc or {}).get("archiveId") or "",
                kbChunks=int((kb_archive or {}).get("chunks") or 0),
            )
            _check_cancelled(cancel_event)
            memory = distill_memory(
                service.board,
                service.store,
                room_id,
                prefs=prefs,
                force=True,
                emit_progress=True,
                cancel_event=cancel_event,
            )
            _check_cancelled(cancel_event)
            after_tok = max(64, context_compressor.estimate_tokens(str(memory.get("summary") or "")) + len(memory.get("coreFacts") or []) * 28)
            red_pct = round(max(0.0, (1.0 - (after_tok / max(1, before_tok))) * 100.0), 1) if before_tok > 0 else 0.0
            arch_id = str((archive_doc or {}).get("archiveId") or "")
            service.store.message(
                room_id,
                "system",
                f"⚡ 手动群聊上下文压缩完成 [ATC v3+ 科研无损版]：{before_tok:,} → {after_tok:,} tok（释放 {red_pct}%"
                + (f" · 无损原文档案 `{arch_id}`" if arch_id else "")
                + (f" · 知识库 {kb_archive.get('chunks')} 片" if isinstance(kb_archive, dict) and kb_archive.get("chunks") else "")
                + "）。",
                step="compact",
                archiveId=arch_id,
                archiveRelPath=str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or ""),
            )
            up_seq = int((archive_doc or {}).get("upToSeq") or 0)
            mem_upd = dict(memory, compactedUpToSeq=up_seq, workingTokens=after_tok)
            if archive_doc:
                mem_upd["archiveDocs"] = list(memory.get("archiveDocs") or []) + [archive_doc]
                mem_upd["latestArchiveId"] = arch_id
                ptr_list = [str(sp.get("pointer") or "") for sp in (archive_doc.get("sectionPointers") or [])[:8] if isinstance(sp, dict) and sp.get("pointer")]
                if ptr_list:
                    mem_upd["documentPointers"] = ptr_list + list(memory.get("documentPointers") or [])
            memory = service.store.save("room_memory", normalize_room_memory(mem_upd, room_id))
            report = {
                "epoch": 1,
                "kind": "manual",
                "trigger": "manual_room_compact",
                "beforeTokens": before_tok,
                "afterTokens": after_tok,
                "reductionPct": red_pct,
                "fidelity": memory.get("fidelity"),
                "model": memory.get("compressionModel") or "",
                "backend": memory.get("compressionBackend") or "",
                "kbArchive": kb_archive,
                "archiveDoc": archive_doc,
                "at": time.time(),
            }
            emit_compact_progress(
                service.board,
                room_id,
                "",
                "done",
                100,
                f"压缩完成：{before_tok:,} → {after_tok:,} tok（释放 {red_pct}%）",
                status="done",
                beforeTokens=before_tok,
                afterTokens=after_tok,
                reductionPct=red_pct,
                archiveId=arch_id,
                archiveLineCount=int((archive_doc or {}).get("lineCount") or 0),
                kbChunks=int((kb_archive or {}).get("chunks") or 0),
            )
    except CompactionCancelledError:
        raise
    except Exception as exc:
        emit_compact_progress(service.board, room_id, run_id, "done", 100, f"压缩异常：{str(exc)[:180]}", status="error")
        raise

    return {
        "roomId": room_id,
        "run": resumed_run or target_run,
        "memory": normalize_room_memory(memory, room_id),
        "compressor": resolve_compressor_info(service.board, store=service.store, prefs=prefs),
        "report": report,
        "kbArchive": kb_archive,
        "archiveDoc": archive_doc,
    }
