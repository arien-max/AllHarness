"""多Agent协作 · 顶部当前最新任务智能总结引擎（即时结构化摘要 + 后台/按需 LLM 精炼）。"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from . import collaboration_memory, openai_api
from .collaboration_store import EXECUTING_RUN_STATUSES
from .session_discovery import _redact_secrets

_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: set[tuple[str, str, str]] = set()
_LAST_AUTO_LLM_AT: dict[tuple[str, str], float] = {}
_AUTO_LLM_COOLDOWN_SEC = 60.0

_TASK_SUMMARY_PROMPT = (
    "你是多 Agent 协作控制面的任务摘要助手。请把用户发布的最新任务需求与补充澄清，"
    "提炼为极简、清晰、可直接置顶展示的中文/英文（与原输入同语种）结构化摘要。\n"
    "要求：\n"
    "1. 保留关键数字、指标、文件名、约束条件与验收标准，不编造未出现的信息。\n"
    "2. 去掉客套语、重复寒暄和无关格式符号。\n"
    "3. 仅返回严格 JSON 对象：\n"
    '{"title": "不超过32字的核心任务标题", '
    '"summary": "不超过110字的当前任务目标与核心约束一句话总结", '
    '"highlights": ["最多3条关键要点，每条不超过55字"]}'
)

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HEADING_PREFIX_RE = re.compile(r"^\s{0,3}#{1,6}\s*")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)、]|[①②③④⑤⑥⑦⑧⑨⑩])\s+")
_BOLD_ITALIC_RE = re.compile(r"(\*\*|__|\*|~~)")
_MENTION_LEAD_RE = re.compile(r"^(?:@\S+\s+)+")
_POLITE_LEAD_RE = re.compile(
    r"^(?:你好[，,。\s]*|麻烦[你帮]?|请(?:帮我|你|帮忙|协助)?|帮我|我想(?:让你|请你)?|需要(?:你|你们)?|现在|当前)\s*"
)
_URL_RE = re.compile(r"https?://\S+")


def _clip(text_val: str, max_len: int) -> str:
    s = re.sub(r"\s+", " ", str(text_val or "").strip())
    if max_len <= 0 or len(s) <= max_len:
        return s
    cut = s[: max(1, max_len - 1)].rstrip()
    # Try not to cut mid-word for ASCII tokens
    if " " in cut and len(cut) > 12:
        last_space = cut.rfind(" ")
        if last_space >= int(len(cut) * 0.72):
            cut = cut[:last_space].rstrip()
    return cut.rstrip("，,、;；:： ") + "…"


def _clean_text_lines(raw_text: str) -> list[str]:
    text_str = _redact_secrets(str(raw_text or ""))
    text_str = _CODE_FENCE_RE.sub(" [代码段] ", text_str)
    text_str = _MD_LINK_RE.sub(r"\1", text_str)
    lines: list[str] = []
    for raw_line in text_str.splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        ln = _HEADING_PREFIX_RE.sub("", ln)
        ln = _BOLD_ITALIC_RE.sub("", ln)
        ln = _INLINE_CODE_RE.sub(r"\1", ln)
        ln = _URL_RE.sub("[链接]", ln)
        ln = re.sub(r"\s+", " ", ln).strip()
        if ln:
            lines.append(ln)
    return lines


def _strip_lead_noise(line: str) -> str:
    s = _MENTION_LEAD_RE.sub("", str(line or "").strip())
    for _ in range(2):
        s2 = _POLITE_LEAD_RE.sub("", s).strip()
        if s2 == s:
            break
        s = s2
    return s.strip("，,：: ")


def _is_bullet_line(raw_line: str) -> bool:
    return bool(_BULLET_PREFIX_RE.match(str(raw_line or "").strip()))


def _strip_bullet(line: str) -> str:
    return _BULLET_PREFIX_RE.sub("", str(line or "").strip()).strip()


def _split_clauses(text_val: str) -> list[str]:
    parts = re.split(r"[。！？!?；;\n]+", str(text_val or ""))
    return [p.strip() for p in parts if p and p.strip()]


def _clarification_rounds(run: dict[str, Any] | None) -> list[Any]:
    if not isinstance(run, dict):
        return []
    clar = run.get("clarification")
    if not isinstance(clar, dict):
        return []
    rounds = clar.get("rounds")
    return rounds if isinstance(rounds, list) else []


def _fingerprint(run: dict[str, Any] | None, objective: str) -> str:
    if not isinstance(run, dict):
        basis = json.dumps({"idle": True, "obj": objective[:1200]}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    rounds = _clarification_rounds(run)
    latest_ans = ""
    for rd in reversed(rounds):
        if isinstance(rd, dict) and str(rd.get("answer") or "").strip():
            latest_ans = str(rd.get("answer") or "").strip()
            break
    basis = json.dumps(
        {
            "runId": str(run.get("id") or ""),
            "obj": objective[:2000],
            "ans": latest_ans[:400],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _build_heuristic_summary(
    objective: str,
    run: dict[str, Any] | None,
) -> dict[str, Any]:
    raw_obj = _redact_secrets(str(objective or "").strip())
    raw_lines = [ln.strip() for ln in _CODE_FENCE_RE.sub(" [代码段] ", raw_obj).splitlines() if ln.strip()]
    clean_lines = _clean_text_lines(raw_obj)
    ledger = (run.get("ledger") if isinstance(run, dict) and isinstance(run.get("ledger"), dict) else {})
    intent = _redact_secrets(str(ledger.get("intent") or "").strip())

    # Extract bullet / numbered requirements from raw lines
    bullet_points: list[str] = []
    non_bullet_lines: list[str] = []
    for raw_ln, cln_ln in zip(raw_lines, clean_lines):
        if _is_bullet_line(raw_ln):
            item = _strip_lead_noise(_strip_bullet(cln_ln))
            if item:
                bullet_points.append(item)
        else:
            cleaned = _strip_lead_noise(cln_ln)
            if cleaned:
                non_bullet_lines.append(cleaned)

    # Determine concise title (<= 46 chars)
    used_ledger = False
    if intent:
        title = _clip(_strip_lead_noise(intent), 46)
        used_ledger = True
    else:
        first_src = non_bullet_lines[0] if non_bullet_lines else (bullet_points[0] if bullet_points else "")
        clauses = _split_clauses(first_src)
        title_cand = clauses[0] if clauses else first_src
        title = _clip(title_cand, 46) if title_cand else "当前协作任务"

    # Latest user clarification answer
    rounds = _clarification_rounds(run)
    latest_answer = ""
    for rd in reversed(rounds):
        if isinstance(rd, dict) and str(rd.get("answer") or "").strip():
            latest_answer = _redact_secrets(str(rd.get("answer") or "").strip())
            break

    # Build one-line smart summary (<= 150 chars)
    joined_clean = " ".join(non_bullet_lines) if non_bullet_lines else " ".join(bullet_points)
    summary_parts: list[str] = []
    if bullet_points:
        core_lead = _clip(non_bullet_lines[0], 54) if non_bullet_lines else ""
        pts_preview = "；".join(_clip(pt, 36) for pt in bullet_points[:3])
        if core_lead and core_lead.rstrip("…") not in title:
            summary_parts.append(core_lead)
        if pts_preview:
            summary_parts.append(f"要点：{pts_preview}")
    else:
        all_clauses = _split_clauses(joined_clean)
        if len(all_clauses) > 1:
            tail = "；".join(all_clauses[1:4])
            summary_parts.append(tail)
        elif joined_clean and len(joined_clean) > len(title.rstrip("…")) + 8:
            summary_parts.append(joined_clean)

    if latest_answer:
        summary_parts.append(f"补充：{ _clip(_strip_lead_noise(latest_answer), 48) }")

    summary = _clip(" ｜ ".join(p for p in summary_parts if p), 150)
    if summary and summary.rstrip("…") == title.rstrip("…"):
        summary = ""

    # Highlights (up to 4 items, <= 90 chars each)
    highlights: list[str] = []
    seen_hl: set[str] = set()

    def _add_hl(item_text: str) -> None:
        t = _clip(_redact_secrets(item_text), 90)
        k = t.casefold()
        if t and k not in seen_hl and len(highlights) < 4:
            seen_hl.add(k)
            highlights.append(t)

    for bp in bullet_points[:3]:
        _add_hl(bp)
    for dec in (ledger.get("decisions") or [])[:2]:
        _add_hl(f"决策：{dec}")
    for oq in (ledger.get("openQuestions") or [])[:2]:
        _add_hl(f"待确认：{oq}")
    if latest_answer and len(highlights) < 4:
        _add_hl(f"最新澄清：{latest_answer}")

    file_count = len((run or {}).get("fileAttachments") or []) if isinstance(run, dict) else 0
    ctx_count = len((run or {}).get("contextAttachments") or []) if isinstance(run, dict) else 0
    if (file_count or ctx_count) and len(highlights) < 4:
        meta_bits = []
        if file_count:
            meta_bits.append(f"附带 {file_count} 个文件")
        if ctx_count:
            meta_bits.append(f"引用 {ctx_count} 项上下文")
        _add_hl(" · ".join(meta_bits))

    return {
        "title": title,
        "summary": summary,
        "highlights": highlights,
        "usedLedger": used_ledger,
    }


def _is_loopback_url(url_str: str) -> bool:
    try:
        host = (urlparse(str(url_str or "")).hostname or "").strip().lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _resolve_api_provider(board: Any, store: Any, compressor: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    info = compressor if isinstance(compressor, dict) else collaboration_memory.resolve_compressor_info(board, store=store)
    if not isinstance(info, dict) or info.get("backend") != "api":
        return None, info if isinstance(info, dict) else {}
    pid = str(info.get("providerId") or "").strip()
    if not pid:
        return None, info
    provider = collaboration_memory._resolve_compressor_provider_secret(board, pid)
    if not isinstance(provider, dict):
        return None, info
    base_url = str(provider.get("baseUrl") or "").strip()
    # _has_valid_http_url 接收 provider dict（内部读取 baseUrl），传 str 会触发 AttributeError
    if not collaboration_memory._has_valid_http_url(provider):
        return None, info
    api_key = str(provider.get("apiKey") or "").strip()
    if not api_key and not _is_loopback_url(base_url):
        return None, info
    return provider, info


def _run_llm_summarize(
    provider: dict[str, Any] | None,
    objective: str,
    run: dict[str, Any] | None,
    complete_fn: Callable[[list[dict[str, str]]], str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    rounds = _clarification_rounds(run)
    ans_lines = [
        f"- 澄清回答：{str(rd.get('answer') or '').strip()}"
        for rd in rounds
        if isinstance(rd, dict) and str(rd.get("answer") or "").strip()
    ]
    user_content = f"【用户原始任务】\n{_redact_secrets(str(objective or '').strip())[:3200]}"
    if ans_lines:
        user_content += "\n\n【补充澄清】\n" + "\n".join(ans_lines[-3:])
    messages = [
        {"role": "system", "content": _TASK_SUMMARY_PROMPT},
        {"role": "user", "content": user_content},
    ]
    model_name = str((provider or {}).get("model") or "llm")
    if complete_fn is not None:
        raw_out = str(complete_fn(messages) or "")
    elif provider is not None:
        res = openai_api.stream_chat_completion(
            provider,
            messages,
            max_tokens=320,
            timeout_sec=18,
        )
        raw_out = str(res.get("text") or res.get("content") or "").strip()
        model_name = str(res.get("model") or model_name)
    else:
        return None, ""
    parsed = collaboration_memory._extract_json_block(raw_out)
    if not isinstance(parsed, dict):
        return None, model_name
    title = _clip(_redact_secrets(str(parsed.get("title") or "").strip()), 46)
    summary = _clip(_redact_secrets(str(parsed.get("summary") or "").strip()), 150)
    raw_hl = parsed.get("highlights") if isinstance(parsed.get("highlights"), list) else []
    highlights = [
        _clip(_redact_secrets(str(x).strip()), 90)
        for x in raw_hl
        if str(x or "").strip()
    ][:4]
    if not title and not summary:
        return None, model_name
    return {
        "title": title,
        "summary": summary,
        "highlights": highlights,
    }, model_name


def _save_cached_summary(
    store: Any,
    room_id: str,
    run_id: str,
    fp: str,
    llm_data: dict[str, Any],
    model_name: str,
) -> dict[str, Any]:
    record = {
        "id": room_id,
        "roomId": room_id,
        "runId": run_id,
        "fingerprint": fp,
        "title": str(llm_data.get("title") or ""),
        "summary": str(llm_data.get("summary") or ""),
        "highlights": list(llm_data.get("highlights") or []),
        "model": str(model_name or "llm"),
        "updatedAt": time.time(),
    }
    return store.save("task_summary", record)


def _maybe_schedule_llm_summary(
    board: Any,
    store: Any,
    room_id: str,
    run_id: str,
    fp: str,
    objective: str,
    run: dict[str, Any] | None,
    compressor: dict[str, Any] | None,
) -> bool:
    rounds = _clarification_rounds(run)
    tasks = (run.get("tasks") or []) if isinstance(run, dict) else []
    should_refine = (
        len(objective) >= 85
        or objective.count("\n") >= 2
        or len(tasks) >= 2
        or len(rounds) >= 1
    )
    if not should_refine:
        return False
    provider, _ = _resolve_api_provider(board, store, compressor=compressor)
    if provider is None:
        return False
    job_key = (room_id, run_id, fp)
    run_key = (room_id, run_id)
    now_m = time.monotonic()
    with _INFLIGHT_LOCK:
        if job_key in _INFLIGHT:
            return True
        last_ts = _LAST_AUTO_LLM_AT.get(run_key, 0.0)
        if last_ts and (now_m - last_ts) < _AUTO_LLM_COOLDOWN_SEC:
            return False
        _LAST_AUTO_LLM_AT[run_key] = now_m
        _INFLIGHT.add(job_key)

    def _worker() -> None:
        try:
            llm_data, model_name = _run_llm_summarize(provider, objective, run)
            if llm_data:
                _save_cached_summary(store, room_id, run_id, fp, llm_data, model_name)
        except Exception:
            pass
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(job_key)

    t = threading.Thread(target=_worker, name=f"mas-task-sum-{room_id[:10]}", daemon=True)
    t.start()
    return True


def _extract_blocker(run: dict[str, Any]) -> str:
    st = str(run.get("status") or "")
    if st in ("failed", "interrupted"):
        meta = run.get("errorMeta") if isinstance(run.get("errorMeta"), dict) else None
        if meta:
            summary = _redact_secrets(str(meta.get("summary") or "").strip())
            kept = int(meta.get("keptSteps") or len(run.get("calls") or {}) or 0)
            if summary:
                return _clip(f"{summary}（已保留 {kept} 步）" if kept > 0 else summary, 120)
        err = _redact_secrets(str(run.get("error") or "").strip())
        return _clip(err or ("执行超时或中断" if st == "interrupted" else "执行失败"), 120)
    if st == "awaiting_user":
        rounds = _clarification_rounds(run)
        for rd in reversed(rounds):
            if isinstance(rd, dict) and not str(rd.get("answer") or "").strip():
                q = _redact_secrets(str(rd.get("question") or "").strip())
                if q:
                    return _clip(f"主理人追问：{q}", 120)
        return "主理人正在等待你的澄清回复"
    if st == "awaiting_approval":
        pa = run.get("pendingApproval") if isinstance(run.get("pendingApproval"), dict) else {}
        warn = _redact_secrets(str(pa.get("warning") or pa.get("step") or "").strip())
        return _clip(warn or "等待批准工具调用", 120)
    if st == "rejected":
        rev = run.get("review") if isinstance(run.get("review"), dict) else {}
        reason = _redact_secrets(str(rev.get("summary") or rev.get("verdict") or "").strip())
        return _clip(reason or "独立审计驳回，需按要求返工", 120)
    return ""


def _run_attention_priority(run: dict[str, Any] | None) -> int:
    if not isinstance(run, dict):
        return 99
    st = str(run.get("status") or "")
    if st in ("failed", "interrupted", "rejected"):
        return 0
    if st in ("awaiting_user", "awaiting_approval"):
        return 1
    if st in ("running", "queued"):
        return 2
    if st == "awaiting_acceptance":
        return 3
    if st in ("completed", "cancelled"):
        return 4
    return 5


def _select_primary_and_parallel(
    latest_run: dict[str, Any] | None,
    active_runs: list[dict[str, Any]] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for r in [latest_run] + list(active_runs or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "")
        if rid and rid in seen_ids:
            continue
        if rid:
            seen_ids.add(rid)
        candidates.append(r)
    if not candidates:
        return None, []
    candidates.sort(
        key=lambda r: (
            _run_attention_priority(r),
            -float(r.get("updatedAt") or r.get("createdAt") or 0.0),
        )
    )
    primary = candidates[0]
    p_id = str(primary.get("id") or "")
    siblings: list[dict[str, Any]] = []
    for r in candidates[1:]:
        rid = str(r.get("id") or "")
        if rid == p_id:
            continue
        # Only surface sibling runs that are active or need attention
        if str(r.get("status") or "") in ("completed", "cancelled") and r is not latest_run:
            continue
        obj = _redact_secrets(str(r.get("objective") or "").strip())
        heur = _build_heuristic_summary(obj, r)
        siblings.append({
            "runId": rid,
            "lane": str(r.get("lane") or "main"),
            "status": str(r.get("status") or "queued"),
            "phase": str(r.get("phase") or "clarify"),
            "title": heur["title"],
            "blocker": _extract_blocker(r),
            "updatedAt": float(r.get("updatedAt") or r.get("createdAt") or 0.0),
        })
        if len(siblings) >= 6:
            break
    return primary, siblings


def _expert_display_name(expert_id: str, team: dict[str, Any], experts_map: dict[str, str]) -> str:
    eid = str(expert_id or "").strip()
    if not eid:
        return ""
    t_item = team.get(eid) if isinstance(team, dict) else None
    if isinstance(t_item, dict) and t_item.get("name"):
        return str(t_item["name"])
    return experts_map.get(eid, eid)


def _is_run_cleared(run: dict[str, Any] | None, memory: dict[str, Any] | None) -> bool:
    if not isinstance(run, dict) or not isinstance(memory, dict):
        return False
    if str(run.get("status") or "") in EXECUTING_RUN_STATUSES:
        return False
    cleared_seq = int(memory.get("contextClearedUpToSeq") or 0)
    if cleared_seq <= 0:
        return False
    if int(run.get("contextClearedSeq") or 0) >= cleared_seq:
        return True
    cleared_at = float(memory.get("contextClearedAt") or 0.0)
    if cleared_at > 0.0 and float(run.get("updatedAt") or 0.0) <= cleared_at + 1.5:
        return True
    return False


def build_latest_task_summary(
    board: Any,
    store: Any,
    room: dict[str, Any],
    latest_run: dict[str, Any] | None,
    *,
    question_index: list[dict[str, Any]] | None = None,
    live_lanes: list[dict[str, Any]] | None = None,
    memory: dict[str, Any] | None = None,
    active_runs: list[dict[str, Any]] | None = None,
    compressor: dict[str, Any] | None = None,
    schedule_llm: bool = False,
) -> dict[str, Any] | None:
    """Build structured, redacted, instant + LLM-cached latest task summary for the room header banner."""
    if not isinstance(room, dict) or not room.get("id"):
        return None
    room_id = str(room["id"])
    q_idx = question_index if isinstance(question_index, list) else []
    cleared_seq = int(memory.get("contextClearedUpToSeq") or 0) if isinstance(memory, dict) else 0
    if cleared_seq > 0:
        q_idx = [q for q in q_idx if isinstance(q, dict) and int(q.get("seq") or 0) > cleared_seq]
        if _is_run_cleared(latest_run, memory):
            latest_run = None
        if active_runs:
            active_runs = [r for r in active_runs if not _is_run_cleared(r, memory)]

    primary_run, parallel_runs = _select_primary_and_parallel(latest_run, active_runs)
    latest_run = primary_run

    if not isinstance(latest_run, dict):
        if not q_idx:
            return None
        last_q = q_idx[-1]
        obj_text = _redact_secrets(str(last_q.get("text") or "").strip())
        if not obj_text:
            return None
        heur = _build_heuristic_summary(obj_text, None)
        return {
            "roomId": room_id,
            "runId": str(last_q.get("runId") or ""),
            "lane": "main",
            "status": "idle",
            "phase": "clarify",
            "createdAt": float(last_q.get("createdAt") or 0.0),
            "updatedAt": float(last_q.get("createdAt") or 0.0),
            "repairRound": 0,
            "activeRunCount": len(active_runs or []),
            "parallelRuns": [],
            "userSeq": int(last_q.get("seq") or 0),
            "title": heur["title"],
            "summary": heur["summary"],
            "highlights": heur["highlights"],
            "currentFocus": "最近提问已记录，可继续发布或跟进任务",
            "blocker": "",
            "activeExperts": [],
            "tasksTotal": 0,
            "tasksDone": 0,
            "tasks": [],
            "fileCount": 0,
            "contextCount": 0,
            "objectivePreview": _clip(obj_text, 900),
            "objectiveTruncated": len(obj_text) > 900,
            "summaryMode": "heuristic",
            "summaryModel": "local-smart",
            "llmAvailable": False,
            "llmPending": False,
        }

    run_id = str(latest_run.get("id") or "")
    raw_objective = _redact_secrets(str(latest_run.get("objective") or "").strip())
    fp = _fingerprint(latest_run, raw_objective)

    # Cached LLM summary lookup
    cached = store.get("task_summary", room_id, read_only=True)
    llm_hit = (
        isinstance(cached, dict)
        and str(cached.get("runId") or "") == run_id
        and str(cached.get("fingerprint") or "") == fp
        and (str(cached.get("title") or "").strip() or str(cached.get("summary") or "").strip())
    )

    heur = _build_heuristic_summary(raw_objective, latest_run)
    if llm_hit:
        title = _redact_secrets(str(cached.get("title") or heur["title"]).strip())
        summary = _redact_secrets(str(cached.get("summary") or heur["summary"]).strip())
        highlights = [
            _redact_secrets(str(x).strip())
            for x in (cached.get("highlights") or [])
            if str(x or "").strip()
        ][:4] or heur["highlights"]
        summary_mode = "llm"
        summary_model = str(cached.get("model") or "llm")
    else:
        title = heur["title"]
        summary = heur["summary"]
        highlights = heur["highlights"]
        summary_mode = "ledger" if heur["usedLedger"] else "heuristic"
        summary_model = "local-smart"

    # Experts & live lanes
    team = latest_run.get("team") if isinstance(latest_run.get("team"), dict) else {}
    experts_map = {
        str(e.get("id")): str(e.get("name") or e.get("id"))
        for e in (store.list("expert", include_archived=True) or [])
        if isinstance(e, dict) and e.get("id")
    }

    active_experts: list[str] = []
    seen_exp: set[str] = set()

    def _add_active_expert(eid: str = "", ename: str = "") -> None:
        nm = str(ename or "").strip() or _expert_display_name(eid, team, experts_map)
        if nm and nm not in seen_exp:
            seen_exp.add(nm)
            active_experts.append(nm)

    for ln in (live_lanes or []):
        if not isinstance(ln, dict):
            continue
        if str(ln.get("status") or "") in ("streaming", "running", "thinking"):
            _add_active_expert(str(ln.get("expertId") or ""), str(ln.get("expertName") or ""))

    in_flight = latest_run.get("inFlight")
    if isinstance(in_flight, dict) and in_flight.get("expertId"):
        _add_active_expert(str(in_flight.get("expertId") or ""))
    in_flight_map = latest_run.get("inFlightMap")
    if isinstance(in_flight_map, dict):
        for item in in_flight_map.values():
            if isinstance(item, dict) and item.get("expertId"):
                _add_active_expert(str(item.get("expertId") or ""))

    running_expert_ids: set[str] = set()
    if isinstance(in_flight, dict) and in_flight.get("expertId"):
        running_expert_ids.add(str(in_flight.get("expertId")))
    if isinstance(in_flight_map, dict):
        for item in in_flight_map.values():
            if isinstance(item, dict) and item.get("expertId"):
                running_expert_ids.add(str(item.get("expertId")))

    # Subtasks progress
    raw_tasks = latest_run.get("tasks") if isinstance(latest_run.get("tasks"), list) else []
    results = latest_run.get("results") if isinstance(latest_run.get("results"), dict) else {}
    tasks_slim: list[dict[str, Any]] = []
    tasks_done = 0
    for t in raw_tasks:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "")
        done = bool(tid and results.get(tid))
        if done:
            tasks_done += 1
        eid = str(t.get("expertId") or "")
        if len(tasks_slim) < 8:
            tasks_slim.append({
                "id": tid,
                "expertId": eid,
                "expertName": _expert_display_name(eid, team, experts_map),
                "title": _clip(_redact_secrets(str(t.get("instruction") or "")), 80),
                "done": done,
                "running": (not done) and (eid in running_expert_ids),
            })

    # Match userSeq in questionIndex
    user_seq = 0
    for q_item in reversed(q_idx):
        if isinstance(q_item, dict) and str(q_item.get("runId") or "") == run_id:
            user_seq = int(q_item.get("seq") or 0)
            break
    if not user_seq and q_idx:
        user_seq = int(q_idx[-1].get("seq") or 0)

    blocker = _extract_blocker(latest_run)
    st = str(latest_run.get("status") or "queued")
    if st == "queued" and (active_experts or latest_run.get("inFlight") or latest_run.get("stageTimeline")):
        st = "running"
    phase = str(latest_run.get("phase") or "clarify")
    phase_label = str(latest_run.get("phaseLabel") or "").strip() or {"clarify": "需求路由", "execute": "专家执行", "review": "独立审计", "repair": "返工修复", "synthesize": "汇总收口", "acceptance": "交付完成"}.get(phase, phase)

    if blocker:
        current_focus = blocker
    elif st in ("queued", "running"):
        if active_experts:
            exp_txt = "、".join(active_experts[:2]) + (f" 等 {len(active_experts)} 位专家" if len(active_experts) > 2 else "")
            prog_txt = f"（{tasks_done}/{len(raw_tasks)} 子任务）" if raw_tasks else ""
            current_focus = f"{phase_label} · {exp_txt} 正在执行{prog_txt}"
        elif raw_tasks:
            current_focus = f"{phase_label} · 已完成 {tasks_done}/{len(raw_tasks)} 项子任务"
        else:
            current_focus = f"{phase_label} · 正在推进任务"
    elif st == "awaiting_acceptance":
        current_focus = "本轮已交付，等待人工验收或继续下一轮"
    elif st == "completed":
        current_focus = "本轮任务已验收完成"
    elif st == "cancelled":
        current_focus = "当前任务已取消"
    else:
        current_focus = phase_label

    provider_ok, comp_info = _resolve_api_provider(board, store, compressor=compressor)
    llm_available = bool(provider_ok is not None)

    job_key = (room_id, run_id, fp)
    with _INFLIGHT_LOCK:
        llm_pending = job_key in _INFLIGHT

    if schedule_llm and not llm_hit and not llm_pending:
        llm_pending = _maybe_schedule_llm_summary(board, store, room_id, run_id, fp, raw_objective, latest_run, comp_info)

    return {
        "roomId": room_id,
        "runId": run_id,
        "lane": str(latest_run.get("lane") or "main"),
        "status": st,
        "phase": phase,
        "phaseLabel": phase_label,
        "fastTrack": bool(latest_run.get("fastTrack")),
        "stageTimeline": list(latest_run.get("stageTimeline") or [])[-8:],
        "createdAt": float(latest_run.get("createdAt") or 0.0),
        "updatedAt": float(latest_run.get("updatedAt") or 0.0),
        "repairRound": int(latest_run.get("repairRound") or 0),
        "activeRunCount": len(active_runs or []),
        "parallelRuns": parallel_runs,
        "userSeq": user_seq,
        "title": title,
        "summary": summary,
        "highlights": highlights,
        "currentFocus": current_focus,
        "blocker": blocker,
        "activeExperts": active_experts,
        "tasksTotal": len(raw_tasks),
        "tasksDone": tasks_done,
        "tasks": tasks_slim,
        "fileCount": len(latest_run.get("fileAttachments") or []),
        "contextCount": len(latest_run.get("contextAttachments") or []),
        "objectivePreview": _clip(raw_objective, 900),
        "objectiveTruncated": len(raw_objective) > 900,
        "summaryMode": summary_mode,
        "summaryModel": summary_model,
        "llmAvailable": llm_available,
        "llmPending": llm_pending,
    }


def get_latest_task_summary(
    board: Any,
    store: Any,
    room_id: str,
) -> dict[str, Any] | None:
    """Lightweight read-only getter for the room's latest task summary (no background LLM scheduling)."""
    rid = str(room_id or "").strip()
    if not rid:
        raise ValueError("缺少 roomId")
    room = store.get("room", rid, read_only=True)
    if not room:
        raise ValueError("群聊不存在")
    runs = store.runs(room_id=rid, limit=1, include_archived=False)
    latest_run = runs[0] if runs else None
    active_runs = store.active_runs_in_room(rid, limit=8) if hasattr(store, "active_runs_in_room") else []
    q_index = store.room_question_index(rid)
    memory = collaboration_memory.normalize_room_memory(store.get("room_memory", rid, read_only=True), rid)
    return build_latest_task_summary(
        board,
        store,
        room,
        latest_run,
        question_index=q_index,
        memory=memory,
        active_runs=active_runs,
        schedule_llm=False,
    )


