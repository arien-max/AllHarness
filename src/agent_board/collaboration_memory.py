"""Tiered long-term room memory, configured context compression bridge, structured context packets, and peer @ inquiry parser."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, Callable

from . import context_compressor, openai_api
from .session_discovery import _redact_secrets

MEMORY_MAX_CHARS = 7200
MAX_CORE_FACTS = 16
MAX_DECISIONS = 14
MAX_CONSTRAINTS = 12
MAX_OPEN_QUESTIONS = 10
MAX_RISKS = 10
MAX_EPOCHS = 8
MAX_CRITICAL_ANCHORS = 20
MAX_SNAPSHOTS = 10
MAX_PEER_EXCHANGES_DEFAULT = 4

SETTINGS_KEY = "collaboration_compression"

_MEMORY_SYSTEM_PROMPT = """你是顶级多 Agent 协作群聊的「记忆提炼与上下文压缩引擎」。
你的职责是将多轮群聊讨论、专家分析、成员互问(@)与独立审计结论，提炼为高密度、零幻觉、跨轮次可复用的结构化长期记忆，避免上下文无限膨胀，同时绝对不丢失关键技术事实。

严格遵守：
1. 原文中出现的精确文件路径、行号、函数/类名、API 路由、配置键、实测指标数字与报错原文必须原样保留，严禁改写或编造。
2. 明确区分已验证事实（附证据等级，如 [实测]、[日志]、[代码推断]）与未决问题/剩余风险。
3. 合并重复或过时结论：已被新结论推翻的旧假设或已解决的未决问题应从 openQuestions 中移除。
4. 仅返回严格 JSON 对象（不要包裹在多余解释中）：
{
  "summary": "不超过 800 字的核心脉络与当前共识",
  "coreFacts": ["[证据等级] 关键已验证事实（最多16条）"],
  "decisions": ["已确认的设计/业务/实现决策（最多14条）"],
  "constraints": ["硬规则/用户明确要求/边界约束（最多12条）"],
  "openQuestions": ["仍待解决或核实的问题（最多10条）"],
  "risks": ["已识别的剩余风险或局限（最多10条）"],
  "epochDigest": "本阶段 1-2 句话精炼纪要"
}"""


def _norm_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _clean_list(items: Any, limit: int, item_max: int = 360) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = _redact_secrets(re.sub(r"\s+", " ", str(raw or "")).strip())
        if not s:
            continue
        if len(s) > item_max:
            s = s[: item_max - 1] + "…"
        k = _norm_key(s)
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def default_room_memory(room_id: str) -> dict[str, Any]:
    return {
        "id": str(room_id or ""),
        "roomId": str(room_id or ""),
        "summary": "",
        "coreFacts": [],
        "decisions": [],
        "constraints": [],
        "openQuestions": [],
        "risks": [],
        "criticalFacts": [],
        "epochs": [],
        "pinnedNotes": "",
        "distilledUpToSeq": 0,
        "distilledRunIds": [],
        "compressionModel": "",
        "compressionBackend": "structural",
        "fallbackReason": "",
        "fidelity": None,
        "rawChars": 0,
        "compressedChars": 0,
        "reductionPct": 0.0,
        "updatedAt": 0.0,
        "version": 0,
    }


def normalize_room_memory(raw: dict[str, Any] | None, room_id: str) -> dict[str, Any]:
    base = default_room_memory(room_id)
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    out["id"] = str(room_id or raw.get("id") or "")
    out["roomId"] = str(room_id or raw.get("roomId") or "")
    out["summary"] = _redact_secrets(str(raw.get("summary") or "").strip())[:1600]
    out["coreFacts"] = _clean_list(raw.get("coreFacts"), MAX_CORE_FACTS)
    out["decisions"] = _clean_list(raw.get("decisions"), MAX_DECISIONS)
    out["constraints"] = _clean_list(raw.get("constraints"), MAX_CONSTRAINTS)
    out["openQuestions"] = _clean_list(raw.get("openQuestions"), MAX_OPEN_QUESTIONS)
    out["risks"] = _clean_list(raw.get("risks"), MAX_RISKS)
    out["criticalFacts"] = _clean_list(raw.get("criticalFacts"), MAX_CRITICAL_ANCHORS, 220)
    epochs = raw.get("epochs") if isinstance(raw.get("epochs"), list) else []
    cleaned_epochs: list[dict[str, Any]] = []
    for ep in epochs[-MAX_EPOCHS:]:
        if isinstance(ep, dict) and str(ep.get("digest") or "").strip():
            cleaned_epochs.append(
                {
                    "at": float(ep.get("at") or time.time()),
                    "upToSeq": int(ep.get("upToSeq") or 0),
                    "digest": _redact_secrets(str(ep.get("digest") or "").strip())[:320],
                    "runIds": [str(x) for x in (ep.get("runIds") or []) if x][:12],
                }
            )
    out["epochs"] = cleaned_epochs
    out["pinnedNotes"] = _redact_secrets(str(raw.get("pinnedNotes") or "").strip())[:1500]
    out["distilledUpToSeq"] = max(0, int(raw.get("distilledUpToSeq") or 0))
    out["distilledRunIds"] = list(dict.fromkeys(str(x) for x in (raw.get("distilledRunIds") or []) if x))[-100:]
    out["compressionModel"] = str(raw.get("compressionModel") or "")[:160]
    out["compressionBackend"] = str(raw.get("compressionBackend") or "structural")[:40]
    out["fallbackReason"] = _redact_secrets(str(raw.get("fallbackReason") or ""))[:240]
    out["fidelity"] = raw.get("fidelity") if isinstance(raw.get("fidelity"), dict) else None
    out["rawChars"] = max(0, int(raw.get("rawChars") or 0))
    out["compressedChars"] = max(0, int(raw.get("compressedChars") or 0))
    out["reductionPct"] = float(raw.get("reductionPct") or 0.0)
    out["updatedAt"] = float(raw.get("updatedAt") or 0.0)
    out["version"] = int(raw.get("version") or 0)
    return out


def load_compression_prefs(store: Any) -> dict[str, Any]:
    if store is None:
        return {}
    saved = store.get("settings", SETTINGS_KEY)
    return dict(saved) if isinstance(saved, dict) else {}


def save_compression_prefs(store: Any, prefs: dict[str, Any] | None) -> dict[str, Any]:
    if store is None or not isinstance(prefs, dict):
        return {}
    clean = {
        "id": SETTINGS_KEY,
        "backend": str(prefs.get("backend") or "auto").strip().lower()[:20],
        "providerId": str(prefs.get("providerId") or "").strip()[:120],
        "cliHarness": str(prefs.get("cliHarness") or "").strip()[:80],
        "mode": str(prefs.get("mode") or "balanced").strip().lower()[:20],
    }
    if clean["backend"] not in ("auto", "api", "cli", "instant"):
        clean["backend"] = "auto"
    if clean["mode"] not in ("compact", "balanced", "detailed"):
        clean["mode"] = "balanced"
    return store.save("settings", clean)


def _has_valid_http_url(provider: dict[str, Any] | None) -> bool:
    url = str((provider or {}).get("baseUrl") or "").strip().lower()
    return url.startswith("http://") or url.startswith("https://")


def resolve_compressor_info(board: Any, store: Any = None, prefs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a safe public descriptor of the active compression engine without probing CLIs unless requested."""
    stored = load_compression_prefs(store)
    merged = {**stored, **(prefs if isinstance(prefs, dict) else {})}
    backend = str(merged.get("backend") or "auto").strip().lower()
    if backend not in ("auto", "api", "cli", "instant"):
        backend = "auto"
    provider_id = str(merged.get("providerId") or "").strip()
    cli_harness = str(merged.get("cliHarness") or "").strip()
    mode = str(merged.get("mode") or "balanced").strip().lower()
    if mode not in ("compact", "balanced", "detailed"):
        mode = "balanced"

    openai_store = getattr(getattr(board, "runner", None), "openai_store", None)
    provider = None
    if openai_store is not None and backend in ("auto", "api"):
        try:
            provider = openai_store.get_provider(provider_id, purpose="compress", include_secret=False)
        except Exception:
            provider = None

    if backend == "instant":
        return {
            "backend": "instant",
            "providerId": "",
            "cliHarness": "",
            "model": "instant-structural",
            "label": "结构化极速提炼",
            "available": True,
            "mode": mode,
        }
    if backend == "cli" and cli_harness:
        return {
            "backend": "cli",
            "providerId": "",
            "cliHarness": cli_harness,
            "model": cli_harness,
            "label": f"CLI · {cli_harness}",
            "available": True,
            "mode": mode,
        }
    if provider and _has_valid_http_url(provider):
        model_name = str(provider.get("model") or provider.get("name") or provider.get("id") or "")
        return {
            "backend": "api",
            "providerId": str(provider.get("id") or ""),
            "cliHarness": cli_harness,
            "model": model_name,
            "label": str(provider.get("name") or model_name),
            "available": True,
            "mode": mode,
        }
    return {
        "backend": "structural",
        "providerId": str((provider or {}).get("id") or ""),
        "cliHarness": cli_harness,
        "model": "structural-local",
        "label": "本地结构化记忆提炼",
        "available": True,
        "mode": mode,
    }


