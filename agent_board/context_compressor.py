"""High-precision AI handoff context compressor with streaming SSE progress."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

from . import compaction_core, openai_api, session_discovery

_MODE_GUIDANCE = {
    "compact": (
        "压缩档位：极致精简（建议 500–900 字）。"
        "只保留任务目标、关键改动文件/符号、当前阻塞点与下一步第一条执行指令；"
        "合并同类项，去除次要背景。"
    ),
    "balanced": (
        "压缩档位：均衡精准（默认推荐，建议 1000–2200 字）。"
        "在大幅压缩篇幅的同时，完整保留所有精确文件路径、符号/函数/接口名、关键命令、报错原文、"
        "已验证结果、技术约束与下一步可执行指令。"
    ),
    "detailed": (
        "压缩档位：细节保留（建议 2200–4000 字）。"
        "保留关键代码结构/参数约定、边界条件、已排除的错误路径、测试命令与输出摘要，"
        "确保接手模型零信息损失。"
    ),
}

_SYSTEM_PROMPT = """你是一名顶尖的 AI 工程与科研任务交接上下文压缩专家（ATC v3+ · High-Fidelity Handoff Edition）。
你的唯一职责是将冗长的多轮 AI 对话、客户端会话记录与操作员意图，提炼为一份**高信噪比、零幻觉、可直接交接给下一个模型无缝续作的精华交接包**。

严格遵守以下原则：
1. **绝对保真关键事实与证据分级**：原文中出现的文件路径（如 `tools/agent_board/api.py`）、行号、函数/类名、API 路由、配置键名、命令、数学/量化公式、SQL/表字段、Markdown 关键指标表、报错原文、实测数字及证据分级标签（`[A级·实测]`/`[B级·源码/日志]`/`[C级·推导]`）必须原样保留，严禁改写、四舍五入或猜测不存在的路径/符号。
2. **剔除过程噪声并保留已证伪路径**：删除寒暄、重复的试错过程、冗长的工具原始输出和已过时的中间假设，但必须保留已证伪/不可行的路径与原因（避免接手模型重复踩坑）。
3. **区分已完成与未完成**：明确区分「已改完且已验证」、「已改完待验证」、「尚未开始/阻塞中」，避免下一个模型重复返工或漏做。
4. **严格按以下结构输出 Markdown**：
## 1. 核心目标与当前状态
- 一句话概括任务终极目标、当前所处阶段与目标工作区/客户端。

## 2. 已完成工作与精确落点
- 按模块/文件列出已完成的改动、关键符号/接口、关键指标与验证结果（带文件:符号）。

## 3. 关键约束、技术决策与已排除路径
- 架构约定、不可违反的硬规则、核心公式/口径、已踩过的坑与选型理由。

## 4. 未完成项与当前阻塞
- 剩余待办清单、待修复问题或报错原文（若无则写「暂无阻塞，进入收尾/下一步」）。

## 5. 下一步精确执行指令
- 给下一个模型的可直接动手的第一步、第二步动作与验收标准。"""

_FULL_SYSTEM_PROMPT = """你是一名顶尖的 AI 工程与科研对话全文高保真压缩专家（ATC v3+ · Lossless Digest Edition）。
你的职责是将整段原始多轮对话与上下文记录压缩为一份**信息无损、结构清晰、可直接替代长上下文阅读的全文摘要**。

严格遵守以下原则：
1. **保留全部关键事实**：所有出现过的文件路径、符号/函数/接口名、配置项、执行命令、数学/量化公式、SQL/表字段、Markdown 核心数据表、实测数据、证据等级与报错原文必须完整保留，不得编造或改写。
2. **按主题/时间线还原脉络**：保留用户需求演变、关键讨论结论、已证伪路径、代码改动与验证状态，只剔除寒暄与重复冗余的中间输出。
3. **输出结构**：
## 1. 背景与核心诉求
## 2. 关键技术方案、公式与改动清单
## 3. 验证结果与实测数据
## 4. 遗留问题、已排除陷阱与关键注意事项"""


def estimate_tokens(text: str) -> int:
    s = str(text or "")
    if not s:
        return 0
    return max(1, int(round(len(s) / 3.2)))


_COMPRESSION_OUTPUT_BUDGETS = {"compact": 8_192, "balanced": 16_384, "detailed": 25_000}


def compression_output_budget(provider: dict[str, Any], mode: str) -> int:
    try:
        provider_max = int((provider or {}).get("maxTokens") or openai_api.DEFAULT_OUTPUT_TOKENS)
    except (TypeError, ValueError):
        provider_max = openai_api.DEFAULT_OUTPUT_TOKENS
    return max(128, min(provider_max, _COMPRESSION_OUTPUT_BUDGETS.get(mode, 16_384)))