def refresh_latest_task_summary(
    board: Any,
    store: Any,
    room_id: str,
    *,
    force: bool = True,
    complete_fn: Callable[[list[dict[str, str]]], str] | None = None,
) -> dict[str, Any] | None:
    """On-demand AI refinement & refresh of the room's latest task summary."""
    rid = str(room_id or "").strip()
    if not rid:
        raise ValueError("缺少 roomId")
    room = store.get("room", rid, read_only=True)
    if not room:
        raise ValueError("群聊不存在")
    runs = store.runs(room_id=rid, limit=1, include_archived=False)
    latest_run = runs[0] if runs else None
    active_runs = store.active_runs_in_room(rid, limit=8) if hasattr(store, "active_runs_in_room") else []
    memory = collaboration_memory.normalize_room_memory(store.get("room_memory", rid, read_only=True), rid)
    cleared_seq = int(memory.get("contextClearedUpToSeq") or 0)
    if cleared_seq > 0:
        if _is_run_cleared(latest_run, memory):
            latest_run = None
        if active_runs:
            active_runs = [r for r in active_runs if not _is_run_cleared(r, memory)]
    primary_run, _ = _select_primary_and_parallel(latest_run, active_runs)
    latest_run = primary_run
    q_index = store.room_question_index(rid)

    if latest_run is not None:
        raw_obj = _redact_secrets(str(latest_run.get("objective") or "").strip())
        fp = _fingerprint(latest_run, raw_obj)
        provider, comp_info = _resolve_api_provider(board, store)
        refreshed_by = "local"
        degraded = False
        degrade_reason = ""
        if force:
            if complete_fn is None and provider is None:
                degraded = True
                degrade_reason = "未配置可用 AI 摘要模型，已更新本地智能摘要"
            else:
                try:
                    llm_data, model_name = _run_llm_summarize(provider, raw_obj, latest_run, complete_fn=complete_fn)
                    if llm_data:
                        _save_cached_summary(store, rid, str(latest_run.get("id") or ""), fp, llm_data, model_name)
                        refreshed_by = "llm"
                    else:
                        degraded = True
                        degrade_reason = "AI 摘要输出格式无效，已保留本地智能摘要"
                except Exception as exc:
                    degraded = True
                    degrade_reason = f"AI 摘要精炼失败，已保留本地摘要（{str(exc)[:60]}）"
        out = build_latest_task_summary(
            board,
            store,
            room,
            latest_run,
            question_index=q_index,
            memory=memory,
            active_runs=active_runs,
            compressor=comp_info,
            schedule_llm=False,
        )
        if isinstance(out, dict):
            out["refreshedBy"] = refreshed_by
            out["degraded"] = degraded
            out["degradeReason"] = degrade_reason
        return out

    out_idle = build_latest_task_summary(
        board,
        store,
        room,
        None,
        question_index=q_index,
        memory=memory,
        active_runs=active_runs,
        schedule_llm=False,
    )
    if isinstance(out_idle, dict):
        out_idle["refreshedBy"] = "local"
        out_idle["degraded"] = True
        out_idle["degradeReason"] = "当前暂无运行任务，已刷新本地记录"
    return out_idle
