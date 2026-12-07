"""Tiered long-term room memory, configured context compression bridge, structured context packets, and peer @ inquiry parser."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from typing import Any, Callable

from . import compaction_core, context_compressor, openai_api
from .session_discovery import _redact_secrets

MEMORY_MAX_CHARS = 16000
MAX_CORE_FACTS = 24
MAX_DECISIONS = 18
MAX_CONSTRAINTS = 16
MAX_OPEN_QUESTIONS = 14
MAX_RISKS = 14
MAX_RESEARCH_PROCESS = 16
MAX_FORMULAS_SPECS = 16
MAX_DOC_POINTERS = 20
MAX_ARCHIVE_DOCS = 20
MAX_EPOCHS = 12
MAX_CRITICAL_ANCHORS = 40
MAX_SNAPSHOTS = 10
MAX_PEER_EXCHANGES_DEFAULT = 4

SETTINGS_KEY = "collaboration_compression"

_MEMORY_SYSTEM_PROMPT = """你是顶级多 Agent 科研与量化协作群聊的「ATC v3 无损记忆提炼与文档指针引擎」。
你的职责是将多轮群聊讨论、科研推演、实验验证、SQL/公式、成员互问(@)与独立审计结论，提炼为高密度、零失真、跨轮次可复用的结构化科研长期记忆。

