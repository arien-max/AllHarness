"""Unified ATC v3+ lossless compaction primitives and single-flight background job scheduler.

Shared by both AI Handoff Context Compressor (`context_compressor.py`) and
Multi-Agent Collaboration Compaction (`collaboration_compaction.py`).
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any, Callable

from .session_discovery import _redact_secrets

COMPACT_STAGES: tuple[tuple[str, str], ...] = (
    ("collect", "扫描增量对话、表格与专家调用上下文"),
    ("archive", "写入 100% 无损研究原文档案并归档知识库"),
    ("anchors", "提取十维科研/量化富锚点与分级证据"),
    ("distill", "ATC v3+ 九维无损提炼（结论·研究过程·公式·指针）"),
    ("verify", "跨源保真度审计与高优公式/指标确定性回补"),
    ("done", "滚动工作纪元、同步长效记忆并释放窗口"),
)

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
_VERDICT_RE = re.compile(
    r"(?:\b(?:PASS|REJECT)\b|不予放行|予以放行|(?:A|B|C)级|\[(?:实测|日志|代码推断|猜测|阻塞|建议|阻断|A级[^\]]*|B级[^\]]*|C级[^\]]*)\])"
)
_KEYWORD_FALLBACK_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_./-]{3,32}")
_PATH_SCAN_RE = re.compile(
    r"(?:[A-Za-z]:[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.(?:py|js|ts|tsx|vue|java|kt|go|rs|md|json|yml|yaml|xml|properties|toml|sql|css|html|sh|ps1|bat)\b"
)
_ROUTE_SCAN_RE = re.compile(r"/(?:_board|_deploy|api)/[\w./{}-]+")

_COMPACT_PROGRESS_LOCK = threading.Lock()
_COMPACT_PROGRESS: dict[str, dict[str, Any]] = {}

_ACTIVE_JOBS_LOCK = threading.Lock()
_ACTIVE_JOBS: dict[str, dict[str, Any]] = {}


class CompactionCancelledError(RuntimeError):
    """Raised when a user cancels an in-flight background compaction job."""


def norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\\", "/")).strip().casefold()


def strip_thinking_noise(text: str) -> str:
    return _THINK_TAG_RE.sub("", str(text or "")).strip()


def dedupe_repeated_lines(text: str, *, max_blank_run: int = 1) -> str:
    """O(N) line deduplicator preserving code/table structure while collapsing repetitive log spam."""
    out: list[str] = []
    seen_long: set[str] = set()
    blank_run = 0
    in_fence = False
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            blank_run = 0
            out.append(raw)
            continue
        if not stripped:
            blank_run += 1
            if blank_run <= max_blank_run:
                out.append("")
            continue
        blank_run = 0
        if in_fence or stripped.startswith("|"):
            out.append(raw)
            continue
        nk = norm_key(stripped)
        if len(nk) >= 28:
            if nk in seen_long:
                continue
            seen_long.add(nk)
        out.append(raw)
    return "\n".join(out).strip()


def _fallback_base_facts(text: str) -> list[dict[str, str]]:
    facts: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for kind, pattern in (("path", _PATH_SCAN_RE), ("route", _ROUTE_SCAN_RE)):
        for m in pattern.finditer(text):
            val = m.group(0).strip(" `'\t\r\n")
            k = (kind, norm_key(val))
            if len(val) >= 4 and k not in seen and len(facts) < 60:
                seen.add(k)
                facts.append({"kind": kind, "text": val[:240]})
    return facts


def extract_rich_anchors(
    raw_text: str,
    *,
    base_facts: list[dict[str, str]] | None = None,
    base_extractor: Callable[[str], list[dict[str, str]]] | None = None,
) -> list[dict[str, str]]:
    """Extract 10-class domain-aware anchors (paths/routes/commands/errors/symbols/formulas/ptrs/verdicts/metrics/ids)."""
    text = strip_thinking_noise(raw_text)
    if base_facts is not None:
        anchors: list[dict[str, str]] = list(base_facts)
    elif base_extractor is not None:
        anchors = list(base_extractor(text))
    else:
        anchors = _fallback_base_facts(text)

    seen: set[tuple[str, str]] = {(f["kind"], norm_key(f["text"])) for f in anchors}
    counts: dict[str, int] = {}
    for f in anchors:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1

    def _add(kind: str, val: str, cap: int = 24) -> None:
        s = re.sub(r"\s+", " ", str(val or "")).strip(" `'\",;:")
        if len(s) < 2 or counts.get(kind, 0) >= cap or len(anchors) >= 120:
            return
        k = (kind, norm_key(s))
        if k in seen:
            return
        seen.add(k)
        counts[kind] = counts.get(kind, 0) + 1
        anchors.append({"kind": kind, "text": s[:180]})

    for m in _FORMULA_RE.finditer(text):
        _add("formula", m.group(0), cap=18)
    for m in _DOC_PTR_RE.finditer(text):
        _add("doc_ptr", m.group(0), cap=20)
    for m in _VERDICT_RE.finditer(text):
        _add("verdict", m.group(0), cap=16)
    for m in _METRIC_RE.finditer(text):
        _add("metric", m.group(0), cap=28)
    for m in _BACKTICK_ID_RE.finditer(text):
        _add("identifier", m.group(1), cap=24)
    for m in _SNAKE_ID_RE.finditer(text):
        _add("identifier", m.group(0), cap=24)
    return anchors


def validate_rich_fidelity(
    raw_text: str,
    compressed_text: str,
    *,
    mode: str = "balanced",
    compress_kind: str = "handoff",
    base_extractor: Callable[[str], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """ATC v3+ cross-source fidelity validation covering engineering, quant, and Chinese discussions."""
    anchors = extract_rich_anchors(raw_text, base_extractor=base_extractor)
    if not anchors:
        tokens = list(dict.fromkeys(_KEYWORD_FALLBACK_RE.findall(strip_thinking_noise(raw_text))))[:20]
        anchors = [{"kind": "keyword", "text": t} for t in tokens if len(t) >= 3]
    if not anchors:
        return {
            "algorithm": "atc-v3+",
            "status": "insufficient",
            "score": 0.0,
            "coveragePct": 0.0,
            "factCount": 0,
            "preservedCount": 0,
            "missingCount": 0,
            "unexpectedCount": 0,
            "missingFacts": [],
            "unexpectedFacts": [],
        }

    weights = {
        "formula": 4,
        "path": 4,
        "doc_ptr": 3,
        "route": 3,
        "metric": 3,
        "identifier": 3,
        "verdict": 3,
        "command": 2,
        "error": 2,
        "symbol": 1,
        "keyword": 1,
    }
    comp_norm = norm_key(compressed_text)
    raw_norm = norm_key(raw_text)
    preserved: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    total_w = 0
    kept_w = 0
    for item in anchors:
        w = weights.get(item["kind"], 1)
        total_w += w
        if norm_key(item["text"]) in comp_norm:
            kept_w += w
            preserved.append(item)
        else:
            missing.append(item)

    comp_candidates = base_extractor(compressed_text) if base_extractor is not None else _fallback_base_facts(compressed_text)
    unexpected = [
        f for f in comp_candidates
        if f["kind"] in ("path", "route") and norm_key(f["text"]) not in raw_norm
    ]
    coverage = (kept_w / max(1, total_w)) * 100.0
    score = max(0.0, coverage - min(30.0, len(unexpected) * 8.0))
    strict = str(compress_kind or "").lower() == "full" or mode == "detailed"
    pass_line = 85.0 if strict else 75.0
    warn_line = 62.0 if strict else 52.0
    status = "pass" if score >= pass_line and not unexpected else ("warn" if score >= warn_line else "fail")
    return {
        "algorithm": "atc-v3+",
        "status": status,
        "score": round(score, 1),
        "coveragePct": round(coverage, 1),
        "factCount": len(anchors),
        "preservedCount": len(preserved),
        "missingCount": len(missing),
        "unexpectedCount": len(unexpected),
        "missingFacts": missing[:10],
        "unexpectedFacts": unexpected[:8],
    }


def split_semantic_blocks(text: str, max_block_chars: int = 1600) -> list[tuple[str, str]]:
    """Split text into atomic semantic blocks (code fences, markdown tables, lines) without tearing tables/code."""
    lines = text.splitlines()
    blocks: list[tuple[str, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        stripped = ln.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            buf = [ln]
            i += 1
            while i < n:
                buf.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            joined = "\n".join(buf)
            if len(joined) > max_block_chars:
                head_c = max(240, int(max_block_chars * 0.6))
                tail_c = max(160, max_block_chars - head_c - 24)
                joined = joined[:head_c] + "\n…[代码块中段已略]…\n" + joined[-tail_c:]
            blocks.append(("code", joined))
            continue
        if stripped.startswith("|") and "|" in stripped[1:]:
            buf = [ln]
            i += 1
            while i < n and lines[i].strip().startswith("|"):
                buf.append(lines[i])
                i += 1
            if len(buf) >= 2:
                joined = "\n".join(buf)
                if len(joined) <= max_block_chars:
                    blocks.append(("table", joined))
                else:
                    acc: list[str] = []
                    cur_len = 0
                    header_rows = buf[:2]
                    for row in buf:
                        if cur_len + len(row) + 1 > max_block_chars and acc:
                            blocks.append(("table", "\n".join(acc)))
                            acc = list(header_rows)
                            cur_len = sum(len(x) + 1 for x in acc)
                        acc.append(row)
                        cur_len += len(row) + 1
                    if acc:
                        blocks.append(("table", "\n".join(acc)))
                continue
        blocks.append(("line", ln))
        i += 1
    return blocks


def salience_extract_lines(text: str, max_chars: int = 3600) -> str:
    """ATC v3+ U-shaped block-aware salience extraction protecting tables, code, goals, and recent state."""
    cleaned = _redact_secrets(dedupe_repeated_lines(strip_thinking_noise(text)))
    if len(cleaned) <= max_chars:
        return cleaned
    max_block = max(640, min(2400, int(max_chars * 0.45)))
    blocks = split_semantic_blocks(cleaned, max_block_chars=max_block)
    if not blocks:
        return ""
    total = len(blocks)
    kw_high = (
        "结论", "决定", "裁定", "不予放行", "予以放行", "PASS", "REJECT", "通过", "不通过",
        "阻断", "阻塞", "实测", "DoD", "Error", "Exception", "Traceback", "必须", "禁止", "不得", "P0", "G1",
    )
    kw_mid = ("建议", "风险", "局限", "未完成", "下一步", "缺口", "验证", "文件", "行号", "证据", "SQL", "表", "字段")
    scored: list[tuple[float, int, str]] = []
    seen: set[str] = set()
    for idx, (btype, blk) in enumerate(blocks):
        nk = norm_key(blk)
        if len(nk) < 3 or nk in seen:
            continue
        seen.add(nk)
        score = 0.0
        if btype == "table":
            score += 4.4
        elif btype == "code":
            score += 3.3
        elif blk.startswith("#"):
            score += 4.1
        if any(k in blk for k in kw_high):
            score += 3.9
        if any(k in blk for k in kw_mid):
            score += 2.1
        if _METRIC_RE.search(blk) or _BACKTICK_ID_RE.search(blk) or _SNAKE_ID_RE.search(blk) or _FORMULA_RE.search(blk):
            score += 2.7
        if "/" in blk or "\\" in blk:
            score += 2.0
        # U-shaped positional attention: boost initial objective blocks and trailing recent state
        pos_ratio = idx / max(1, total - 1)
        if pos_ratio <= 0.15:
            score += 2.2 * (1.0 - pos_ratio / 0.15)
        score += 2.6 * ((idx + 1) / max(1, total))
        scored.append((score, idx, blk))

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen: list[tuple[int, str]] = []
    used_chars = 0
    for _, idx, blk in scored:
        add_len = len(blk) + 1
        if used_chars + add_len > max_chars:
            continue
        chosen.append((idx, blk))
        used_chars += add_len
        if used_chars >= max_chars * 0.97:
            break
    chosen.sort(key=lambda x: x[0])
    return "\n".join(x[1] for x in chosen).strip()


def backfill_missing_anchors_markdown(
    compressed_text: str,
    validation: dict[str, Any] | None,
    *,
    max_items: int = 10,
    max_chars: int = 900,
) -> tuple[str, int]:
    """Deterministically append missing high-priority anchors to eliminate silent drops."""
    base = str(compressed_text or "").strip()
    if not base or not isinstance(validation, dict):
        return base, 0
    high_kinds = ("path", "route", "formula", "doc_ptr", "verdict", "error", "metric")
    missing = [
        m for m in (validation.get("missingFacts") or [])
        if isinstance(m, dict) and m.get("kind") in high_kinds and str(m.get("text") or "").strip()
    ]
    if not missing:
        return base, 0

    lines: list[str] = ["", "## 关键锚点防遗漏回补"]
    used = len(lines[1]) + 2
    added = 0
    seen: set[str] = set()
    base_norm = norm_key(base)
    for item in missing:
        if added >= max_items:
            break
        txt = str(item.get("text") or "").strip()
        nk = norm_key(txt)
        if not nk or nk in seen or nk in base_norm:
            continue
        seen.add(nk)
        row = f"- [{item.get('kind')}] `{txt}`"
        if used + len(row) + 1 > max_chars:
            break
        lines.append(row)
        used += len(row) + 1
        added += 1
    if added == 0:
        return base, 0
    return base + "\n" + "\n".join(lines), added


def emit_compact_progress(
    board: Any,
    room_id: str,
    run_id: str,
    stage: str,
    pct: int,
    detail: str,
    *,
    status: str = "running",
    **extra: Any,
) -> dict[str, Any]:
    """Record and broadcast real-time compaction stage/pct/telemetry over SSE StreamBus."""
    rid = str(room_id or "").strip()
    if not rid:
        return {}
    now_ts = time.time()
    bounded_pct = max(0, min(100, int(pct)))
    with _COMPACT_PROGRESS_LOCK:
        prev = _COMPACT_PROGRESS.get(rid)
        if prev and prev.get("status") == "running" and status == "running" and stage != "collect":
            started_at = float(prev.get("startedAt") or now_ts)
        elif status in ("done", "error", "cancelled") and prev and prev.get("startedAt"):
            started_at = float(prev["startedAt"])
        else:
            started_at = now_ts
        snap: dict[str, Any] = {
            **(prev if isinstance(prev, dict) and stage != "collect" else {}),
            "roomId": rid,
            "runId": str(run_id or (prev or {}).get("runId") or ""),
            "kind": "compact_progress",
            "stage": str(stage or "distill"),
            "pct": bounded_pct,
            "detail": str(detail or "")[:300],
            "status": str(status or "running"),
            "startedAt": started_at,
            "updatedAt": now_ts,
            "elapsedMs": max(0, int(round((now_ts - started_at) * 1000))),
        }
        for k, v in extra.items():
            if v is not None:
                snap[k] = v
        _COMPACT_PROGRESS[rid] = snap
        payload = dict(snap)

    bus = getattr(board, "stream_bus", None) if board is not None else None
    if bus is not None:
        try:
            bus.publish("collab_delta", f"room:{rid}", payload)
        except Exception:
            pass
    return payload


def get_compaction_progress(room_id: str) -> dict[str, Any]:
    """Query latest compaction progress snapshot for a room (polling fallback & refresh recovery)."""
    rid = str(room_id or "").strip()
    stages_meta = [{"key": k, "label": lbl} for k, lbl in COMPACT_STAGES]
    if not rid:
        return {"roomId": "", "status": "idle", "pct": 0, "stage": "idle", "stages": stages_meta}
    with _COMPACT_PROGRESS_LOCK:
        snap = dict(_COMPACT_PROGRESS.get(rid) or {})
    if not snap:
        return {"roomId": rid, "status": "idle", "pct": 0, "stage": "idle", "stages": stages_meta}
    now_ts = time.time()
    if snap.get("status") == "running" and (now_ts - float(snap.get("updatedAt") or now_ts)) > 240.0:
        snap["status"] = "expired"
    elif snap.get("status") == "running":
        snap["elapsedMs"] = max(
            int(snap.get("elapsedMs") or 0),
            int(round((now_ts - float(snap.get("startedAt") or now_ts)) * 1000)),
        )
    snap["stages"] = stages_meta
    return snap


def list_active_compaction_progress() -> list[dict[str, Any]]:
    """Return all currently running (or recently finished within 5s) room compaction snapshots."""
    now_ts = time.time()
    out: list[dict[str, Any]] = []
    with _COMPACT_PROGRESS_LOCK:
        items = [(rid, dict(snap)) for rid, snap in _COMPACT_PROGRESS.items()]
    for _, snap in items:
        st = snap.get("status")
        upd = float(snap.get("updatedAt") or 0.0)
        if st == "running" and (now_ts - upd) <= 240.0:
            snap["elapsedMs"] = max(
                int(snap.get("elapsedMs") or 0),
                int(round((now_ts - float(snap.get("startedAt") or now_ts)) * 1000)),
            )
            out.append(snap)
        elif st in ("done", "error", "cancelled") and (now_ts - upd) <= 5.0:
            out.append(snap)
    return out


def is_job_running(room_id: str) -> bool:
    rid = str(room_id or "").strip()
    if not rid:
        return False
    with _ACTIVE_JOBS_LOCK:
        job = _ACTIVE_JOBS.get(rid)
        return bool(job and job.get("thread") and job["thread"].is_alive())


def launch_background_job(
    board: Any,
    room_id: str,
    *,
    run_id: str = "",
    kind: str = "manual",
    label: str = "",
    worker_fn: Callable[[threading.Event, str], Any],
) -> dict[str, Any]:
    """Launch a single-flight, cancellable background compaction job for `room_id`."""
    rid = str(room_id or "").strip()
    if not rid:
        raise ValueError("缺少 roomId")

    with _ACTIVE_JOBS_LOCK:
        existing = _ACTIVE_JOBS.get(rid)
        if existing and existing.get("thread") and existing["thread"].is_alive():
            return {
                "accepted": True,
                "background": True,
                "alreadyRunning": True,
                "jobId": existing["jobId"],
                "roomId": rid,
                "progress": get_compaction_progress(rid),
            }
        job_id = f"cmpjob-{uuid.uuid4().hex[:10]}"
        cancel_event = threading.Event()
        init_detail = label or "已进入后台 ATC v3+ 无损压缩队列，前端可继续操作…"
        snap = emit_compact_progress(
            board,
            rid,
            run_id,
            "collect",
            6,
            init_detail,
            status="running",
            jobId=job_id,
            compactionKind=kind,
        )

        def _runner() -> None:
            try:
                worker_fn(cancel_event, job_id)
            except CompactionCancelledError as exc:
                emit_compact_progress(
                    board,
                    rid,
                    run_id,
                    "done",
                    100,
                    str(exc) or "已取消本次后台压缩",
                    status="cancelled",
                    jobId=job_id,
                )
            except Exception as exc:
                emit_compact_progress(
                    board,
                    rid,
                    run_id,
                    "done",
                    100,
                    f"压缩异常：{str(exc)[:180]}",
                    status="error",
                    error=str(exc)[:240],
                    jobId=job_id,
                )
            finally:
                with _ACTIVE_JOBS_LOCK:
                    cur = _ACTIVE_JOBS.get(rid)
                    if cur and cur.get("jobId") == job_id:
                        _ACTIVE_JOBS.pop(rid, None)

        thread = threading.Thread(
            target=_runner,
            name=f"mas-compact-{rid[:8]}",
            daemon=True,
        )
        _ACTIVE_JOBS[rid] = {
            "jobId": job_id,
            "roomId": rid,
            "runId": run_id,
            "kind": kind,
            "cancelEvent": cancel_event,
            "thread": thread,
            "startedAt": time.time(),
        }
        thread.start()

    return {
        "accepted": True,
        "background": True,
        "alreadyRunning": False,
        "jobId": job_id,
        "roomId": rid,
        "progress": snap,
    }


def cancel_background_job(board: Any, room_id: str) -> dict[str, Any]:
    """Request cooperative cancellation of an active background compaction job."""
    rid = str(room_id or "").strip()
    if not rid:
        return {"cancelled": False, "roomId": ""}
    with _ACTIVE_JOBS_LOCK:
        job = _ACTIVE_JOBS.get(rid)
        if not job or not job.get("thread") or not job["thread"].is_alive():
            return {"cancelled": False, "roomId": rid, "jobId": ""}
        job["cancelEvent"].set()
        job_id = str(job.get("jobId") or "")
        run_id = str(job.get("runId") or "")
    emit_compact_progress(
        board,
        rid,
        run_id,
        "done",
        99,
        "正在安全中止后台压缩…",
        status="running",
        jobId=job_id,
        cancelling=True,
    )
    return {"cancelled": True, "roomId": rid, "jobId": job_id}
