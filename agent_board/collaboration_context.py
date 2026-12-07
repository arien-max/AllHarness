"""多Agent协作 · 引用上下文解析、分层注入、不可变快照与评审回写辅助模块。"""
from __future__ import annotations

import hashlib
import math
import re
import time
from typing import Any

from .session_discovery import _redact_secrets, format_handoff_bundle, get_source_detail

MAX_CONTEXT_REFS = 6
DEFAULT_CONTEXT_CHARS = 28_000
MIN_CONTEXT_CHARS = 2_400
DIGEST_MAX_CHARS = 2_500
DIGEST_ITEM_CHARS = 280
REPAIR_MAX_CHARS = 10_000
WRITE_BACK_MAX_CHARS = 2_000
RUN_CONTEXT_TTL_SEC = 90 * 86400

_SOURCE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,24}:[A-Za-z0-9_.:/@-]{1,180}$")

# 明确各调用节点的上下文注入层级，避免同一份全文在单次 run 中被重复投喂。
CONTEXT_INJECTION_TIER: dict[str, str] = {
    "clarify": "digest",
    "clarify-consult": "full",
    "worker_prompt": "full",
    "direct-review": "full",
    "perform_review": "full",
    "perform_repair": "findings_slice",
    "synthesize": "digest",
    "reviewer_mentioned": "digest",
}


def approx_tokens_from_chars(chars: int) -> int:
    """按中英混排经验系数估算 token 数（约 2.2 字符 / token）。"""
    return max(0, int(math.ceil(max(0, int(chars or 0)) / 2.2)))


def validate_source_key(raw_key: Any) -> str:
    """严格校验 sourceKey 格式，拦截路径穿越与非法控制字符。"""
    key = str(raw_key or "").strip()
    if not key or len(key) > 210:
        raise ValueError("引用来源 key 为空或长度超限")
    if ".." in key or "\\" in key or any(ord(ch) < 32 for ch in key):
        raise ValueError(f"引用来源 key 含非法字符: {key[:48]}")
    if not _SOURCE_KEY_RE.match(key):
        raise ValueError(f"引用来源 key 格式无效: {key[:48]}")
    return key


def normalize_context_refs(raw_refs: Any, storage: Any = None) -> list[dict[str, Any]]:
    """规范化前端传入的轻量 contextRefs（上限 6 项），并自动关联已绑定压缩文本。"""
    if raw_refs is None:
        return []
    if not isinstance(raw_refs, list):
        raise ValueError("contextRefs 必须为数组")
    if len(raw_refs) > MAX_CONTEXT_REFS:
        raise ValueError(f"单轮最多引用 {MAX_CONTEXT_REFS} 项上下文，请精简后再发")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_refs:
        if not isinstance(item, dict):
            raise ValueError("contextRefs 每项必须为对象")
        raw_key = item.get("key") or ""
        if not raw_key and item.get("sourceType") and item.get("sourceId"):
            raw_key = f"{item.get('sourceType')}:{item.get('sourceId')}"
        key = validate_source_key(raw_key)
        if key in seen:
            continue
        seen.add(key)
        st, _, sid = key.partition(":")
        has_comp = False
        if storage is not None and hasattr(storage, "get_compressed_context"):
            try:
                rec = storage.get_compressed_context(key)
                has_comp = bool(rec and str(rec.get("compressedText") or "").strip())
            except Exception:
                has_comp = False
        use_compressed = bool(item.get("useCompressed")) if "useCompressed" in item else has_comp
        out.append({
            "key": key,
            "sourceType": str(item.get("sourceType") or st)[:32],
            "sourceId": str(item.get("sourceId") or sid)[:180],
            "harness": str(item.get("harness") or ("board" if st == "board_task" else st.removeprefix("local_")))[:40],
            "title": _redact_secrets(str(item.get("title") or key))[:140],
            "useCompressed": use_compressed,
        })
    return out