严格遵守：
1. 原文中出现的精确文件路径、行号、实验目录（如 experiments/...）、无损档案指针（archive:...#L...）、函数/类名、表/字段名、SQL 语句、数学公式、实测指标数字及报错原文必须原样保留，严禁改写或编造。
2. 严格保留证据等级（如 [A级·实测]、[B级·源码/日志]、[C级·推导/未验证]），严禁将 C 级或未验证假设升级为实测结论。
3. 完整保留研究推演脉络（假设 → 实验设计/样本内外切分 → 验证方法 → 证伪死胡同），防止后续轮次重复踩坑。
4. 仅返回严格 JSON 对象（不要包裹在多余解释中）：
{
  "summary": "不超过 1200 字的核心研究结论、当前共识与关键验收进展",
  "coreFacts": ["[A/B/C级证据] 关键已核实事实与核心数值（最多20条）"],
  "researchProcess": ["假设→实验/样本切分→验证步骤→阶段结论或证伪原因（最多14条）"],
  "formulasAndSpecs": ["核心数学公式、因子表达式、关键SQL或成本/滑点口径（最多14条）"],
  "documentPointers": ["指向具体代码文件:行号、实验产物目录或无损原文档案章节指针（最多16条）"],
  "decisions": ["已确认的设计/科研/审计裁定（最多14条）"],
  "constraints": ["硬规则/防过拟合红线/用户明确要求（最多12条）"],
  "openQuestions": ["仍待核实的数据缺口或阻塞项（最多10条）"],
  "risks": ["已识别的剩余风险、样本局限或脆弱假设（最多10条）"],
  "epochDigest": "本阶段 1-2 句话精炼科研纪要"
}"""


def _norm_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


_PROTOCOL_NOISE_RE = re.compile(
    r'^\s*\{\s*"(?:action|verdict|tasks|options|expertId)"\s*:',
    re.IGNORECASE,
)


def _is_protocol_noise(value: str) -> bool:
    s = str(value or "").strip()
    if not s:
        return True
    if _PROTOCOL_NOISE_RE.match(s):
        return True
    if s.startswith("{") and ('"action"' in s[:80] or '"verdict"' in s[:80]) and ('"reason"' in s or '"tasks"' in s or '"findings"' in s):
        return True
    return False


def _clean_list(items: Any, limit: int, item_max: int = 480) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        s = _redact_secrets(re.sub(r"\s+", " ", str(raw or "")).strip())
        if not s or _is_protocol_noise(s):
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
        "researchProcess": [],
        "formulasAndSpecs": [],
        "documentPointers": [],
        "archiveDocs": [],
        "criticalFacts": [],
        "epochs": [],
        "pinnedNotes": "",
        "distilledUpToSeq": 0,
        "compactedUpToSeq": 0,
        "contextClearedUpToSeq": 0,
        "contextClearedAt": 0.0,
        "workingTokens": 0,
        "latestArchiveId": "",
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


def _sanitize_summary_text(raw_summary: str) -> str:
    """Prevent leaked raw/truncated JSON objects from being stored or displayed as summary prose."""
    s = _redact_secrets(str(raw_summary or "").strip())
    if not s:
        return ""
    stripped = s
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    if stripped.startswith("{") and any(k in stripped[:160] for k in ('"summary"', '"coreFacts"', '"decisions"', '"action"')):
        salvaged = _extract_json_block(stripped)
        if isinstance(salvaged, dict):
            val = str(salvaged.get("summary") or salvaged.get("epochDigest") or "").strip()
            if val and not val.startswith("{"):
                return _redact_secrets(val)[:3200]
        return ""
    return s[:3200]


def normalize_room_memory(raw: dict[str, Any] | None, room_id: str) -> dict[str, Any]:
    base = default_room_memory(room_id)
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    out["id"] = str(room_id or raw.get("id") or "")
    out["roomId"] = str(room_id or raw.get("roomId") or "")
    raw_summary_str = str(raw.get("summary") or "").strip()
    salvaged_from_summary = (
        _extract_json_block(raw_summary_str)
        if raw_summary_str.lstrip("`json\n\r\t ").startswith("{") and '"summary"' in raw_summary_str[:160]
        else None
    )
    out["summary"] = _sanitize_summary_text(raw_summary_str)
    out["coreFacts"] = _clean_list(
        (raw.get("coreFacts") if isinstance(raw.get("coreFacts"), list) else [])
        + (salvaged_from_summary.get("coreFacts") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("coreFacts"), list) else []),
        MAX_CORE_FACTS,
    )
    out["decisions"] = _clean_list(
        (raw.get("decisions") if isinstance(raw.get("decisions"), list) else [])
        + (salvaged_from_summary.get("decisions") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("decisions"), list) else []),
        MAX_DECISIONS,
    )
    out["constraints"] = _clean_list(
        (raw.get("constraints") if isinstance(raw.get("constraints"), list) else [])
        + (salvaged_from_summary.get("constraints") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("constraints"), list) else []),
        MAX_CONSTRAINTS,
    )
    out["openQuestions"] = _clean_list(
        (raw.get("openQuestions") if isinstance(raw.get("openQuestions"), list) else [])
        + (salvaged_from_summary.get("openQuestions") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("openQuestions"), list) else []),
        MAX_OPEN_QUESTIONS,
    )
    out["risks"] = _clean_list(
        (raw.get("risks") if isinstance(raw.get("risks"), list) else [])
        + (salvaged_from_summary.get("risks") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("risks"), list) else []),
        MAX_RISKS,
    )
    out["researchProcess"] = _clean_list(
        (raw.get("researchProcess") if isinstance(raw.get("researchProcess"), list) else [])
        + (salvaged_from_summary.get("researchProcess") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("researchProcess"), list) else []),
        MAX_RESEARCH_PROCESS,
    )
    out["formulasAndSpecs"] = _clean_list(
        (raw.get("formulasAndSpecs") if isinstance(raw.get("formulasAndSpecs"), list) else [])
        + (salvaged_from_summary.get("formulasAndSpecs") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("formulasAndSpecs"), list) else []),
        MAX_FORMULAS_SPECS,
        520,
    )
    out["documentPointers"] = _clean_list(
        (raw.get("documentPointers") if isinstance(raw.get("documentPointers"), list) else [])
        + (salvaged_from_summary.get("documentPointers") if isinstance(salvaged_from_summary, dict) and isinstance(salvaged_from_summary.get("documentPointers"), list) else []),
        MAX_DOC_POINTERS,
        320,
    )
    raw_archives = raw.get("archiveDocs") if isinstance(raw.get("archiveDocs"), list) else []
    cleaned_archives: list[dict[str, Any]] = []
    seen_arch: set[str] = set()
    for item in raw_archives[-MAX_ARCHIVE_DOCS:]:
        if not isinstance(item, dict):
            continue
        aid = str(item.get("archiveId") or "").strip()[:120]
        if not aid or aid in seen_arch:
            continue
        seen_arch.add(aid)
        cleaned_archives.append(
            {
                "archiveId": aid,
                "relPath": str(item.get("relPath") or "")[:260],
                "mirrorRelPath": str(item.get("mirrorRelPath") or "")[:260],
                "lineCount": max(0, int(item.get("lineCount") or 0)),
                "rawChars": max(0, int(item.get("rawChars") or 0)),
                "upToSeq": max(0, int(item.get("upToSeq") or 0)),
                "epoch": max(0, int(item.get("epoch") or 0)),
                "sectionCount": max(0, int(item.get("sectionCount") or 0)),
                "kbChunks": max(0, int(item.get("kbChunks") or 0)),
                "createdAt": float(item.get("createdAt") or 0.0),
            }
        )
    out["archiveDocs"] = cleaned_archives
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
    out["compactedUpToSeq"] = max(0, int(raw.get("compactedUpToSeq") or 0))
    out["contextClearedUpToSeq"] = max(0, int(raw.get("contextClearedUpToSeq") or 0))
    out["contextClearedAt"] = float(raw.get("contextClearedAt") or 0.0)
    out["workingTokens"] = max(0, int(raw.get("workingTokens") or 0))
    out["latestArchiveId"] = str(raw.get("latestArchiveId") or (cleaned_archives[-1]["archiveId"] if cleaned_archives else ""))[:120]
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


def _unescape_json_str(raw: str) -> str:
    try:
        return json.loads('"' + raw + '"')
    except Exception:
        return raw.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')


def _salvage_truncated_memory_json(s: str) -> dict[str, Any] | None:
    """Recover fields from truncated JSON returned by a compressor LLM when closing braces/quotes are cut off."""
    if not s or "{" not in s:
        return None
    out: dict[str, Any] = {}
    for key in ("summary", "epochDigest"):
        m = re.search(rf'"{key}"\s*:\s*"((?:\\.|[^"\\])*)(?:"|$)', s)
        if m and m.group(1).strip():
            out[key] = _unescape_json_str(m.group(1).strip())
    for key in ("coreFacts", "decisions", "constraints", "openQuestions", "risks", "researchProcess", "formulasAndSpecs", "documentPointers"):
        m = re.search(rf'"{key}"\s*:\s*\[', s)
        if not m:
            continue
        i = m.end()
        n = len(s)
        items: list[str] = []
        while i < n:
            while i < n and s[i] in " \t\r\n,":
                i += 1
            if i >= n or s[i] == "]":
                break
            if s[i] != '"':
                break
            i += 1
            buf: list[str] = []
            while i < n:
                ch = s[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(ch)
                    buf.append(s[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            val = _unescape_json_str("".join(buf)).strip()
            if val:
                items.append(val)
        if items:
            out[key] = items
    return out if out else None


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
                pass
        if start >= 0:
            salvaged = _salvage_truncated_memory_json(s[start:])
            if salvaged:
                return salvaged
    return None


def _parse_compressor_output(raw_out: str) -> dict[str, Any] | None:
    parsed = _extract_json_block(raw_out)
    if parsed:
        return parsed
    cleaned = _sanitize_summary_text(raw_out)
    if cleaned:
        return {"summary": cleaned[:900]}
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
    research_proc = list(prev_memory.get("researchProcess") or [])
    formulas = list(prev_memory.get("formulasAndSpecs") or [])
    doc_ptrs = list(prev_memory.get("documentPointers") or [])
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
        if any(k in s for k in ("假设", "实验", "Purged", "K-Fold", "样本外", "OOS", "回测", "验证", "证伪", "切分", "对照")) and len(research_proc) < MAX_RESEARCH_PROCESS:
            research_proc.append(s[:320])
        if (any(k in s for k in ("SELECT ", "FROM ", "E[", "Sharpe", "DSR", "fill_rate", "costBps", "滑点", "净期望", "公式")) or re.search(r"[A-Za-z_]\w*\s*=\s*[^=]", s)) and len(formulas) < MAX_FORMULAS_SPECS:
            formulas.append(s[:360])
        if (re.search(r"(?:experiments/[\w./-]+|archive:[\w.:#-]+|[\w./-]+\.(?:py|java|js|ts|vue|sql|md)(?::\d+)?)", s)) and len(doc_ptrs) < MAX_DOC_POINTERS:
            doc_ptrs.append(s[:260])

    summary = compressed[:900] if compressed else prev_memory.get("summary") or ""
    epoch_digest = "；".join(digests)[:280] if digests else (summary[:200] if summary else "")
    return {
        "summary": summary,
        "coreFacts": _clean_list(facts, MAX_CORE_FACTS),
        "researchProcess": _clean_list(research_proc, MAX_RESEARCH_PROCESS),
        "formulasAndSpecs": _clean_list(formulas, MAX_FORMULAS_SPECS, 520),
        "documentPointers": _clean_list(doc_ptrs, MAX_DOC_POINTERS, 320),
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
    emit_progress: bool = False,
    cancel_event: threading.Event | None = None,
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

    from . import collaboration_compaction

    def _chk_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise compaction_core.CompactionCancelledError("用户已取消压缩")

    _chk_cancel()

    def _prog(stage: str, pct: int, detail_msg: str, **extra: Any) -> None:
        if emit_progress and hasattr(collaboration_compaction, "emit_compact_progress"):
            collaboration_compaction.emit_compact_progress(board, room_id, "", stage, pct, detail_msg, **extra)

    info = resolve_compressor_info(board, store=store, prefs=prefs)
    critical_anchors = [f"{f['kind']}: {f['text']}" for f in collaboration_compaction.extract_rich_anchors(raw_text)]
    _prog("anchors", 28, f"已扫描 {len(raw_text):,} 字增量记录，锁定 {len(critical_anchors)} 个科研/代码关键锚点", anchorCount=len(critical_anchors), rawChars=len(raw_text))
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
            extracted = _parse_compressor_output(raw_out)
            used_backend = "custom"
            used_model = info.get("model") or "custom-compressor"
            if extracted is None:
                fallback_reason = "压缩模型输出不完整，已回退结构化提炼"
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
            extracted = _parse_compressor_output(raw_out)
            used_backend = "cli"
            used_model = str(cli_res.get("model") or info["cliHarness"])
            if extracted is None:
                fallback_reason = "CLI 压缩输出不完整，已回退结构化提炼"
        else:
            fallback_reason = str(cli_res.get("error") or "CLI 压缩失败")[:200]
    elif info["backend"] == "api":
        provider = _resolve_compressor_provider_secret(board, info.get("providerId") or "")
        if provider:
            try:
                max_tok = min(4096, context_compressor.compression_output_budget(provider, info["mode"]))
                streamed_chars = 0
                thought_chars = 0
                last_emit_ts = [0.0]

                def _on_mem_thought(chunk: str) -> None:
                    nonlocal thought_chars
                    _chk_cancel()
                    thought_chars += len(chunk or "")
                    now_t = time.monotonic()
                    if emit_progress and (now_t - last_emit_ts[0]) >= 0.2:
                        last_emit_ts[0] = now_t
                        dyn_pct = min(52, 40 + int(min(12, thought_chars / 100)))
                        _prog("distill", dyn_pct, f"记忆提炼深度推理中（已思考 {thought_chars:,} 字）…", streamedChars=streamed_chars, thoughtChars=thought_chars)

                def _on_mem_delta(chunk: str) -> None:
                    nonlocal streamed_chars
                    _chk_cancel()
                    streamed_chars += len(chunk or "")
                    now_t = time.monotonic()
                    if emit_progress and (now_t - last_emit_ts[0]) >= 0.18:
                        last_emit_ts[0] = now_t
                        dyn_pct = min(84, 48 + int(min(36, streamed_chars / 45)))
                        _prog("distill", dyn_pct, f"正在流式提炼长效科研记忆（已生成 {streamed_chars:,} 字）…", streamedChars=streamed_chars, thoughtChars=thought_chars)

                _prog("distill", 40, f"调用 {provider.get('model') or info.get('model') or 'API'} 提炼九维科研记忆…")
                res = openai_api.stream_chat_completion(
                    provider,
                    messages,
                    max_tokens=max_tok,
                    timeout_sec=60,
                    on_delta=_on_mem_delta if emit_progress else None,
                    on_thought=_on_mem_thought if emit_progress else None,
                    cancel_event=cancel_event,
                )
                _chk_cancel()
                raw_out = str(res.get("text") or res.get("content") or "").strip()
                extracted = _parse_compressor_output(raw_out)
                used_backend = "api"
                used_model = str(res.get("model") or provider.get("model") or info.get("model") or "")
                if extracted is None:
                    fallback_reason = "压缩模型输出截断，已自动回退结构化提炼"
            except Exception as exc:
                fallback_reason = str(exc)[:200]

    structural = _structural_distill(prev, new_runs, raw_text, critical_anchors)
    if extracted is None:
        extracted = structural
        if info["backend"] == "instant":
            used_backend = "instant"
            used_model = "instant-structural"

    merged = dict(prev)
    merged["summary"] = _redact_secrets(str(extracted.get("summary") or structural["summary"] or prev["summary"]).strip())[:3200]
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
    merged["researchProcess"] = _clean_list(
        (extracted.get("researchProcess") if isinstance(extracted.get("researchProcess"), list) else []) + structural["researchProcess"],
        MAX_RESEARCH_PROCESS,
    )
    merged["formulasAndSpecs"] = _clean_list(
        (extracted.get("formulasAndSpecs") if isinstance(extracted.get("formulasAndSpecs"), list) else []) + structural["formulasAndSpecs"],
        MAX_FORMULAS_SPECS,
        520,
    )
    merged["documentPointers"] = _clean_list(
        (extracted.get("documentPointers") if isinstance(extracted.get("documentPointers"), list) else []) + structural["documentPointers"],
        MAX_DOC_POINTERS,
        320,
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
    fidelity = collaboration_compaction.validate_rich_fidelity(raw_text, rendered, mode=info["mode"])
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
    _prog("done", 100, f"长效记忆提炼完成（保留 {len(saved.get('coreFacts') or [])} 条核心事实 · 保真度 {fidelity.get('score', 0)}%）", status="done", fidelityScore=fidelity.get("score", 0))
    return saved


def merge_compacted_state_into_room_memory(
    store: Any,
    room_id: str,
    compacted_ctx: dict[str, Any],
    *,
    model: str = "",
    backend: str = "",
) -> dict[str, Any]:
    """将单次 run 的锚定压缩结果无损合并进群聊长期记忆（绝不覆盖用户 pinnedNotes）。"""
    if store is None or not room_id or not isinstance(compacted_ctx, dict):
        return normalize_room_memory(None, room_id)
    prev = normalize_room_memory(store.get("room_memory", room_id), room_id)
    merged = dict(prev)
    new_sum = str(compacted_ctx.get("summary") or "").strip()
    if new_sum:
        merged["summary"] = _redact_secrets(new_sum)[:3200]
    merged["coreFacts"] = _clean_list((compacted_ctx.get("verifiedFacts") or []) + (prev.get("coreFacts") or []), MAX_CORE_FACTS)
    merged["researchProcess"] = _clean_list((compacted_ctx.get("researchProcess") or []) + (prev.get("researchProcess") or []), MAX_RESEARCH_PROCESS)
    merged["formulasAndSpecs"] = _clean_list((compacted_ctx.get("formulasAndSpecs") or []) + (prev.get("formulasAndSpecs") or []), MAX_FORMULAS_SPECS, 520)
    merged["documentPointers"] = _clean_list((compacted_ctx.get("documentPointers") or []) + (prev.get("documentPointers") or []), MAX_DOC_POINTERS, 320)
    merged["decisions"] = _clean_list((compacted_ctx.get("decisions") or []) + (prev.get("decisions") or []), MAX_DECISIONS)
    merged["openQuestions"] = _clean_list(compacted_ctx.get("openQuestions") or [], MAX_OPEN_QUESTIONS)
    merged["risks"] = _clean_list((compacted_ctx.get("risks") or []) + (prev.get("risks") or []), MAX_RISKS)
    merged["criticalFacts"] = _clean_list((compacted_ctx.get("entityAnchors") or []) + (prev.get("criticalFacts") or []), MAX_CRITICAL_ANCHORS, 220)
    arch_doc = compacted_ctx.get("archiveDoc")
    if isinstance(arch_doc, dict) and arch_doc.get("archiveId"):
        arch_list = [a for a in (prev.get("archiveDocs") or []) if isinstance(a, dict) and a.get("archiveId") != arch_doc.get("archiveId")]
        arch_list.append(arch_doc)
        merged["archiveDocs"] = arch_list[-MAX_ARCHIVE_DOCS:]
        merged["latestArchiveId"] = str(arch_doc.get("archiveId") or "")[:120]
    up_seq = int(compacted_ctx.get("compactedUpToSeq") or 0)
    if up_seq > int(prev.get("compactedUpToSeq") or 0):
        merged["compactedUpToSeq"] = up_seq
    if int(compacted_ctx.get("carryoverTokens") or 0) > 0:
        merged["workingTokens"] = int(compacted_ctx["carryoverTokens"])
    if compacted_ctx.get("fidelity"):
        merged["fidelity"] = compacted_ctx["fidelity"]
    merged["compressionModel"] = model or str(compacted_ctx.get("model") or prev.get("compressionModel") or "")
    merged["compressionBackend"] = backend or str(compacted_ctx.get("backend") or prev.get("compressionBackend") or "structural")
    merged["updatedAt"] = time.time()
    normed = normalize_room_memory(merged, room_id)
    saved = store.save("room_memory", normed)
    return saved


def render_memory_for_prompt(memory: dict[str, Any] | None, max_chars: int = 9600) -> str:
    if not isinstance(memory, dict):
        return ""
    budget = max(800, int(max_chars or 9600))
    raw_sections: list[tuple[float, str]] = []
    if memory.get("pinnedNotes"):
        raw_sections.append((0.12, "[置顶约束/用户偏好]\n" + str(memory["pinnedNotes"]).strip()))
    if memory.get("constraints"):
        raw_sections.append((0.10, "[硬规则与边界]\n" + "\n".join(f"- {x}" for x in memory["constraints"])))
    if memory.get("summary"):
        raw_sections.append((0.18, "[核心共识与研究结论]\n" + str(memory["summary"]).strip()))
    if memory.get("coreFacts"):
        raw_sections.append((0.17, "[已验证核心事实(含证据分级)]\n" + "\n".join(f"- {x}" for x in memory["coreFacts"])))
    if memory.get("researchProcess"):
        raw_sections.append((0.13, "[研究推演与实验过程]\n" + "\n".join(f"- {x}" for x in memory["researchProcess"])))
    if memory.get("formulasAndSpecs"):
        raw_sections.append((0.11, "[核心公式/SQL/技术规格]\n" + "\n".join(f"- {x}" for x in memory["formulasAndSpecs"])))
    if memory.get("decisions"):
        raw_sections.append((0.11, "[已确认决策]\n" + "\n".join(f"- {x}" for x in memory["decisions"])))
    if memory.get("documentPointers"):
        ptr_note = "（如需核对原始长表、完整SQL或逐行推导，请按指针读取无损原文档案或源码对应行段，严禁猜测编造）\n"
        raw_sections.append((0.09, "[无损原文档案与具体文档指针]\n" + ptr_note + "\n".join(f"- {x}" for x in memory["documentPointers"])))
    if memory.get("openQuestions"):
        raw_sections.append((0.07, "[未决问题]\n" + "\n".join(f"- {x}" for x in memory["openQuestions"])))
    if memory.get("risks"):
        raw_sections.append((0.06, "[剩余风险]\n" + "\n".join(f"- {x}" for x in memory["risks"])))
    if memory.get("criticalFacts"):
        raw_sections.append((0.05, "[关键路径/符号锚点]\n" + " | ".join(str(x) for x in memory["criticalFacts"][:28])))
    full_text = "\n\n".join(sec[1] for sec in raw_sections).strip()
    if len(full_text) <= budget:
        return full_text
    avail = max(400, budget - max(0, (len(raw_sections) - 1) * 2))
    total_w = sum(sec[0] for sec in raw_sections) or 1.0
    allocs = [max(80, int(avail * (sec[0] / total_w))) for sec in raw_sections]
    for _ in range(3):
        surplus = 0
        need_idx: list[int] = []
        for idx, sec in enumerate(raw_sections):
            need = len(sec[1])
            if need < allocs[idx]:
                surplus += allocs[idx] - need
                allocs[idx] = need
            elif need > allocs[idx]:
                need_idx.append(idx)
        if surplus <= 0 or not need_idx:
            break
        need_w = sum(raw_sections[i][0] for i in need_idx) or 1.0
        for i in need_idx:
            allocs[i] += int(surplus * (raw_sections[i][0] / need_w))
    fitted: list[str] = []
    for idx, (_, txt) in enumerate(raw_sections):
        cap = allocs[idx]
        if len(txt) <= cap:
            fitted.append(txt)
        else:
            cut = txt[: max(40, cap - 16)]
            nl = cut.rfind("\n")
            if nl > int(cap * 0.65):
                cut = cut[:nl]
            fitted.append(cut.rstrip() + "\n…（本栏按配额精简）")
    out = "\n\n".join(fitted).strip()
    if len(out) > budget:
        return out[: budget - 20].rstrip() + "\n…（长期记忆已按上限精简）"
    return out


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