def _redact(text: str) -> str:
    fn = getattr(session_discovery, "_redact_secrets", None)
    if callable(fn):
        try:
            return str(fn(text))
        except Exception:
            pass
    return str(text or "")


_FACT_WEIGHTS = {"path": 4, "route": 3, "command": 2, "error": 2, "symbol": 1}
_FACT_LIMITS = {"path": 40, "route": 24, "command": 24, "error": 20, "symbol": 30}
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.(?:py|js|ts|tsx|vue|java|kt|go|rs|md|json|yml|yaml|xml|properties|toml|sql|css|html|sh|ps1|bat)\b"
)
_ROUTE_RE = re.compile(r"/(?:_board|_deploy|api)/[\w./{}-]+")
_ANNOTATION_ROUTE_RE = re.compile(r"@(?:Request|Get|Post|Put|Delete|Patch)Mapping\([^)]*[\"']([^\"']+)[\"']")
_SYMBOL_RE = re.compile(r"(?:class|interface|enum|record|def|function)\s+([A-Za-z_][\w]*)")
_COMMAND_RE = re.compile(r"^(?:python|py|npm|npx|node|mvn|mvnw|git|pytest|uv|pip|gradle|java|docker|bash|pwsh)(?:\s+|$)")


def _norm_fact(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\\", "/")).strip().casefold()


def _push_fact(facts: list[dict[str, str]], seen: set[tuple[str, str]], kind: str, value: str) -> None:
    text = re.sub(r"\s+", " ", str(value or "")).strip(" `'\t\r\n")
    if len(text) < 4 or len(facts) >= 100:
        return
    key = (kind, _norm_fact(text))
    if key in seen or len([f for f in facts if f["kind"] == kind]) >= _FACT_LIMITS[kind]:
        return
    seen.add(key)
    facts.append({"kind": kind, "text": text[:240]})


def extract_critical_facts(raw_text: str) -> list[dict[str, str]]:
    text = str(raw_text or "")
    facts: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in _PATH_RE.finditer(text):
        _push_fact(facts, seen, "path", match.group(0))
    for match in _ROUTE_RE.finditer(text):
        _push_fact(facts, seen, "route", match.group(0))
    for match in _ANNOTATION_ROUTE_RE.finditer(text):
        _push_fact(facts, seen, "route", match.group(1))
    for line in text.splitlines():
        stripped = line.strip()
        if len(stripped) < 5:
            continue
        if any(token in stripped for token in ("Traceback", "Error:", "Exception", "AssertionError", "FAIL", "failed", "exit=")):
            _push_fact(facts, seen, "error", stripped)
        elif _COMMAND_RE.match(stripped):
            _push_fact(facts, seen, "command", stripped)
        symbol = _SYMBOL_RE.search(stripped)
        if symbol:
            _push_fact(facts, seen, "symbol", symbol.group(1))
    return facts


def validate_compression_fidelity(
    raw_text: str,
    compressed_text: str,
    *,
    compress_kind: str = "handoff",
    mode: str = "balanced",
) -> dict[str, Any]:
    return compaction_core.validate_rich_fidelity(
        raw_text,
        compressed_text,
        mode=mode,
        compress_kind=compress_kind,
        base_extractor=extract_critical_facts,
    )


def _clip_tool_output(content: str, limit: int = 1000) -> str:
    """Keep head context and trailing stacktrace/summary for long tool outputs."""
    if len(content) <= limit:
        return content
    marker = "\n…[tool middle clipped]…\n"
    head = max(120, int(limit * 0.3))
    tail = max(120, limit - head - len(marker))
    return content[:head] + marker + content[-tail:]


def gather_handoff_context(
    storage: Any,
    *,
    chat_id: int = 0,
    handoff_sources: list[dict[str, Any]] | None = None,
    user_intent: str = "",
    target_harness: str = "",
    include_current_chat: bool = True,
    max_chars: int = 90_000,
) -> dict[str, Any]:
    """Collect and normalize current chat + attached handoff sources into a raw context bundle."""
    sections: list[str] = []
    source_count = 0
    msg_count = 0
    fallback_cwd = ""

    cid = int(chat_id or 0)
    if include_current_chat and cid > 0 and storage is not None:
        chat = storage.get_chat_session(cid)
        if chat:
            fallback_cwd = str(chat.get("cwd") or "").strip()
            msgs = storage.list_chat_messages(cid, limit=400) or []
            lines: list[str] = []
            for m in msgs:
                role = str(m.get("role") or "user")
                kind = str(m.get("kind") or "text")
                content = str(m.get("content") or "").strip()
                if not content:
                    continue
                if kind == "tool":
                    content = _clip_tool_output(content, limit=1000)
                elif kind == "thought":
                    content = content[:400] + ("…[thought clipped]" if len(content) > 400 else "")
                else:
                    content = compaction_core.strip_thinking_noise(content) or content
                    if len(content) > 4500:
                        content = compaction_core.salience_extract_lines(content, max_chars=4200)
                lines.append(f"[{role}/{kind}] {_redact(content)}")
                msg_count += 1
            if lines:
                source_count += 1
                title = str(chat.get("title") or f"Chat #{cid}")
                harness = str(chat.get("harness") or "")
                cwd = str(chat.get("cwd") or "")
                header = f"## 当前交接对话 (#{cid} · {harness} · {title})"
                if cwd:
                    header += f"\n工作目录: {cwd}"
                sections.append(header + "\n\n" + "\n\n".join(lines))

    sources_list = [s for s in (handoff_sources or []) if isinstance(s, dict)]
    has_board_task = any(str(s.get("key") or "").startswith("board_task:") or s.get("sourceType") == "board_task" for s in sources_list)
    if sources_list and storage is not None:
        bundle_text, attachments = session_discovery.format_handoff_bundle(
            storage,
            sources_list,
            user_intent,
            target_harness=target_harness,
            budget=min(75_000, max_chars),
        )
        if bundle_text.strip():
            sections.append(_redact(bundle_text))
            source_count += len(attachments)
            msg_count += sum(int(a.get("messageCount") or 0) for a in attachments)
        if not fallback_cwd:
            fallback_cwd = next((str(a.get("cwd") or "").strip() for a in attachments if str(a.get("cwd") or "").strip()), "")
    elif str(user_intent or "").strip():
        sections.append(f"## 操作员本轮交接意图\n{_redact(str(user_intent).strip())}")

    if not has_board_task and fallback_cwd:
        git_snap = session_discovery.collect_workspace_git_snapshot(fallback_cwd)
        if git_snap.strip():
            sections.append(_redact(git_snap))

    raw_text = "\n\n---\n\n".join(s for s in sections if s.strip())
    if len(raw_text) > max_chars:
        head = int(max_chars * 0.32)
        tail = int(max_chars * 0.30)
        mid_budget = max(800, max_chars - head - tail - 80)
        mid_raw = raw_text[head: len(raw_text) - tail]
        mid_salience = compaction_core.salience_extract_lines(mid_raw, max_chars=mid_budget)
        raw_text = (
            raw_text[:head].rstrip()
            + "\n\n…[ATC v3+ 块感知显著性压缩中段]…\n\n"
            + mid_salience
            + "\n\n…[接近期最新上下文]…\n\n"
            + raw_text[-tail:].lstrip()
        )

    return {
        "rawText": raw_text,
        "rawChars": len(raw_text),
        "rawTokens": estimate_tokens(raw_text),
        "sourceCount": source_count,
        "messageCount": msg_count,
    }


def build_compression_messages(
    raw_text: str,
    *,
    mode: str = "balanced",
    compress_kind: str = "handoff",
    target_harness: str = "",
    user_intent: str = "",
) -> list[dict[str, str]]:
    norm_mode = mode if mode in _MODE_GUIDANCE else "balanced"
    is_full = str(compress_kind or "handoff").strip().lower() == "full"
    sys_prompt = _FULL_SYSTEM_PROMPT if is_full else _SYSTEM_PROMPT
    target_note = f"目标接手客户端/模型：{target_harness}" if target_harness else "目标接手客户端/模型：下一个 AI 模型"
    intent_note = f"\n操作员特别指定的交接意图：{user_intent.strip()}" if str(user_intent or "").strip() else ""
    action_desc = "请对以下完整原始上下文进行高保真全文压缩，保留关键事实与技术脉络：" if is_full else "请对以下原始任务上下文进行高保真精华提炼，输出可直接用于交接的 Markdown："
    user_prompt = (
        f"{_MODE_GUIDANCE[norm_mode]}\n"
        f"{target_note}{intent_note}\n\n"
        f"{action_desc}\n\n"
        f"<raw_context>\n{raw_text}\n</raw_context>"
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]


def instant_compress_text(
    raw_text: str,
    *,
    mode: str = "balanced",
    compress_kind: str = "handoff",
    target_harness: str = "",
    user_intent: str = "",
) -> str:
    """Deterministic structural summary that reserves space for the latest handoff state."""
    text = _redact(str(raw_text or "").strip())
    if not text:
        return ""
    budget = {"compact": 1200, "balanced": 3000, "detailed": 6000}.get(mode, 3000)

    files = list(dict.fromkeys(re.findall(
        r"(?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.(?:py|js|ts|tsx|vue|java|md|json|yml|yaml|sql|css|html|sh|ps1|bat)\b",
        text,
    )))
    routes = list(dict.fromkeys(re.findall(r"/(?:_board|_deploy|api)/[\w./{}-]+", text)))
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    signal_words = ("待办", "未完成", "阻塞", "下一步", "报错", "失败", "已验证", "PASS", "FAIL",
                    "Traceback", "Error:", "Exception", "exit=", "python ", "mvn ", "npm ", "node ")
    recent_signals = list(dict.fromkeys(ln for ln in reversed(lines) if any(k in ln for k in signal_words)))
    latest_user = next((ln for ln in reversed(lines) if ln.startswith(("[user/", "用户：", "用户:"))), "")
    target_label = _redact(str(target_harness or "接手模型").strip()) or "接手模型"
    target_clipped = len(target_label) > 80
    if target_clipped:
        target_label = target_label[:79].rstrip() + "…"
    footer = ("\n## 4. 下一步执行指引\n"
              f"- 请 **{target_label}** 核对原始上下文和工作区 diff，按最新指令补齐未完成项并定向验证。")
    omission = "\n- **省略提示**：受档位预算限制，需回看原始上下文核对未列出的事实。"
    # Reserve the action and omission lines first: a long early tool output must not evict them.
    content_budget = budget - len(footer) - len(omission)
    parts: list[str] = []
    omitted = target_clipped or len(text) > budget or len(files) > 12 or len(routes) > 8 or len(recent_signals) > 12

    def add_group(heading: str, candidates: list[str], *, item_limit: int, group_budget: int) -> None:
        nonlocal omitted
        unique = list(dict.fromkeys(item for item in candidates if str(item).strip()))
        if not unique:
            return
        prefix = "\n" + heading
        if sum(map(len, parts)) + len(prefix) >= content_budget or len(prefix) >= group_budget:
            omitted = True
            return
        group = [prefix]
        for item in unique:
            clean = " ".join(str(item).split())
            if len(clean) > item_limit:
                clean = clean[:item_limit - 1].rstrip() + "…"
                omitted = True
            row = "\n- " + clean
            if sum(map(len, parts)) + sum(map(len, group)) + len(row) > content_budget or sum(map(len, group)) + len(row) > group_budget:
                omitted = True
                continue
            group.append(row)
        if len(group) > 1:
            parts.extend(group)

    rich_anchors = compaction_core.extract_rich_anchors(text, base_extractor=extract_critical_facts)
    extra_anchors = [
        f"{a['kind']}: `{a['text']}`"
        for a in rich_anchors
        if a.get("kind") in ("formula", "verdict", "doc_ptr", "metric")
    ][:8]
    add_group("## 1. 核心目标与最新指令", [
        "操作员最新指令：" + _redact(user_intent.strip()) if user_intent.strip() else "",
        "最近用户消息：" + latest_user if latest_user else "",
        "初始目标：" + paragraphs[0] if paragraphs else "",
        f"原始规模：{len(text):,} 字符；模式：atc-v3+-instant/{mode}/{compress_kind}",
    ], item_limit=240, group_budget=max(180, int(content_budget * 0.38)))
    add_group("## 2. 当前状态、证据与未完成项", recent_signals[:12] + extra_anchors,
              item_limit=220, group_budget=max(160, int(content_budget * 0.34)))
    add_group("## 3. 文件与接口落点", [
        *("关键文件：`" + f + "`" for f in reversed(files[-12:])),
        *("接口路由：`" + r + "`" for r in reversed(routes[-8:])),
        "最近上下文：" + paragraphs[-1] if len(paragraphs) > 1 else "",
    ], item_limit=240, group_budget=content_budget)
    out = "".join(parts).lstrip() + (omission if omitted else "") + footer
    return out.strip()


def compress_handoff_context(
    storage: Any,
    provider: dict[str, Any] | None = None,
    *,
    chat_id: int = 0,
    handoff_sources: list[dict[str, Any]] | None = None,
    user_intent: str = "",
    target_harness: str = "",
    include_current_chat: bool = True,
    mode: str = "balanced",
    backend: str = "api",
    raw_text_override: str = "",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run context compression with optional SSE stage/delta callbacks."""
    started = time.perf_counter()

    def emit(ev: str, data: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(ev, data)

    emit("stage", {"stage": "gathering", "progress": 10, "message": "正在采集当前会话与交接池上下文…"})

    if str(raw_text_override or "").strip():
        raw_text = _redact(str(raw_text_override).strip())
        gathered = {
            "rawText": raw_text,
            "rawChars": len(raw_text),
            "rawTokens": estimate_tokens(raw_text),
            "sourceCount": 1,
            "messageCount": 0,
        }
    else:
        gathered = gather_handoff_context(
            storage,
            chat_id=chat_id,
            handoff_sources=handoff_sources,
            user_intent=user_intent,
            target_harness=target_harness,
            include_current_chat=include_current_chat,
        )

    raw_text = gathered["rawText"]
    raw_chars = gathered["rawChars"]
    raw_tokens = gathered["rawTokens"]
    if not raw_text.strip():
        err = "当前没有可压缩的对话或交接上下文（请先选择会话、附加来源或输入内容）"
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}

    if str(backend or "api").strip().lower() == "instant":
        emit("stage", {"stage": "streaming", "progress": 50, "message": "正在执行本地极速结构化压缩…", "rawChars": raw_chars, "rawTokens": raw_tokens})
        compressed_text = instant_compress_text(
            raw_text, mode=mode, target_harness=target_harness, user_intent=user_intent,
        )
        emit("delta", {"delta": compressed_text, "compressedChars": len(compressed_text), "progress": 95})
        compressed_chars = len(compressed_text)
        compressed_tokens = estimate_tokens(compressed_text)
        reduction_pct = round(max(0.0, (1.0 - (compressed_chars / max(1, raw_chars))) * 100.0), 1)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        out = {
            "ok": True, "progress": 100, "compressedText": compressed_text, "thoughtText": "",
            "rawChars": raw_chars, "rawTokens": raw_tokens,
            "compressedChars": compressed_chars, "compressedTokens": compressed_tokens,
            "reductionPct": reduction_pct, "elapsedMs": elapsed_ms,
            "mode": mode, "backend": "instant", "model": "instant-structural",
            "providerId": "instant", "providerName": "Instant (<0.1s)",
            "validation": validate_compression_fidelity(raw_text, compressed_text, mode=mode),
        }
        emit("done", out)
        return out

    if not provider:
        err = "尚未配置 OpenAI 兼容压缩模型，请先添加 API 配置或使用「极速快压」"
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}

    model_name = str(provider.get("model") or provider.get("name") or "")
    anchors = compaction_core.extract_rich_anchors(raw_text, base_extractor=extract_critical_facts)
    emit("stage", {
        "stage": "anchoring",
        "progress": 22,
        "message": f"上下文采集完成（{raw_chars:,} 字），已锁定 {len(anchors)} 个关键事实与科研/代码锚点…",
        "rawChars": raw_chars,
        "rawTokens": raw_tokens,
        "anchorCount": len(anchors),
    })
    emit("stage", {
        "stage": "preparing",
        "progress": 28,
        "message": f"准备调用 {model_name} 执行 ATC v3+ 高保真提炼…",
        "rawChars": raw_chars,
        "rawTokens": raw_tokens,
        "sourceCount": gathered["sourceCount"],
        "messageCount": gathered["messageCount"],
        "anchorCount": len(anchors),
        "model": model_name,
        "providerId": provider.get("id") or "",
        "providerName": provider.get("name") or model_name,
    })

    messages = build_compression_messages(
        raw_text,
        mode=mode,
        target_harness=target_harness,
        user_intent=user_intent,
    )
    target_chars = {"compact": 800, "balanced": 1800, "detailed": 3200}.get(mode, 1800)
    max_tok = compression_output_budget(provider, mode)

    emit("stage", {
        "stage": "streaming",
        "progress": 35,
        "message": f"正在通过 {model_name} 流式提炼交接精华…",
    })

    acc_chars = 0
    thought_chars = 0
    last_emit = 0.0
    last_thought_stage = 0.0

    def on_thought(delta: str) -> None:
        nonlocal thought_chars, last_thought_stage
        thought_chars += len(delta or "")
        emit("thought", {"delta": delta})
        now = time.monotonic()
        if acc_chars == 0 and (now - last_thought_stage) >= 0.2:
            last_thought_stage = now
            prog = min(48, 35 + int(min(13, thought_chars / 120)))
            emit("stage", {
                "stage": "thinking",
                "progress": prog,
                "message": f"压缩模型深度推理中（{model_name} · 已思考 {thought_chars:,} 字）…",
            })

    def on_delta(delta: str) -> None:
        nonlocal acc_chars, last_emit
        acc_chars += len(delta)
        now = time.monotonic()
        ratio_prog = min(1.0, acc_chars / max(400, target_chars))
        progress = min(94, int(42 + ratio_prog * 52))
        payload: dict[str, Any] = {
            "delta": delta,
            "compressedChars": acc_chars,
            "progress": progress,
        }
        if now - last_emit >= 0.05:
            last_emit = now
        emit("delta", payload)

    try:
        res = openai_api.stream_chat_completion(
            provider,
            messages,
            max_tokens=max_tok,
            on_delta=on_delta,
            on_thought=on_thought,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        err = str(exc)
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}

    compressed_text = str(res.get("text") or "").strip()
    validation = validate_compression_fidelity(raw_text, compressed_text, mode=mode)
    backfilled_count = 0
    if compressed_text and validation.get("missingFacts"):
        max_bf_chars = max(180, min(900, int(raw_chars * 0.28)))
        updated_text, backfilled_count = compaction_core.backfill_missing_anchors_markdown(
            compressed_text,
            validation,
            max_items=8,
            max_chars=max_bf_chars,
        )
        if backfilled_count > 0:
            suffix = updated_text[len(compressed_text):]
            compressed_text = updated_text
            if suffix:
                emit("delta", {"delta": suffix, "compressedChars": len(compressed_text), "progress": 98})
            validation = validate_compression_fidelity(raw_text, compressed_text, mode=mode)

    compressed_chars = len(compressed_text)
    compressed_tokens = estimate_tokens(compressed_text)
    reduction_pct = round(max(0.0, (1.0 - (compressed_chars / max(1, raw_chars))) * 100.0), 1)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    out = {
        "ok": True,
        "algorithm": "atc-v3+",
        "progress": 100,
        "compressedText": compressed_text,
        "thoughtText": str(res.get("thought") or "").strip(),
        "rawChars": raw_chars,
        "rawTokens": raw_tokens,
        "compressedChars": compressed_chars,
        "compressedTokens": compressed_tokens,
        "reductionPct": reduction_pct,
        "elapsedMs": elapsed_ms,
        "mode": mode,
        "model": res.get("model") or model_name,
        "providerId": provider.get("id") or "",
        "providerName": provider.get("name") or model_name,
        "usage": res.get("usage") or {},
        "stopReason": res.get("stopReason") or "end_turn",
        "autoBackfilledCount": backfilled_count,
        "validation": validation,
    }
    emit("done", out)
    return out


def _write_temp_prompt(prefix: str, text: str) -> str:
    """Write prompt text to a UTF-8 temporary markdown file and return its path."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=prefix, suffix=".md", delete=False,
    ) as tf:
        tf.write(text)
        return tf.name


def _extract_agy_stream_text(raw_stdout: str) -> str:
    """Extract assistant response text from `agy --output-format stream-json` NDJSON."""
    deltas: list[str] = []
    final_texts: list[str] = []
    saw_json = False
    for raw_line in str(raw_stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        saw_json = True
        if str(obj.get("event") or "") == "step_update":
            upd = obj.get("step_update") if isinstance(obj.get("step_update"), dict) else {}
            if upd.get("text_delta"):
                deltas.append(str(upd["text_delta"]))
            elif str(upd.get("step_type") or "") == "agent_response" and upd.get("text"):
                final_texts.append(str(upd["text"]))
    if deltas:
        return "".join(deltas).strip()
    if final_texts:
        return final_texts[-1].strip()
    return "" if saw_json else str(raw_stdout or "").strip()


def compress_via_cli(
    runner: Any,
    harness_id: str,
    messages: list[dict[str, str]],
    *,
    cwd: str = "",
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run one-shot non-interactive compression via an installed local CLI client."""
    spec = runner._get_harness_spec(str(harness_id or "")) if runner else None
    if not spec:
        return {"ok": False, "error": f"未找到 CLI 客户端: {harness_id}"}
    binary = str(spec.get("resolvedPath") or spec.get("binary") or "").strip()
    if not binary or not spec.get("available"):
        return {"ok": False, "error": f"{spec.get('label') or harness_id} 未在本机安装或不可用"}
    hid = str(spec.get("id") or harness_id).lower()
    prompt_text = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("content"))
    is_long_or_batch = len(prompt_text) > 6000 or (os.name == "nt" and binary.lower().endswith((".cmd", ".bat")))
    temp_file: str | None = None
    agy_stream_json = False
    work_dir = cwd if (cwd and os.path.isdir(cwd)) else str(getattr(runner, "repo_root", "") or os.getcwd())
    try:
        if hid == "codex":
            argv = [binary, "exec", "--skip-git-repo-check", "-"]
            stdin_text: str | None = prompt_text
        elif hid == "claude-code":
            argv = [binary, "-p", "-", "--output-format", "text"]
            stdin_text = prompt_text
        elif hid == "devin":
            # 始终走 --prompt-file + auto + 跳过信任校验：规避 Windows 32KB 命令行上限 WinError 206、
            # 防止无头模式因工作区信任弹窗失败、并避免压缩阶段误改工作区。
            temp_file = _write_temp_prompt("allharness-compress-devin-", prompt_text)
            argv = [
                binary,
                "-p",
                "--prompt-file",
                temp_file,
                "--permission-mode",
                "auto",
                "--respect-workspace-trust",
                "false",
                "--verbosity",
                "0",
            ]
            stdin_text = None
        elif hid == "gemini-cli":
            argv = [binary, "-p", ""]
            stdin_text = prompt_text
        elif hid == "opencode":
            if is_long_or_batch:
                temp_file = _write_temp_prompt("allharness-compress-opencode-", prompt_text)
                argv = [
                    binary,
                    "run",
                    "-f",
                    temp_file,
                    "Please read the attached prompt file and output the compressed Markdown directly.",
                ]
                stdin_text = None
            else:
                argv = [binary, "run", prompt_text]
                stdin_text = None
        elif hid == "aider":
            if is_long_or_batch:
                temp_file = _write_temp_prompt("allharness-compress-aider-", prompt_text)
                argv = [binary, "--no-pretty", "--no-stream", "--dry-run", "--message-file", temp_file]
            else:
                argv = [binary, "--no-pretty", "--no-stream", "--dry-run", "--message", prompt_text]
            stdin_text = None
        elif hid == "deepseek-harness":
            argv = [binary, "--profile", "headless", "-"]
            stdin_text = prompt_text
        elif hid in ("agy", "antigravity-cli"):
            if is_long_or_batch:
                argv = [binary, "--input-format", "stream-json", "--output-format", "stream-json"]
                stdin_text = json.dumps({"event": "user", "message": {"content": prompt_text}}, ensure_ascii=False) + "\n"
                agy_stream_json = True
            else:
                argv = [binary, "-p", prompt_text]
                stdin_text = None
        else:
            if is_long_or_batch:
                argv = [binary, "-p", "-"]
                stdin_text = prompt_text
            else:
                argv = [binary, "-p", prompt_text]
                stdin_text = None

        if os.name == "nt" and binary.lower().endswith((".cmd", ".bat")):
            argv = ["cmd.exe", "/c", *argv]
        elif os.name == "nt" and binary.lower().endswith(".ps1"):
            argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *argv]

        try:
            proc = subprocess.run(
                argv,
                input=stdin_text,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=work_dir,
                timeout=max(10.0, float(timeout)),
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"CLI ({hid}) 压缩超时（>{int(timeout)}s）"}
        except OSError as exc:
            return {"ok": False, "error": f"CLI ({hid}) 启动失败: {exc}"}
    finally:
        if temp_file and os.path.exists(temp_file):
            try:
                os.unlink(temp_file)
            except OSError:
                pass

    text = _extract_agy_stream_text(proc.stdout) if agy_stream_json else str(proc.stdout or "").strip()
    if proc.returncode != 0 and not text:
        err = str(proc.stderr or f"exit {proc.returncode}").strip()[:300]
        return {"ok": False, "error": f"CLI ({hid}) 压缩失败: {err}"}
    if not text:
        return {"ok": False, "error": f"CLI ({hid}) 未返回压缩内容"}
    return {"ok": True, "text": text, "model": str(spec.get("effectiveModel") or spec.get("label") or hid)}


def compress_and_bind(
    storage: Any,
    *,
    source_key: str,
    task_id: int = 0,
    compress_kind: str = "handoff",
    backend: str = "api",
    provider: dict[str, Any] | None = None,
    runner: Any = None,
    cli_harness: str = "",
    mode: str = "balanced",
    user_intent: str = "",
    target_harness: str = "",
    cwd: str = "",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Compress a source's raw context (preserving raw) and bind compressed summary in storage."""
    started = time.perf_counter()

    def emit(ev: str, data: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(ev, data)

    key = str(source_key or "").strip()
    if not key:
        err = "缺少 sourceKey"
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}
    emit("stage", {"stage": "gathering", "progress": 12, "message": "正在读取原始上下文…"})
    kind = "full" if str(compress_kind or "handoff").strip().lower() == "full" else "handoff"
    src_type, _, src_id = key.partition(":")
    handoff_sources = [{"key": key, "sourceType": src_type, "sourceId": src_id}]
    gathered = gather_handoff_context(
        storage,
        chat_id=0,
        handoff_sources=handoff_sources,
        user_intent=user_intent,
        target_harness=target_harness,
        include_current_chat=False,
    )
    raw_text = gathered["rawText"]
    raw_chars = gathered["rawChars"]
    if not raw_text.strip():
        err = "该会话/任务暂无可压缩的原始上下文内容"
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}

    messages = build_compression_messages(
        raw_text,
        mode=mode,
        compress_kind=kind,
        target_harness=target_harness,
        user_intent=user_intent,
    )
    use_backend = str(backend or "api").strip().lower()
    if use_backend == "instant":
        emit("stage", {"stage": "streaming", "progress": 55, "message": "正在执行极速结构化压缩…", "rawChars": raw_chars})
        compressed_text = instant_compress_text(
            raw_text, mode=mode, compress_kind=kind, target_harness=target_harness, user_intent=user_intent,
        )
        emit("delta", {"delta": compressed_text, "compressedChars": len(compressed_text), "progress": 95})
        model_label = "instant-structural"
    elif use_backend == "cli":
        emit("stage", {"stage": "streaming", "progress": 35, "message": f"正在通过 CLI ({cli_harness}) 压缩…"})
        cli_res = compress_via_cli(runner, cli_harness, messages, cwd=cwd)
        if not cli_res.get("ok"):
            emit("error", cli_res)
            return cli_res
        compressed_text = str(cli_res.get("text") or "").strip()
        model_label = str(cli_res.get("model") or cli_harness)
    else:
        if not provider:
            err = "尚未配置 OpenAI 兼容压缩模型，请先在菜单「模型 API」中添加或改用客户端 CLI 压缩"
            emit("error", {"ok": False, "error": err})
            return {"ok": False, "error": err}
        model_label = str(provider.get("model") or provider.get("name") or "")
        anchors_bind = compaction_core.extract_rich_anchors(raw_text, base_extractor=extract_critical_facts)
        emit("stage", {"stage": "anchoring", "progress": 22, "message": f"已锁定 {len(anchors_bind)} 个关键事实与锚点，准备调用 {model_label}…", "rawChars": raw_chars, "anchorCount": len(anchors_bind)})
        emit("stage", {"stage": "streaming", "progress": 30, "message": f"正在通过 {model_label} 流式压缩…", "rawChars": raw_chars})
        max_tok = compression_output_budget(provider, mode)
        target_chars = {"compact": 800, "balanced": 1800, "detailed": 3200}.get(mode, 1800)
        acc_chars = 0
        thought_chars = 0
        last_thought_stage = 0.0

        def on_thought(delta: str) -> None:
            nonlocal thought_chars, last_thought_stage
            thought_chars += len(delta or "")
            now = time.monotonic()
            if acc_chars == 0 and (now - last_thought_stage) >= 0.2:
                last_thought_stage = now
                prog = min(46, 30 + int(min(16, thought_chars / 110)))
                emit("stage", {"stage": "thinking", "progress": prog, "message": f"压缩模型深度推理中（{model_label} · 已思考 {thought_chars:,} 字）…"})

        def on_delta(delta: str) -> None:
            nonlocal acc_chars
            acc_chars += len(delta)
            progress = min(94, int(36 + min(1.0, acc_chars / max(400, target_chars)) * 58))
            emit("delta", {"delta": delta, "compressedChars": acc_chars, "progress": progress})

        try:
            res = openai_api.stream_chat_completion(
                provider,
                messages,
                max_tokens=max_tok,
                on_delta=on_delta,
                on_thought=on_thought,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            err = str(exc)
            emit("error", {"ok": False, "error": err})
            return {"ok": False, "error": err}
        compressed_text = str(res.get("text") or "").strip()
        model_label = str(res.get("model") or model_label)

    validation = validate_compression_fidelity(raw_text, compressed_text, compress_kind=kind, mode=mode)
    backfilled_count = 0
    if use_backend != "instant" and compressed_text and validation.get("missingFacts"):
        max_bf_chars = max(180, min(900, int(raw_chars * 0.28)))
        updated_text, backfilled_count = compaction_core.backfill_missing_anchors_markdown(
            compressed_text,
            validation,
            max_items=8,
            max_chars=max_bf_chars,
        )
        if backfilled_count > 0:
            suffix = updated_text[len(compressed_text):]
            compressed_text = updated_text
            if suffix:
                emit("delta", {"delta": suffix, "compressedChars": len(compressed_text), "progress": 98})
            validation = validate_compression_fidelity(raw_text, compressed_text, compress_kind=kind, mode=mode)

    compressed_chars = len(compressed_text)
    reduction_pct = round(max(0.0, (1.0 - (compressed_chars / max(1, raw_chars))) * 100.0), 1)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    saved = storage.save_compressed_context(
        key,
        task_id=int(task_id or 0),
        mode=kind,
        backend=use_backend,
        model=model_label,
        compressed_text=compressed_text,
        raw_chars=raw_chars,
        compressed_chars=compressed_chars,
        validation=validation,
    )
    out = {
        "ok": True,
        "algorithm": "atc-v3+",
        "progress": 100,
        "sourceKey": key,
        "mode": kind,
        "backend": use_backend,
        "model": model_label,
        "compressedText": compressed_text,
        "compressed": saved,
        "rawChars": raw_chars,
        "compressedChars": compressed_chars,
        "reductionPct": reduction_pct,
        "elapsedMs": elapsed_ms,
        "autoBackfilledCount": backfilled_count,
        "validation": validation,
    }
    emit("done", out)
    return out
