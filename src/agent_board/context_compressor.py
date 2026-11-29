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

from . import openai_api, session_discovery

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

_SYSTEM_PROMPT = """你是一名顶尖的 AI 工程任务交接上下文压缩专家。
你的唯一职责是将冗长的多轮 AI 对话、客户端会话记录与操作员意图，提炼为一份**高信噪比、零幻觉、可直接交接给下一个模型无缝续作的精华交接包**。

严格遵守以下原则：
1. **绝对保真关键事实**：原文中出现的文件路径（如 `tools/agent_board/api.py`）、行号、函数/类名、API 路由、配置键名、命令、报错原文与实测数字必须原样保留，严禁改写或猜测不存在的路径/符号。
2. **剔除过程噪声**：删除寒暄、重复的试错过程、冗长的工具原始输出和已过时的中间假设，只保留最终有效结论与现存问题。
3. **区分已完成与未完成**：明确区分「已改完且已验证」、「已改完待验证」、「尚未开始/阻塞中」，避免下一个模型重复返工或漏做。
4. **严格按以下结构输出 Markdown**：
## 1. 核心目标与当前状态
- 一句话概括任务终极目标、当前所处阶段与目标工作区/客户端。

## 2. 已完成工作与精确落点
- 按模块/文件列出已完成的改动、关键符号/接口与验证结果（带文件:符号）。

## 3. 关键约束与技术决策
- 架构约定、不可违反的硬规则、已踩过的坑与选型理由。

## 4. 未完成项与当前阻塞
- 剩余待办清单、待修复问题或报错原文（若无则写「暂无阻塞，进入收尾/下一步」）。

## 5. 下一步精确执行指令
- 给下一个模型的可直接动手的第一步、第二步动作与验收标准。"""

_FULL_SYSTEM_PROMPT = """你是一名顶尖的 AI 工程对话全文高保真压缩专家。
你的职责是将整段原始多轮对话与上下文记录压缩为一份**信息无损、结构清晰、可直接替代长上下文阅读的全文摘要**。

严格遵守以下原则：
1. **保留全部关键事实**：所有出现过的文件路径、符号/函数/接口名、配置项、执行命令、实测数据、报错原文必须完整保留，不得编造或改写。
2. **按主题/时间线还原脉络**：保留用户需求演变、关键讨论结论、代码改动与验证状态，只剔除寒暄与重复冗余的中间输出。
3. **输出结构**：
## 1. 背景与核心诉求
## 2. 关键技术方案与改动清单
## 3. 验证结果与实测数据
## 4. 遗留问题与关键注意事项"""


def estimate_tokens(text: str) -> int:
    s = str(text or "")
    if not s:
        return 0
    return max(1, int(round(len(s) / 3.2)))