def context_refs_signature(refs: list[dict[str, Any]], review_mode: str = "normal") -> str:
    """生成稳定的规范化签名，用于 /send 幂等与 409 冲突校验。"""
    canonical = {
        "mode": str(review_mode or "normal"),
        "refs": [
            {"key": r["key"], "useCompressed": bool(r.get("useCompressed"))}
            for r in (refs or [])
        ],
    }
    encoded = str(canonical).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def _render_source_text(res: dict[str, Any], max_chars: int = 14_000) -> str:
    msgs = res.get("messages") or []
    parts: list[str] = []
    used = 0
    for idx, msg in enumerate(msgs, 1):
        role = str(msg.get("role") or "assistant").upper()
        at = str(msg.get("at") or "").strip()
        head = f"### {idx}. {role}" + (f" ({at})" if at else "")
        body = _redact_secrets(str(msg.get("content") or ""))
        piece = f"{head}\n{body}\n"
        if used + len(piece) > max_chars:
            remain = max(0, max_chars - used - len(head) - 24)
            if remain > 60:
                parts.append(f"{head}\n{body[:remain]}\n…[已截断]")
            break
        parts.append(piece)
        used += len(piece)
    return "\n".join(parts).strip()


def _clip_digest(text: str, limit: int = DIGEST_ITEM_CHARS) -> str:
    clean = re.sub(r"\s+", " ", _redact_secrets(str(text or ""))).strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)] + "…"