def _resolve_compressor_provider_secret(board: Any, provider_id: str = "") -> dict[str, Any] | None:
    openai_store = getattr(getattr(board, "runner", None), "openai_store", None)
    if openai_store is None:
        return None
    try:
        provider = openai_store.get_provider(provider_id, purpose="compress", include_secret=True)
    except Exception:
        return None
    if not provider or not _has_valid_http_url(provider):
        return None
    return dict(provider)


def _extract_json_block(raw_text: str) -> dict[str, Any] | None:
    s = str(raw_text or "").strip()
    if not s:
        return None
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(s[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _build_incremental_transcript(
    prev_memory: dict[str, Any],
    new_runs: list[dict[str, Any]],
    new_messages: list[dict[str, Any]],
    expert_names: dict[str, str],
    max_chars: int = 36000,
) -> str:
    parts: list[str] = []
    if prev_memory.get("summary") or prev_memory.get("coreFacts") or prev_memory.get("decisions"):
        parts.append("## 已有群聊核心记忆\n" + render_memory_for_prompt(prev_memory, max_chars=4200))

    if new_runs:
        run_lines = ["## 本阶段新增任务与交付"]
        for run in new_runs:
            obj = str(run.get("objective") or "").strip()
            status = str(run.get("status") or "")
            run_lines.append(f"### 任务 {str(run.get('id') or '')[:8]}（状态: {status}）\n目标: {obj[:800]}")
            ledger = run.get("ledger") if isinstance(run.get("ledger"), dict) else {}
            if ledger.get("facts") or ledger.get("decisions"):
                run_lines.append(build_ledger_prompt_block(ledger, max_chars=1200))
            for tid, res_text in (run.get("results") or {}).items():
                run_lines.append(f"#### 子任务 {tid} 结论摘要\n" + extract_structured_highlights(str(res_text or ""), limit=1200))
            for ex in (run.get("peerExchanges") or [])[-4:]:
                q = str(ex.get("question") or "")[:240]
                a = extract_structured_highlights(str(ex.get("answer") or ""), limit=500)
                run_lines.append(f"- 成员互问 {ex.get('fromName', '')} -> @{ex.get('toName', '')}: {q}\n  回复: {a}")
            review = run.get("review") if isinstance(run.get("review"), dict) else {}
            if review:
                run_lines.append(
                    f"- 独立审计 ({review.get('verdict', '')}): "
                    + "; ".join(str(x) for x in (review.get("findings") or [])[:5])
                )
                if review.get("limitations"):
                    run_lines.append("- 审计限制: " + "; ".join(str(x) for x in (review.get("limitations") or [])[:4]))
            if run.get("final"):
                run_lines.append("#### 汇总交付\n" + extract_structured_highlights(str(run.get("final") or ""), limit=1400))
            acc = run.get("acceptance") if isinstance(run.get("acceptance"), dict) else {}
            if acc.get("note"):
                run_lines.append(f"- 人工验收记录: {str(acc['note'])[:400]}")
        parts.append("\n".join(run_lines))

    if new_messages:
        msg_lines = ["## 增量群聊对话流"]
        for m in new_messages[-60:]:
            sender = str(m.get("sender") or "")
            if sender == "system" and m.get("step") not in ("review", "memory", "auto-accept", "error"):
                continue
            who = "用户" if sender == "user" else ("验收官" if sender == "operator" else ("系统" if sender == "system" else expert_names.get(sender, sender)))
            body = extract_structured_highlights(str(m.get("text") or ""), limit=900)
            if body:
                msg_lines.append(f"[{who} · {m.get('step') or 'chat'}]: {body}")
        if len(msg_lines) > 1:
            parts.append("\n".join(msg_lines))

    joined = _redact_secrets("\n\n".join(parts).strip())
    if len(joined) > max_chars:
        head = int(max_chars * 0.45)
        tail = max_chars - head - 40
        joined = joined[:head] + "\n…[历史中段已按预算折叠]…\n" + joined[-tail:]
    return joined


def _structural_distill(
    prev_memory: dict[str, Any],
    new_runs: list[dict[str, Any]],
    raw_text: str,
    critical_anchors: list[str],
) -> dict[str, Any]:
    compressed = context_compressor.instant_compress_text(raw_text, mode="balanced", compress_kind="full")
    facts = list(prev_memory.get("coreFacts") or [])
    decisions = list(prev_memory.get("decisions") or [])
    constraints = list(prev_memory.get("constraints") or [])
    open_qs = list(prev_memory.get("openQuestions") or [])
    risks = list(prev_memory.get("risks") or [])
    digests: list[str] = []

    for run in new_runs:
        obj = re.sub(r"\s+", " ", str(run.get("objective") or "")).strip()[:160]
        if obj:
            digests.append(f"{obj} ({run.get('status') or ''})")
        ledger = run.get("ledger") if isinstance(run.get("ledger"), dict) else {}
        facts.extend(ledger.get("facts") or [])
        decisions.extend(ledger.get("decisions") or [])
        open_qs.extend(ledger.get("openQuestions") or [])
        for ex in run.get("peerExchanges") or []:
            if ex.get("answer"):
                facts.append(f"@{ex.get('toName', '')} 确认: {str(ex.get('answer') or '')[:180]}")
        review = run.get("review") if isinstance(run.get("review"), dict) else {}
        for f in review.get("findings") or []:
            facts.append(f"[审计:{review.get('verdict', '')}] {f}")
        for lim in review.get("limitations") or []:
            risks.append(str(lim))
        acc = run.get("acceptance") if isinstance(run.get("acceptance"), dict) else {}
        if acc.get("note"):
            decisions.append(f"验收结论: {str(acc['note'])[:200]}")

    for line in raw_text.splitlines():
        s = line.strip(" -*\t")
        if len(s) < 8:
            continue
        if any(k in s for k in ("必须", "禁止", "不得", "约束", "硬规则")) and len(constraints) < MAX_CONSTRAINTS:
            constraints.append(s[:220])

    summary = compressed[:900] if compressed else prev_memory.get("summary") or ""
    epoch_digest = "；".join(digests)[:280] if digests else (summary[:200] if summary else "")
    return {
        "summary": summary,
        "coreFacts": _clean_list(facts, MAX_CORE_FACTS),
        "decisions": _clean_list(decisions, MAX_DECISIONS),
        "constraints": _clean_list(constraints, MAX_CONSTRAINTS),
        "openQuestions": _clean_list(open_qs, MAX_OPEN_QUESTIONS),
        "risks": _clean_list(risks, MAX_RISKS),
        "criticalFacts": _clean_list(list(prev_memory.get("criticalFacts") or []) + critical_anchors, MAX_CRITICAL_ANCHORS, 220),
        "epochDigest": epoch_digest,
    }


def distill_memory(
    board: Any,
    store: Any,
    room_id: str,
    *,
    prefs: dict[str, Any] | None = None,
    force: bool = False,
    complete_fn: Callable[[list[dict[str, str]]], str] | None = None,
) -> dict[str, Any]:
    """Distill incremental room runs/messages into bounded Room Core Memory using the configured compressor."""
    room = store.get("room", room_id)
    if not room:
        raise ValueError("群聊不存在")
    prev = normalize_room_memory(store.get("room_memory", room_id), room_id)
    last_seq = int(prev.get("distilledUpToSeq") or 0)
    done_run_ids = set(prev.get("distilledRunIds") or [])

    all_runs = store.runs(room_id=room_id, limit=60, include_archived=False)
    terminal_statuses = ("awaiting_acceptance", "completed", "rejected")
    new_runs = [
        r for r in reversed(all_runs)
        if r.get("status") in terminal_statuses and r.get("id") not in done_run_ids
    ]
    new_messages = store.messages(room_id, after=last_seq, limit=200)
    max_seq = max([last_seq] + [int(m.get("seq") or 0) for m in new_messages])

    if not new_runs and not new_messages and not force:
        return prev

    experts = {e["id"]: e.get("name") or e["id"] for e in store.list("expert", include_archived=True)}
    raw_text = _build_incremental_transcript(prev, new_runs, new_messages, experts)
    if not raw_text.strip():
        return prev

    info = resolve_compressor_info(board, store=store, prefs=prefs)
    critical_anchors = [f"{f['kind']}: {f['text']}" for f in context_compressor.extract_critical_facts(raw_text)]
    messages = [
        {"role": "system", "content": _MEMORY_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"压缩档位：{info['mode']}。\n请提炼并合并以下群聊记忆与增量讨论：\n\n{raw_text}",
        },
    ]

    extracted: dict[str, Any] | None = None
    used_backend = "structural"
    used_model = "structural-local"
    fallback_reason = ""

    if complete_fn is not None:
        try:
            raw_out = complete_fn(messages)
            extracted = _extract_json_block(raw_out) or {"summary": str(raw_out or "")[:900]}
            used_backend = "custom"
            used_model = info.get("model") or "custom-compressor"
        except Exception as exc:
            fallback_reason = str(exc)[:200]
    elif info["backend"] == "cli" and info.get("cliHarness"):
        cwd = ""
        pid = room.get("projectId") or ""
        if pid and hasattr(board, "storage") and hasattr(board.storage, "get_project"):
            proj = board.storage.get_project(pid) or {}
            cwd = str(proj.get("rootPath") or "")
        cli_res = context_compressor.compress_via_cli(getattr(board, "runner", None), info["cliHarness"], messages, cwd=cwd, timeout=60.0)
        if cli_res.get("ok"):
            raw_out = str(cli_res.get("text") or "")
            extracted = _extract_json_block(raw_out) or {"summary": raw_out[:900]}
            used_backend = "cli"
            used_model = str(cli_res.get("model") or info["cliHarness"])
        else:
            fallback_reason = str(cli_res.get("error") or "CLI 压缩失败")[:200]
    elif info["backend"] == "api":
        provider = _resolve_compressor_provider_secret(board, info.get("providerId") or "")
        if provider:
            try:
                max_tok = min(4096, context_compressor.compression_output_budget(provider, info["mode"]))
                res = openai_api.stream_chat_completion(provider, messages, max_tokens=max_tok, timeout_sec=60)
                raw_out = str(res.get("text") or res.get("content") or "").strip()
                extracted = _extract_json_block(raw_out) or {"summary": raw_out[:900]}
                used_backend = "api"
                used_model = str(res.get("model") or provider.get("model") or info.get("model") or "")
            except Exception as exc:
                fallback_reason = str(exc)[:200]

    structural = _structural_distill(prev, new_runs, raw_text, critical_anchors)
    if extracted is None:
        extracted = structural
        if info["backend"] == "instant":
            used_backend = "instant"
            used_model = "instant-structural"

    merged = dict(prev)
    merged["summary"] = _redact_secrets(str(extracted.get("summary") or structural["summary"] or prev["summary"]).strip())[:1600]
    merged["coreFacts"] = _clean_list(
        (extracted.get("coreFacts") if isinstance(extracted.get("coreFacts"), list) else []) + structural["coreFacts"],
        MAX_CORE_FACTS,
    )
    merged["decisions"] = _clean_list(
        (extracted.get("decisions") if isinstance(extracted.get("decisions"), list) else []) + structural["decisions"],
        MAX_DECISIONS,
    )
    merged["constraints"] = _clean_list(
        (extracted.get("constraints") if isinstance(extracted.get("constraints"), list) else []) + structural["constraints"],
        MAX_CONSTRAINTS,
    )
    merged["openQuestions"] = _clean_list(
        extracted.get("openQuestions") if isinstance(extracted.get("openQuestions"), list) else structural["openQuestions"],
        MAX_OPEN_QUESTIONS,
    )
    merged["risks"] = _clean_list(
        (extracted.get("risks") if isinstance(extracted.get("risks"), list) else []) + structural["risks"],
        MAX_RISKS,
    )
    merged["criticalFacts"] = structural["criticalFacts"]
    digest = _redact_secrets(str(extracted.get("epochDigest") or structural.get("epochDigest") or "").strip())[:320]
    if digest:
        epochs = list(prev.get("epochs") or [])
        epochs.append(
            {
                "at": time.time(),
                "upToSeq": max_seq,
                "digest": digest,
                "runIds": [str(r.get("id") or "") for r in new_runs][:10],
            }
        )
        merged["epochs"] = epochs[-MAX_EPOCHS:]
    merged["distilledUpToSeq"] = max_seq
    merged["distilledRunIds"] = list(dict.fromkeys(list(done_run_ids) + [str(r.get("id") or "") for r in new_runs]))[-100:]
    merged["compressionModel"] = used_model
    merged["compressionBackend"] = used_backend
    merged["fallbackReason"] = fallback_reason
    merged["updatedAt"] = time.time()

    rendered = render_memory_for_prompt(merged, max_chars=MEMORY_MAX_CHARS)
    fidelity = context_compressor.validate_compression_fidelity(raw_text, rendered, compress_kind="full", mode=info["mode"])
    raw_len = len(raw_text)
    comp_len = len(rendered)
    merged["fidelity"] = fidelity
    merged["rawChars"] = raw_len
    merged["compressedChars"] = comp_len
    merged["reductionPct"] = round(max(0.0, (1.0 - (comp_len / max(1, raw_len))) * 100.0), 1)
    merged = normalize_room_memory(merged, room_id)

    saved = store.save("room_memory", merged)
    snap_id = f"{room_id}:{uuid.uuid4().hex[:10]}"
    store.save(
        "memory_snapshot",
        {
            "id": snap_id,
            "roomId": room_id,
            "at": time.time(),
            "model": used_model,
            "backend": used_backend,
            "rawChars": raw_len,
            "compressedChars": comp_len,
            "reductionPct": saved["reductionPct"],
            "fidelity": fidelity,
            "summary": saved["summary"][:400],
        },
    )
    return saved


def render_memory_for_prompt(memory: dict[str, Any] | None, max_chars: int = 4200) -> str:
    if not isinstance(memory, dict):
        return ""
    sections: list[str] = []
    if memory.get("pinnedNotes"):
        sections.append("[置顶约束/用户偏好]\n" + str(memory["pinnedNotes"]).strip())
    if memory.get("summary"):
        sections.append("[核心共识摘要]\n" + str(memory["summary"]).strip())
    if memory.get("constraints"):
        sections.append("[硬规则与边界]\n" + "\n".join(f"- {x}" for x in memory["constraints"]))
    if memory.get("coreFacts"):
        sections.append("[已验证核心事实]\n" + "\n".join(f"- {x}" for x in memory["coreFacts"]))
    if memory.get("decisions"):
        sections.append("[已确认决策]\n" + "\n".join(f"- {x}" for x in memory["decisions"]))
    if memory.get("openQuestions"):
        sections.append("[未决问题]\n" + "\n".join(f"- {x}" for x in memory["openQuestions"]))
    if memory.get("risks"):
        sections.append("[剩余风险]\n" + "\n".join(f"- {x}" for x in memory["risks"]))
    if memory.get("criticalFacts"):
        sections.append("[关键路径/符号锚点]\n" + " | ".join(str(x) for x in memory["criticalFacts"][:12]))
    text = "\n".join(sections).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 24] + "\n…（长期记忆已按上限裁剪）"


def extract_structured_highlights(text: str, limit: int = 1800) -> str:
    """Condense long expert output while preserving headings, conclusions, evidence paths/numbers, and risks."""
    body = _redact_secrets(str(text or "").strip())
    if len(body) <= limit:
        return body
    keep: list[str] = []
    seen: set[str] = set()
    keywords = ("结论", "证据", "风险", "局限", "未完成", "建议", "实测", "文件", "行号", "REJECT", "PASS", "Error", "Exception")
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        is_heading = s.startswith("#") or s.startswith("##")
        has_kw = any(k in s for k in keywords)
        has_path_or_num = bool(re.search(r"(?:\.[a-z]{1,4}(?::\d+)?|\d+(?:\.\d+)?%)", s))
        if is_heading or has_kw or has_path_or_num:
            k = _norm_key(s)
            if k not in seen:
                seen.add(k)
                keep.append(s[:260])
        if sum(len(x) + 1 for x in keep) >= int(limit * 0.7):
            break
    highlighted = "\n".join(keep)
    remain = limit - len(highlighted) - 32
    if remain > 120:
        return (highlighted + "\n…[结构摘要]…\n" + body[-remain:]).strip()
    return highlighted[:limit]


def build_ledger_prompt_block(ledger: dict[str, Any] | None, max_chars: int = 2400) -> str:
    if not isinstance(ledger, dict):
        return ""
    lines: list[str] = []
    if ledger.get("intent"):
        lines.append(f"意图：{str(ledger['intent']).strip()}")
    if ledger.get("dimensions"):
        lines.append("分析维度：" + "、".join(str(x) for x in ledger["dimensions"][:8]))
    if ledger.get("facts"):
        lines.append("已核实事实：\n" + "\n".join(f"- {x}" for x in ledger["facts"][:10]))
    if ledger.get("assumptions"):
        lines.append("待核验假设：\n" + "\n".join(f"- {x}" for x in ledger["assumptions"][:6]))
    if ledger.get("decisions"):
        lines.append("当前决策：\n" + "\n".join(f"- {x}" for x in ledger["decisions"][:8]))
    if ledger.get("openQuestions"):
        lines.append("待解答疑问：\n" + "\n".join(f"- {x}" for x in ledger["openQuestions"][:6]))
    out = "\n".join(lines).strip()
    return out[:max_chars] if len(out) > max_chars else out


_STRUCTURED_ASK_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\[(?P<tag>阻塞提问|提问|ASK|BLOCKING_ASK)\s+@(?P<target>[^\]\n]+)\]\s*[:：]\s*(?P<q>.+)$",
    re.IGNORECASE,
)
_INLINE_ASK_RE = re.compile(r"@(?P<target>[^\s@,:：;；()（）\[\]]{1,40})\s*(?P<q>.+)")
_QUESTION_CUE_RE = re.compile(r"(?:[?？]$|请问|核实|确认|查一下|能否|是否|帮看|怎么|为什么|多少)")