def _redact(text: str) -> str:
    fn = getattr(session_discovery, "_redact_secrets", None)
    if callable(fn):
        try:
            return str(fn(text))
        except Exception:
            pass
    return str(text or "")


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

    cid = int(chat_id or 0)
    if include_current_chat and cid > 0 and storage is not None:
        chat = storage.get_chat_session(cid)
        if chat:
            msgs = storage.list_chat_messages(cid, limit=400) or []
            lines: list[str] = []
            for m in msgs:
                role = str(m.get("role") or "user")
                kind = str(m.get("kind") or "text")
                content = str(m.get("content") or "").strip()
                if not content:
                    continue
                if kind == "tool":
                    content = content[:500] + ("…[tool clipped]" if len(content) > 500 else "")
                elif kind == "thought":
                    content = content[:400] + ("…[thought clipped]" if len(content) > 400 else "")
                elif len(content) > 4500:
                    content = content[:2800] + "\n…[middle clipped]…\n" + content[-1200:]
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
    elif str(user_intent or "").strip():
        sections.append(f"## 操作员本轮交接意图\n{_redact(str(user_intent).strip())}")

    raw_text = "\n\n---\n\n".join(s for s in sections if s.strip())
    if len(raw_text) > max_chars:
        head = int(max_chars * 0.65)
        tail = max_chars - head - 40
        raw_text = raw_text[:head] + "\n\n…[超长上下文中间部分已截断]…\n\n" + raw_text[-tail:]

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
    """Deterministic sub-100ms structural context compressor with zero external API calls."""
    text = _redact(str(raw_text or "").strip())
    if not text:
        return ""
    budget = {"compact": 1200, "balanced": 3000, "detailed": 6000}.get(mode, 3000)

    # Extract file paths, API routes, and error/status lines deterministically
    files = list(dict.fromkeys(re.findall(
        r"(?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.(?:py|js|ts|tsx|vue|java|md|json|yml|yaml|sql|css|html|sh|ps1|bat)\b",
        text,
    )))[:28]
    routes = list(dict.fromkeys(re.findall(r"/(?:_board|_deploy|api)/[\w./{}-]+", text)))[:18]
    diag_lines: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or len(s) < 6:
            continue
        if any(k in s for k in ("Traceback", "Error:", "Exception", "FAIL", "PASS", "OK", "exit=", "AssertionError", "python ", "mvn ", "npm ", "node ")):
            if s not in diag_lines:
                diag_lines.append(s[:220])
            if len(diag_lines) >= 14:
                break

    # Extract user/assistant turns if present
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    first_para = paragraphs[0][:600] if paragraphs else ""
    tail_paras = "\n\n".join(p[:550] for p in paragraphs[-4:]) if len(paragraphs) > 1 else ""

    sections = [
        "## 1. 核心目标与交接意图",
        f"- **原始上下文规模**：{len(text):,} 字符（~{estimate_tokens(text):,} tokens） | **压缩模式**：`instant/{mode}/{compress_kind}`",
    ]
    if user_intent.strip():
        sections.append(f"- **操作员最新指令**：{_redact(user_intent.strip())}")
    if first_para:
        sections.append(f"- **初始上下文**：{first_para}")

    if files or routes:
        sections.append("\n## 2. 涉及文件与接口落点")
        if files:
            sections.append("- **关键文件**：" + ", ".join(f"`{f}`" for f in files))
        if routes:
            sections.append("- **接口路由**：" + ", ".join(f"`{r}`" for r in routes))

    if diag_lines or tail_paras:
        sections.append("\n## 3. 关键进展、验证与最新结论")
        if diag_lines:
            sections.extend(f"- `{d}`" for d in diag_lines[:10])
        if tail_paras:
            sections.append(f"\n{tail_paras}")

    sections.extend([
        "\n## 4. 下一步执行指引",
        f"- 请 **{target_harness or '接手模型'}** 先核对上述关键文件与当前工作区 diff，勿重复已完成步骤，直接补齐剩余缺口并运行定向验证。",
    ])
    out = "\n".join(sections).strip()
    if len(out) > budget:
        out = out[: budget - 24] + "\n…[按档位截断]…"
    return out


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
        }
        emit("done", out)
        return out

    if not provider:
        err = "尚未配置 OpenAI 兼容压缩模型，请先添加 API 配置或使用「极速快压」"
        emit("error", {"ok": False, "error": err})
        return {"ok": False, "error": err}

    model_name = str(provider.get("model") or provider.get("name") or "")
    emit("stage", {
        "stage": "preparing",
        "progress": 25,
        "message": f"上下文采集完成（{raw_chars:,} 字 / 约 {raw_tokens:,} tokens），准备调用 {model_name}…",
        "rawChars": raw_chars,
        "rawTokens": raw_tokens,
        "sourceCount": gathered["sourceCount"],
        "messageCount": gathered["messageCount"],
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
    max_tok = min(int(provider.get("maxTokens") or 4096), 4096 if mode != "detailed" else 6144)

    emit("stage", {
        "stage": "streaming",
        "progress": 35,
        "message": f"正在通过 {model_name} 流式提炼交接精华…",
    })

    acc_chars = 0
    last_emit = 0.0

    def on_thought(delta: str) -> None:
        emit("thought", {"delta": delta})

    def on_delta(delta: str) -> None:
        nonlocal acc_chars, last_emit
        acc_chars += len(delta)
        now = time.monotonic()
        ratio_prog = min(1.0, acc_chars / max(400, target_chars))
        progress = min(95, int(35 + ratio_prog * 60))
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
            temperature=min(0.3, float(provider.get("temperature") or 0.2)),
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
    compressed_chars = len(compressed_text)
    compressed_tokens = estimate_tokens(compressed_text)
    reduction_pct = round(max(0.0, (1.0 - (compressed_chars / max(1, raw_chars))) * 100.0), 1)
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    out = {
        "ok": True,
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
            temp_file = _write_temp_prompt("flowops-compress-devin-", prompt_text)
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
                temp_file = _write_temp_prompt("flowops-compress-opencode-", prompt_text)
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
                temp_file = _write_temp_prompt("flowops-compress-aider-", prompt_text)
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
        emit("stage", {"stage": "streaming", "progress": 30, "message": f"正在通过 {model_label} 流式压缩…", "rawChars": raw_chars})
        max_tok = min(int(provider.get("maxTokens") or 4096), 4096 if mode != "detailed" else 6144)
        target_chars = {"compact": 800, "balanced": 1800, "detailed": 3200}.get(mode, 1800)
        acc_chars = 0

        def on_delta(delta: str) -> None:
            nonlocal acc_chars
            acc_chars += len(delta)
            progress = min(95, int(30 + min(1.0, acc_chars / max(400, target_chars)) * 65))
            emit("delta", {"delta": delta, "compressedChars": acc_chars, "progress": progress})

        try:
            res = openai_api.stream_chat_completion(
                provider,
                messages,
                temperature=min(0.3, float(provider.get("temperature") or 0.2)),
                max_tokens=max_tok,
                on_delta=on_delta,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            err = str(exc)
            emit("error", {"ok": False, "error": err})
            return {"ok": False, "error": err}
        compressed_text = str(res.get("text") or "").strip()
        model_label = str(res.get("model") or model_label)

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
    )
    out = {
        "ok": True,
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
    }
    emit("done", out)
    return out