def build_coverage_summary(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """生成诚实的两行覆盖率声明（区分取证审计层全文 vs 主理人汇总层摘要）。"""
    total = len(sources)
    included = [s for s in sources if s.get("status") == "ok" and int(s.get("charCount") or 0) > 0]
    unreadable = [s for s in sources if s.get("status") == "unreadable"]
    omitted = [s for s in sources if s.get("status") == "omitted"]
    compressed_cnt = sum(1 for s in included if s.get("useCompressed"))
    raw_cnt = len(included) - compressed_cnt
    truncated_cnt = sum(1 for s in included if s.get("truncated"))
    total_chars = sum(int(s.get("charCount") or 0) for s in included)
    total_tokens = approx_tokens_from_chars(total_chars)

    parts: list[str] = []
    if compressed_cnt:
        parts.append(f"{compressed_cnt} 份压缩精华")
    if raw_cnt:
        parts.append(f"{raw_cnt} 份原文")
    if truncated_cnt:
        parts.append(f"{truncated_cnt} 份有截断")
    if unreadable:
        parts.append(f"{len(unreadable)} 份读取失败未纳入")
    if omitted:
        parts.append(f"{len(omitted)} 份超预算未纳入")
    detail_str = "，".join(parts) if parts else "无有效内容"

    evidence_line = (
        f"取证与审计层（执行专家/独立审计）：纳入 {len(included)}/{total} 份"
        f"（{detail_str}）· 约 {total_chars:,} 字 (≈{total_tokens:,} tok)"
    )
    synthesis_line = (
        f"汇总层（主理人）：仅看 {len(included)} 份摘要索引（每份 ≤{DIGEST_ITEM_CHARS} 字），"
        "细节结论需由执行专家与独立审计取证支撑"
    )
    return {
        "totalRefs": total,
        "includedCount": len(included),
        "compressedCount": compressed_cnt,
        "rawCount": raw_cnt,
        "truncatedCount": truncated_cnt,
        "unreadableCount": len(unreadable),
        "omittedCount": len(omitted),
        "totalChars": total_chars,
        "approxTokens": total_tokens,
        "evidenceLine": evidence_line,
        "synthesisLine": synthesis_line,
    }


def estimate_review_load(
    *,
    total_chars: int,
    room: dict[str, Any],
    team: dict[str, Any],
) -> dict[str, Any]:
    """估算单次多专家评审最坏串行耗时与乐观并行耗时（联动 timeoutSec）。"""
    workers = [e for e in (team or {}).values() if e.get("role") == "worker" and e.get("enabled", True) is not False]
    worker_slots = max(1, min(int(room.get("maxTasks") or 3), len(workers) or 1))
    repair_rounds = max(0, int(room.get("maxRepairRounds") or 1))
    # 最坏情况按串行计算：首轮全量执行 + 每轮返工 + (repair_rounds + 1) 次独立审计
    worst_full_calls = worker_slots * (1 + repair_rounds) + (repair_rounds + 1)
    approx_tok = approx_tokens_from_chars(total_chars)
    per_call_sec = 12.0 + (approx_tok / 1000.0) * 1.4
    worst_sec = round(10.0 + worst_full_calls * per_call_sec, 1)
    best_sec = round(10.0 + ((worker_slots + 1) * per_call_sec) / max(1.0, min(2.5, float(worker_slots))), 1)
    timeout_sec = max(30, int(room.get("timeoutSec") or 180))
    return {
        "approxTokens": approx_tok,
        "estimatedWorstCalls": worst_full_calls + 2,
        "estimatedBestSec": best_sec,
        "estimatedWorstSec": worst_sec,
        "timeoutSec": timeout_sec,
        "timeoutRisk": worst_sec >= timeout_sec * 0.70,
        "estimateModel": "heuristic-v1",
    }


def build_run_context_snapshot(
    board: Any,
    store: Any,
    room: dict[str, Any],
    team: dict[str, Any],
    raw_refs: Any,
    *,
    objective: str = "",
    review_mode: str = "review",
    context_version: int = 1,
) -> dict[str, Any]:
    """解析引用、生成不可变快照、分层载荷与预算/耗时预检。"""
    refs = normalize_context_refs(raw_refs, storage=board.storage)
    if not refs:
        return {}
    workers = [e for e in (team or {}).values() if e.get("role") == "worker" and e.get("enabled", True) is not False]
    est_full_calls = max(2, min(int(room.get("maxTasks") or 3), len(workers) or 1) + 1)
    room_token_budget = max(8_000, int(room.get("tokenBudget") or 120_000))
    max_chars_by_budget = int((room_token_budget * 0.70 * 2.2) / est_full_calls)
    budget_chars = min(DEFAULT_CONTEXT_CHARS, max_chars_by_budget)
    if budget_chars < MIN_CONTEXT_CHARS:
        raise ValueError(
            f"当前群聊 token 预算 ({room_token_budget:,}) 扣除多专家并发调用后，"
            "已不足以容纳引用上下文，请调高预算或移除部分引用项。"
        )

    captured_at = time.time()
    per_source_cap = max(2_000, min(14_000, budget_chars // max(1, len(refs)) + 1_800))
    valid_bundle_inputs: list[dict[str, Any]] = []
    source_records: list[dict[str, Any]] = []

    for ref in refs:
        key = ref["key"]
        st, _, sid = key.partition(":")
        try:
            comp_text = ""
            if ref.get("useCompressed") and hasattr(board.storage, "get_compressed_context"):
                rec = board.storage.get_compressed_context(key)
                comp_text = str((rec or {}).get("compressedText") or "").strip()
            if comp_text:
                redacted = _redact_secrets(comp_text)
                clipped_text = redacted[:per_source_cap]
                truncated = len(redacted) > len(clipped_text)
                snap_hash = hashlib.sha256(clipped_text.encode("utf-8")).hexdigest()[:16]
                src_item = {
                    "key": key,
                    "sourceType": st,
                    "sourceId": sid,
                    "harness": ref.get("harness") or st,
                    "harnessLabel": ref.get("harness") or st,
                    "title": ref.get("title") or key,
                    "cwd": "",
                    "useCompressed": True,
                    "status": "ok",
                    "includedCount": 1,
                    "totalMessageCount": 1,
                    "truncated": truncated,
                    "warnings": [],
                    "charCount": len(clipped_text),
                    "approxTokens": approx_tokens_from_chars(len(clipped_text)),
                    "text": clipped_text,
                    "snapshotHash": snap_hash,
                    "capturedAt": captured_at,
                }
                source_records.append(src_item)
                valid_bundle_inputs.append({**ref, "useCompressed": True, "compressedText": clipped_text})
                continue

            detail = get_source_detail(
                board.storage,
                source_key=key,
                limit=150,
                full=True,
                repo_root=str(getattr(board, "repo_root", "") or ""),
            )
            if not detail or not detail.get("ok"):
                raise ValueError((detail or {}).get("error") or "来源不存在或无法读取")
            src_meta = detail.get("source") or {}
            rendered = _render_source_text(detail, max_chars=per_source_cap)
            if not rendered:
                raise ValueError("来源文本内容为空")
            snap_hash = hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]
            src_item = {
                "key": key,
                "sourceType": st,
                "sourceId": sid,
                "harness": src_meta.get("harness") or ref.get("harness") or st,
                "harnessLabel": src_meta.get("harnessLabel") or src_meta.get("harness") or ref.get("harness") or st,
                "title": _redact_secrets(str(src_meta.get("title") or ref.get("title") or key))[:140],
                "cwd": str(src_meta.get("cwd") or "")[:180],
                "useCompressed": False,
                "status": "ok",
                "includedCount": int(detail.get("includedMessageCount") or len(detail.get("messages") or [])),
                "totalMessageCount": int(detail.get("messageCount") or len(detail.get("messages") or [])),
                "truncated": bool(detail.get("truncated")) or len(rendered) >= per_source_cap - 40,
                "warnings": [str(w) for w in (detail.get("warnings") or [])[:3]],
                "charCount": len(rendered),
                "approxTokens": approx_tokens_from_chars(len(rendered)),
                "text": rendered,
                "snapshotHash": snap_hash,
                "capturedAt": captured_at,
            }
            source_records.append(src_item)
            valid_bundle_inputs.append({**ref, "useCompressed": False, "title": src_item["title"], "cwd": src_item["cwd"]})
        except Exception as exc:
            source_records.append({
                "key": key,
                "sourceType": st,
                "sourceId": sid,
                "harness": ref.get("harness") or st,
                "harnessLabel": ref.get("harness") or st,
                "title": ref.get("title") or key,
                "cwd": "",
                "useCompressed": bool(ref.get("useCompressed")),
                "status": "unreadable",
                "includedCount": 0,
                "totalMessageCount": 0,
                "truncated": False,
                "warnings": [_redact_secrets(str(exc))[:140]],
                "charCount": 0,
                "approxTokens": 0,
                "text": "",
                "snapshotHash": "",
                "capturedAt": captured_at,
            })

    if not valid_bundle_inputs:
        reasons = "；".join(
            f"{s['title']}: {(s['warnings'] or ['不可读'])[0]}" for s in source_records[:3]
        )
        raise ValueError(f"所有引用上下文均无法读取，无法发起评审（{reasons}）")

    bundle_text, bundle_attachments = format_handoff_bundle(
        board.storage,
        valid_bundle_inputs,
        user_intent=objective or "请按多专家协同规范独立取证评审并输出结构化结论。",
        target_harness="multi-agent-review",
        budget=budget_chars,
    )
    bundle_text = _redact_secrets(bundle_text)

    # 同步 format_handoff_bundle 后的真实纳入状态
    att_by_key = {str(a.get("key") or ""): a for a in (bundle_attachments or [])}
    for rec in source_records:
        if rec["status"] != "ok":
            continue
        att = att_by_key.get(rec["key"])
        if not att or (int(att.get("messageCount") or 0) == 0 and att.get("warning")):
            rec["status"] = "omitted"
            rec["truncated"] = True
            if att and att.get("warning"):
                rec["warnings"] = [str(att["warning"])]
        elif att:
            rec["truncated"] = bool(rec["truncated"] or att.get("truncated"))

    coverage = build_coverage_summary(source_records)
    digest_lines = [
        f"引用上下文索引（v{context_version} · {coverage['evidenceLine']}）："
    ]
    for idx, rec in enumerate(source_records, 1):
        tag = "✦压缩" if rec["useCompressed"] else "原文"
        if rec["status"] == "unreadable":
            digest_lines.append(f"{idx}. [{rec['harnessLabel']}] {rec['title']} ({rec['key']}) — 读取失败未纳入")
        elif rec["status"] == "omitted":
            digest_lines.append(f"{idx}. [{rec['harnessLabel']}] {rec['title']} ({rec['key']}) — 超预算未纳入")
        else:
            snippet = _clip_digest(rec["text"], DIGEST_ITEM_CHARS)
            digest_lines.append(
                f"{idx}. [{rec['harnessLabel']} · {tag}] {rec['title']} ({rec['key']}, 约{rec['charCount']}字): {snippet}"
            )
    digest_text = "\n".join(digest_lines)[:DIGEST_MAX_CHARS]
    active_notices: list[dict[str, Any]] = []
    try:
        from . import notices_store
        active_notices = notices_store.list_active_notices(
            board.storage,
            project=str((room or {}).get("project") or ""),
        )
        notice_block = notices_store.format_notices_prompt(active_notices)
        if notice_block:
            bundle_text = f"{notice_block}\n\n{bundle_text}" if bundle_text else notice_block
            digest_text = f"{notice_block}\n\n{digest_text}" if digest_text else notice_block
    except Exception:
        active_notices = []
    estimate = estimate_review_load(total_chars=len(bundle_text), room=room, team=team)
    light_attachments = [
        {
            "key": s["key"],
            "harness": s["harness"],
            "harnessLabel": s["harnessLabel"],
            "title": s["title"],
            "useCompressed": s["useCompressed"],
            "status": s["status"],
            "includedCount": s["includedCount"],
            "totalMessageCount": s["totalMessageCount"],
            "truncated": s["truncated"],
            "charCount": s["charCount"],
            "approxTokens": s["approxTokens"],
            "warnings": s["warnings"],
        }
        for s in source_records
    ]
    return {
        "contextVersion": int(context_version),
        "reviewMode": str(review_mode or "review"),
        "capturedAt": captured_at,
        "expiresAt": captured_at + RUN_CONTEXT_TTL_SEC,
        "budgetChars": budget_chars,
        "bundleText": bundle_text,
        "digestText": digest_text,
        "sources": source_records,
        "attachments": light_attachments,
        "coverage": coverage,
        "estimate": estimate,
        "activeNotices": active_notices,
        "snapshotHash": hashlib.sha256(bundle_text.encode("utf-8")).hexdigest()[:24],
    }


def build_repair_context_block(snapshot: dict[str, Any] | None, findings: list[str] | None) -> str:
    """返工阶段专用上下文：仅提供索引摘要 + 命中审计 findings 的 1–2 个来源片段。"""
    if not snapshot:
        return ""
    parts = [str(snapshot.get("digestText") or "")]
    findings_text = " ".join(str(x or "") for x in (findings or [])).lower()
    sources = [s for s in (snapshot.get("sources") or []) if s.get("status") == "ok" and s.get("text")]
    matched: list[dict[str, Any]] = []
    for src in sources:
        tokens = [t for t in re.split(r"[\s:/._-]+", f"{src.get('title', '')} {src.get('key', '')}".lower()) if len(t) >= 3]
        if any(tok in findings_text for tok in tokens):
            matched.append(src)
    if not matched and sources:
        matched = sources[:1]
    remaining = max(0, REPAIR_MAX_CHARS - len(parts[0]) - 80)
    for src in matched[:2]:
        if remaining < 400:
            break
        excerpt = _redact_secrets(str(src.get("text") or ""))[: min(4_500, remaining)]
        block = f"\n\n[返工定位片段 · {src.get('title') or src.get('key')}]\n{excerpt}"
        parts.append(block)
        remaining -= len(block)
    return "".join(parts).strip()


def prune_expired_run_contexts(store: Any, limit: int = 80) -> int:
    """清理超过 TTL 的历史 run_context 快照记录，防止存储无限膨胀。"""
    now = time.time()
    removed = 0
    try:
        rows = store.list("run_context", limit=limit, include_archived=True)
    except Exception:
        return 0
    for row in rows:
        exp = float(row.get("expiresAt") or 0)
        rid = str(row.get("id") or "")
        if exp > 0 and exp < now and rid:
            try:
                with store.storage._db_lock, store.storage.conn:
                    store.storage.conn.execute(
                        "DELETE FROM collaboration_objects WHERE kind='run_context' AND id=?",
                        (rid,),
                    )
                removed += 1
            except Exception:
                pass
    return removed


def save_run_context(store: Any, run_id: str, room_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """保存不可变 run_context 快照并顺带清理过期快照。"""
    prune_expired_run_contexts(store)
    record = dict(snapshot, id=run_id, roomId=room_id, runId=run_id)
    return store.save("run_context", record)


def check_stale_source_keys(board: Any, snapshot: dict[str, Any] | None) -> list[str]:
    """轻量检测快照中哪些本地源在快照捕获后又发生了更新（仅提示，不修改快照正文）。"""
    if not snapshot:
        return []
    captured_at = float(snapshot.get("capturedAt") or 0)
    if captured_at <= 0:
        return []
    stale: list[str] = []
    for src in (snapshot.get("sources") or [])[:MAX_CONTEXT_REFS]:
        key = str(src.get("key") or "")
        if not key or src.get("status") == "unreadable":
            continue
        try:
            detail = get_source_detail(
                board.storage,
                source_key=key,
                limit=4,
                full=False,
                repo_root=str(getattr(board, "repo_root", "") or ""),
            )
            src_info = (detail or {}).get("source") or {}
            updated = src_info.get("updatedAt")
            if isinstance(updated, (int, float)) and float(updated) > captured_at + 1.0:
                stale.append(key)
        except Exception:
            continue
    return stale


def format_write_back_text(
    run: dict[str, Any],
    room: dict[str, Any],
    review: dict[str, Any] | None,
    custom_text: str = "",
) -> str:
    """构造带机器可识别隔离头与防误执行声明的任务板回写评论（≤2000字）。"""
    rev = review or {}
    verdict = str(rev.get("verdict") or "UNKNOWN").upper()
    if verdict not in ("PASS", "REJECT"):
        verdict = "UNKNOWN"
    ctx_v = int(run.get("contextVersion") or 1)
    header = f"REVIEW_ONLY run={str(run.get('id') or '')[:12]} verdict={verdict} ctx_v={ctx_v}"
    footer = "[以上为多Agent评审参考记录，非自动执行指令；如需按此修改，请由人工在任务说明中确认下达。]"

    body = str(custom_text or "").strip()
    if not body:
        cov = run.get("contextCoverage") or {}
        findings = [str(x).strip() for x in (rev.get("findings") or []) if str(x).strip()]
        limits = [str(x).strip() for x in (rev.get("limitations") or []) if str(x).strip()]
        lines = [
            f"群聊：{room.get('name') or room.get('id') or '多Agent协作'}",
            f"结论：{'通过 (PASS)' if verdict == 'PASS' else ('驳回 (REJECT)' if verdict == 'REJECT' else '未知')}",
        ]
        if cov.get("evidenceLine"):
            lines.append(f"覆盖率：{cov['evidenceLine']}")
        if findings:
            lines.append("关键发现：")
            lines.extend(f"- {item}" for item in findings[:8])
        if limits:
            lines.append("局限与边界：")
            lines.extend(f"- {item}" for item in limits[:4])
        body = "\n".join(lines)

    if not body.startswith("REVIEW_ONLY "):
        body = f"{header}\n{body}"
    body = _redact_secrets(body)
    max_body = WRITE_BACK_MAX_CHARS - len(footer) - 2
    if len(body) > max_body:
        body = body[: max(0, max_body - 12)].rstrip() + "\n…[已截断]"
    return f"{body}\n{footer}"


def get_run_context_for_room(board: Any, store: Any, run_id: str, *, room_id: str) -> dict[str, Any]:
    """按房间一致性校验读取不可变 run_context 快照（强制 room_id 非空）。"""
    rid = str(run_id or "").strip()
    rm_id = str(room_id or "").strip()
    if not rid:
        raise ValueError("缺少 runId")
    if not rm_id:
        raise ValueError("缺少 roomId，拒绝读取历史快照")
    run = store.get("run", rid)
    if not run:
        raise ValueError("任务不存在")
    if str(run.get("roomId") or "") != rm_id:
        raise ValueError("该任务不属于当前群聊")
    snap = store.get("run_context", rid)
    if not snap:
        return {"runId": rid, "roomId": run.get("roomId") or "", "missing": True, "sources": [], "sourceStaleKeys": []}
    return dict(snap, missing=False, sourceStaleKeys=check_stale_source_keys(board, snap))


def execute_write_back_review(board: Any, store: Any, lock: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """在锁内幂等将评审结论回写到任务板评论，固定独立审计者身份与 REVIEW_ONLY 隔离头。"""
    with lock:
        run_id = str(payload.get("runId") or "").strip()
        if not run_id:
            raise ValueError("缺少 runId")
        run = store.get("run", run_id)
        if not run:
            raise ValueError("任务不存在")
        if run.get("archived"):
            raise ValueError("已归档任务不可再回写到任务板")
        raw_tid = payload.get("taskId")
        if isinstance(raw_tid, bool):
            raise ValueError("taskId 无效")
        try:
            task_id = int(raw_tid)
        except (TypeError, ValueError):
            raise ValueError("taskId 无效")
        if task_id < 1 or task_id > 10**9:
            raise ValueError("taskId 超出范围")
        cited_keys = {str(r.get("key") or "") for r in (run.get("contextRefs") or [])}
        if f"board_task:{task_id}" not in cited_keys:
            raise ValueError(f"任务 #{task_id} 未被本次评审引用，拒绝回写")
        task_row, _, _ = board.storage.get_task_full(task_id)
        if not task_row:
            raise ValueError(f"任务 #{task_id} 不存在")
        write_backs = run.setdefault("writeBacks", {})
        if str(task_id) in write_backs:
            return {"alreadyWritten": True, "writeBack": write_backs[str(task_id)], "writeBacks": write_backs}
        room = store.get("room", run.get("roomId") or "") or run.get("room") or {}
        reviewer = (run.get("team") or {}).get(room.get("reviewerId") or "") or {}
        actor = f"reviewer:{reviewer.get('name') or '独立审计'}"
        content = format_write_back_text(run, room, run.get("review"), custom_text=str(payload.get("text") or ""))
        res = board.say(task_id, actor, content)
        if not isinstance(res, dict) or not res.get("ok"):
            raise RuntimeError((res or {}).get("error") or "写入任务板评论失败")
        entry = {
            "taskId": task_id,
            "at": time.time(),
            "actor": actor,
            "contextVersion": int(run.get("contextVersion") or 1),
            "hash": hashlib.sha256(content.encode("utf-8")).hexdigest()[:16],
        }
        write_backs[str(task_id)] = entry
        store.save("run", run)
        return {"alreadyWritten": False, "writeBack": entry, "writeBacks": write_backs}


def preview_room_context(board: Any, store: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """只读预检：按房间预算与专家配置返回单一口径的 coverage / estimate / budgetChars。"""
    room = store.get("room", str(payload.get("roomId") or ""))
    if not room:
        raise ValueError("群聊不存在")
    experts = {x["id"]: x for x in store.list("expert")}
    team = {x: dict(experts[x]) for x in room.get("members") or [] if x in experts}
    raw_refs = payload.get("contextRefs") or []
    if not raw_refs:
        return {"empty": True, "budgetChars": DEFAULT_CONTEXT_CHARS, "coverage": {}, "estimate": {}}
    snap = build_run_context_snapshot(
        board,
        store,
        room,
        team,
        raw_refs,
        objective=str(payload.get("text") or ""),
        review_mode=str(payload.get("reviewMode") or "review"),
    )
    return {
        "empty": False,
        "budgetChars": snap.get("budgetChars") or DEFAULT_CONTEXT_CHARS,
        "coverage": snap.get("coverage") or {},
        "estimate": snap.get("estimate") or {},
    }