def _strip_code_blocks(text: str) -> str:
    return re.sub(r"```[\s\S]*?```", "\n", str(text or ""))


def extract_peer_questions(
    output: str,
    from_expert_id: str,
    team: dict[str, dict[str, Any]],
    room: dict[str, Any] | None = None,
    max_items: int = 2,
) -> list[dict[str, Any]]:
    """Parse explicit or natural @peer questions from an agent's output, ignoring code fences and reviewers."""
    cleaned = _strip_code_blocks(output)
    candidates = [
        exp for eid, exp in (team or {}).items()
        if eid != from_expert_id
        and exp.get("enabled", True) is not False
        and exp.get("role") != "reviewer"
    ]
    candidates.sort(key=lambda x: len(str(x.get("name") or "")), reverse=True)
    if not candidates:
        return []

    by_name = {str(x.get("name") or "").strip(): x for x in candidates if str(x.get("name") or "").strip()}
    results: list[dict[str, Any]] = []
    seen_fp: set[str] = set()

    def _match_target(raw_target: str) -> dict[str, Any] | None:
        t = str(raw_target or "").strip()
        if t in by_name:
            return by_name[t]
        for exp in candidates:
            nm = str(exp.get("name") or "").strip()
            if nm and (t == nm or t.startswith(nm)):
                return exp
        return None

    def _push(target_exp: dict[str, Any], question: str, blocking: bool) -> None:
        q = _redact_secrets(re.sub(r"\s+", " ", str(question or "")).strip())
        if len(q) < 4:
            return
        q = q[:600]
        fp = hashlib.sha256(f"{from_expert_id}->{target_exp['id']}:{_norm_key(q)}".encode("utf-8")).hexdigest()[:16]
        if fp in seen_fp:
            return
        seen_fp.add(fp)
        results.append(
            {
                "toExpertId": target_exp["id"],
                "toName": target_exp.get("name") or target_exp["id"],
                "question": q,
                "blocking": bool(blocking),
                "fingerprint": fp,
            }
        )

    for line in cleaned.splitlines():
        if len(results) >= max_items:
            break
        m = _STRUCTURED_ASK_RE.match(line)
        if m:
            target = _match_target(m.group("target"))
            if target:
                tag = m.group("tag").lower()
                _push(target, m.group("q"), blocking=("阻塞" in tag or "blocking" in tag))
            continue
        if "@" in line:
            for exp in candidates:
                nm = str(exp.get("name") or "").strip()
                if not nm:
                    continue
                marker = "@" + nm
                idx = line.find(marker)
                if idx < 0:
                    continue
                tail = line[idx + len(marker) :].lstrip(" :：,，")
                if tail and _QUESTION_CUE_RE.search(tail):
                    _push(exp, tail, blocking=False)
                    break

    return results[:max_items]
