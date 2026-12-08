"""Self-evolving Knowledge Base engine: drift grading, auto-linking, write-time dedup, lint, health & self-healing."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import kb_quality, kb_wiki, openai_api
from .kb_engine import KbEngine, sanitize_entry_payload
from .kb_store import GLOBAL_PROJECT, KbStore, norm_project_key

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_GENERIC_TAGS = frozenset({"auto", "collaboration", "auto-recorded", "compact-archive", "wiki", "git-hotspot", "possible-dup"})
_JUNK_TITLE_RE = re.compile(r"^协作结论[:：]\s*(你好|您好|hi|hello|hey|test|测试|在吗|ok|好的)\W*$", re.IGNORECASE)
_COMPACT_TITLE_RE = re.compile(r"^群聊压缩原文\[([^\]]+?)(?:·(E\d+|M))?\]")

_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_HEAL_ACTIVE: set[str] = set()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(ts_str: str) -> float:
    raw = str(ts_str or "").strip()[:19]
    if not raw:
        return 0.0
    try:
        return time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


_tokens = kb_quality.canonical_tokens
_jaccard = kb_quality.jaccard


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None


def drift_level(commits: int, changed_lines: int) -> str:
    """Classify code drift severity into fresh / aging / stale."""
    c = max(0, int(commits or 0))
    lines = max(0, int(changed_lines or 0))
    if c >= 10 or (c >= 3 and lines >= 120):
        return "stale"
    if c >= 3:
        return "aging"
    return "fresh"


def rebuild_links(store: KbStore, project_key: str) -> int:
    """Rebuild 0-LLM relationship edges (shares_file / related / supersedes) for a project."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    entries = store.list_entries(project_key=proj, exclude_statuses=("archived",), limit=500)
    links: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()

    # Supersedes edges
    by_id = {e["id"]: e for e in entries}
    for e in entries:
        sup = str(e.get("supersededBy") or "").strip()
        if sup and sup in by_id and sup != e["id"]:
            key = (sup, e["id"], "supersedes")
            if key not in seen_pairs:
                seen_pairs.add(key)
                links.append({"srcId": sup, "dstId": e["id"], "rel": "supersedes", "weight": 1.0})

    # Pairwise fileRefs & tag similarity
    prepared = []
    for e in entries:
        refs = {str(r).strip().replace("\\", "/") for r in (e.get("fileRefs") or []) if str(r).strip()}
        tags = {str(t).strip().lower() for t in (e.get("tags") or []) if str(t).strip() and str(t).strip().lower() not in _GENERIC_TAGS}
        prepared.append((e["id"], refs, tags))

    n = len(prepared)
    for i in range(n):
        id_a, refs_a, tags_a = prepared[i]
        for j in range(i + 1, n):
            id_b, refs_b, tags_b = prepared[j]
            shared = refs_a & refs_b
            if shared:
                links.append({"srcId": id_a, "dstId": id_b, "rel": "shares_file", "weight": float(len(shared))})
            elif tags_a and tags_b:
                jac = _jaccard(tags_a, tags_b)
                if jac >= 0.5:
                    links.append({"srcId": id_a, "dstId": id_b, "rel": "related", "weight": round(jac, 3)})

    return store.replace_auto_links(proj, links)


def link_entry_incremental(store: KbStore, entry: dict[str, Any]) -> int:
    """Incrementally add shares_file / related edges for a single new entry in O(n) without full-graph rebuild."""
    if not entry or entry.get("status") == "archived":
        return 0
    proj = norm_project_key(entry.get("projectKey") or "") or GLOBAL_PROJECT
    eid = str(entry.get("id") or "").strip()
    if not eid:
        return 0
    refs_a = {str(r).strip().replace("\\", "/") for r in (entry.get("fileRefs") or []) if str(r).strip()}
    tags_a = {str(t).strip().lower() for t in (entry.get("tags") or []) if str(t).strip() and str(t).strip().lower() not in _GENERIC_TAGS}
    if not refs_a and not tags_a:
        return 0
    existing_links = store.list_links(proj, entry_id=eid, include_invalid=False, limit=200)
    already = {(lk["srcId"], lk["dstId"], lk["rel"]) for lk in existing_links}
    added = 0
    for other in store.list_entries(project_key=proj, exclude_statuses=("archived",), limit=500):
        oid = str(other.get("id") or "")
        if not oid or oid == eid or other.get("status") == "archived":
            continue
        refs_b = {str(r).strip().replace("\\", "/") for r in (other.get("fileRefs") or []) if str(r).strip()}
        shared = refs_a & refs_b
        if shared:
            if (eid, oid, "shares_file") not in already and (oid, eid, "shares_file") not in already:
                store.add_link(proj, eid, oid, "shares_file", weight=float(len(shared)), origin="auto")
                added += 1
        elif tags_a:
            tags_b = {str(t).strip().lower() for t in (other.get("tags") or []) if str(t).strip() and str(t).strip().lower() not in _GENERIC_TAGS}
            jac = _jaccard(tags_a, tags_b)
            if jac >= 0.5 and (eid, oid, "related") not in already and (oid, eid, "related") not in already:
                store.add_link(proj, eid, oid, "related", weight=round(jac, 3), origin="auto")
                added += 1
    return added


def link_on_write(store: KbStore, engine: KbEngine, entry: dict[str, Any]) -> list[str]:
    """Mem0-style write-time near-duplicate detection (0-LLM)."""
    if not entry or entry.get("category") == "episode":
        return []
    proj = norm_project_key(entry.get("projectKey") or "") or GLOBAL_PROJECT
    q = f"{entry.get('title', '')} {str(entry.get('summary') or '')[:80]}".strip()
    if not q:
        return []
    hits = engine.search(proj, q, include_global=False, include_candidates=True, limit=4).get("items") or []
    src_toks = _tokens(q)
    matched_ids: list[str] = []
    for h in hits:
        hid = str(h.get("id") or "")
        if not hid or hid == entry["id"] or h.get("category") == "episode":
            continue
        other_q = f"{h.get('title', '')} {str(h.get('summary') or '')[:80]}"
        if _jaccard(src_toks, _tokens(other_q)) >= 0.45:
            store.add_link(proj, entry["id"], hid, "possible_dup", weight=0.8, origin="auto")
            matched_ids.append(hid)
    if matched_ids:
        store.add_tag(entry["id"], "possible-dup")
    return matched_ids


def _compact_run_key(entry: dict[str, Any]) -> tuple[str, str] | None:
    tags = [str(t) for t in (entry.get("tags") or [])]
    if "compact-archive" not in tags:
        return None
    title = str(entry.get("title") or "")
    room = ""
    epoch = ""
    for t in tags:
        if t.startswith("room:"):
            room = t
        elif t.startswith("epoch:"):
            epoch = t
    m = _COMPACT_TITLE_RE.match(title)
    if m:
        room = room or m.group(1).strip()
        epoch = epoch or (m.group(2) or "M")
    if not room:
        return None
    return (room, epoch or "M")


def lint(store: KbStore, engine: KbEngine, project_key: str, repo_root: str = "") -> dict[str, Any]:
    """Comprehensive KB lint: detects near-dups, exact dups, dup compaction runs, bad summaries, junk, wiki pollution & drift."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    entries = store.list_entries(project_key=proj, exclude_statuses=("archived",), limit=1200)
    links = store.list_links(proj, include_invalid=False, limit=1000)
    linked_ids: set[str] = set()
    dup_pairs: list[dict[str, Any]] = []
    dup_seen: set[tuple[str, str]] = set()
    by_id = {e["id"]: e for e in entries}

    for lk in links:
        linked_ids.add(lk["srcId"])
        linked_ids.add(lk["dstId"])
        if lk["rel"] == "possible_dup" and lk["srcId"] in by_id and lk["dstId"] in by_id:
            a, b = sorted((lk["srcId"], lk["dstId"]))
            if (a, b) not in dup_seen and by_id[a]["status"] != "archived" and by_id[b]["status"] != "archived":
                dup_seen.add((a, b))
                dup_pairs.append({
                    "id": a,
                    "otherId": b,
                    "title": by_id[a]["title"],
                    "otherTitle": by_id[b]["title"],
                    "reason": "写入查重发现近似条目",
                })

    active_non_ep = [
        e for e in entries
        if e["status"] != "archived" and e.get("category") != "episode" and not str(e.get("id") or "").startswith("kb-wiki-")
    ]
    tok_cache = {e["id"]: _tokens(e["title"]) for e in active_non_ep}
    sim_cache = {e["id"]: kb_quality.simhash64(f"{e['title']} {e['summary']}") for e in active_non_ep}
    for i in range(len(active_non_ep)):
        ea = active_non_ep[i]
        for j in range(i + 1, len(active_non_ep)):
            eb = active_non_ep[j]
            jac = _jaccard(tok_cache[ea["id"]], tok_cache[eb["id"]])
            hdist = kb_quality.hamming_distance(sim_cache[ea["id"]], sim_cache[eb["id"]])
            if jac >= 0.6 or (sim_cache[ea["id"]] and sim_cache[eb["id"]] and hdist <= 4):
                a, b = sorted((ea["id"], eb["id"]))
                if (a, b) not in dup_seen:
                    dup_seen.add((a, b))
                    dup_pairs.append({
                        "id": a,
                        "otherId": b,
                        "title": by_id[a]["title"],
                        "otherTitle": by_id[b]["title"],
                        "reason": "标题/语义高度相似 (Jaccard ≥ 0.6)",
                    })

    # Exact duplicate detection across ALL non-archived entries (including episodes!)
    non_archived = [e for e in entries if e["status"] != "archived"]
    non_archived_sorted = sorted(
        non_archived,
        key=lambda r: (
            1 if r.get("pinned") else 0,
            1 if r.get("status") == "active" else 0,
            int(r.get("hitCount") or 0),
            str(r.get("updatedAt") or ""),
        ),
        reverse=True,
    )
    exact_dups: list[dict[str, Any]] = []
    seen_body_fp: dict[str, dict[str, Any]] = {}
    seen_ts_fp: dict[tuple[str, str, str], dict[str, Any]] = {}
    dup_id_set: set[str] = set()
    for e in non_archived_sorted:
        if e.get("pinned") or str(e.get("id") or "").startswith("kb-wiki-"):
            continue
        bfp = kb_quality.body_fingerprint(e.get("body") or "")
        t_norm = kb_quality.normalize_single_line(e.get("title") or "", 120).lower()
        s_norm = kb_quality.normalize_single_line(e.get("summary") or "", 240).lower()
        key_ts = (str(e.get("category") or ""), t_norm, s_norm)
        keeper = None
        reason = ""
        if bfp and len(str(e.get("body") or "").strip()) >= 24 and bfp in seen_body_fp:
            keeper = seen_body_fp[bfp]
            reason = "正文内容完全重复"
        elif key_ts in seen_ts_fp and e.get("category") == "episode":
            keeper = seen_ts_fp[key_ts]
            reason = "同标题与摘要的重复流水条目"
        if keeper and keeper["id"] != e["id"]:
            dup_id_set.add(e["id"])
            exact_dups.append({
                "id": e["id"],
                "intoId": keeper["id"],
                "title": e["title"],
                "reason": reason,
            })
        else:
            if bfp and len(str(e.get("body") or "").strip()) >= 24:
                seen_body_fp[bfp] = e
            seen_ts_fp[key_ts] = e

    # Duplicate compaction batches: same (room, epoch) archived multiple times at different timestamps
    dup_compactions: list[dict[str, Any]] = []
    compact_groups: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for e in non_archived:
        if e["id"] in dup_id_set or e.get("pinned"):
            continue
        ck = _compact_run_key(e)
        if not ck:
            continue
        ts_batch = str(e.get("createdAt") or e.get("updatedAt") or "")[:16]
        ev_run = next((str(x) for x in (e.get("evidence") or []) if str(x).startswith("collab_run:")), "")
        batch_key = ev_run or ts_batch
        compact_groups.setdefault(ck, {}).setdefault(batch_key, []).append(e)
    for ck, batches in compact_groups.items():
        if len(batches) <= 1:
            continue
        ordered_batches = sorted(
            batches.items(),
            key=lambda kv: (max(str(x.get("updatedAt") or "") for x in kv[1]), len(kv[1])),
            reverse=True,
        )
        for _bkey, stale_list in ordered_batches[1:]:
            for e in stale_list:
                dup_id_set.add(e["id"])
                dup_compactions.append({
                    "id": e["id"],
                    "title": e["title"],
                    "reason": f"同群聊纪元 {ck[0]}·{ck[1]} 重复归档旧批次",
                })

    # Detect multiline or identical summaries within compaction chunks
    bad_summaries: list[dict[str, Any]] = []
    sum_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in non_archived:
        if e["id"] in dup_id_set:
            continue
        raw_sum = str(e.get("summary") or "")
        if "\n" in raw_sum or "\r" in raw_sum:
            bad_summaries.append({"id": e["id"], "title": e["title"], "reason": "摘要含换行符破坏Markdown格式"})
        ck = _compact_run_key(e)
        if ck:
            sum_groups.setdefault(ck, []).append(e)
    bad_sum_ids = {x["id"] for x in bad_summaries}
    for _ck, grp in sum_groups.items():
        if len(grp) < 2:
            continue
        sum_counts: dict[str, int] = {}
        for e in grp:
            ns = kb_quality.normalize_single_line(e.get("summary") or "", 180)
            sum_counts[ns] = sum_counts.get(ns, 0) + 1
        if any(v >= 2 for v in sum_counts.values()):
            for e in grp:
                ns = kb_quality.normalize_single_line(e.get("summary") or "", 180)
                if sum_counts.get(ns, 0) >= 2 and e["id"] not in bad_sum_ids:
                    bad_sum_ids.add(e["id"])
                    bad_summaries.append({"id": e["id"], "title": e["title"], "reason": "同纪元切片摘要完全重复"})

    now_ts = time.time()
    junk: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []
    stalled: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    legacy_episodes: list[dict[str, Any]] = []

    # Track routine close episodes (keep at most 10 newest routine close logs, flag older ones as noise)
    close_episodes = [
        e for e in non_archived
        if e["id"] not in dup_id_set
        and e.get("category") == "episode"
        and "close" in (e.get("tags") or [])
        and not e.get("pinned")
        and int(e.get("hitCount") or 0) == 0
    ]
    close_episodes.sort(key=lambda r: str(r.get("updatedAt") or ""), reverse=True)
    routine_close_ids = {
        e["id"] for idx, e in enumerate(close_episodes)
        if kb_quality.is_routine_close_noise(e.get("body") or e.get("summary") or "") and idx >= 5
    }

    for e in non_archived:
        eid = str(e.get("id") or "")
        title = str(e.get("title") or "")
        tags = e.get("tags") or []
        if "compact-archive" in tags and e.get("category") != "episode":
            legacy_episodes.append({"id": eid, "title": title, "reason": "群聊压缩原文应归类为 episode"})

        if eid not in dup_id_set:
            is_j, j_reason = kb_quality.is_junk_entry(e)
            if is_j:
                junk.append({"id": eid, "title": title, "reason": j_reason})
            elif eid in routine_close_ids:
                junk.append({"id": eid, "title": title, "reason": "例行收工流水账（无复用架构/踩坑结论）"})

        fr = str(e.get("freshness") or "fresh")
        if e["status"] == "stale" or fr in ("stale", "aging", "deprecated"):
            stale.append({
                "id": eid,
                "title": title,
                "freshness": fr,
                "status": e["status"],
                "reason": e.get("staleReason") or "需要核验或更新",
                "ts": e.get("updatedAt") or "",
            })

        age_days = (now_ts - _parse_ts(e.get("updatedAt") or "")) / 86400.0 if e.get("updatedAt") else 0.0
        if e["status"] == "candidate" and age_days > 7.0:
            stalled.append({"id": eid, "title": title, "reason": f"候选卡已滞留 {int(age_days)} 天", "ts": e.get("updatedAt") or ""})

        if (
            not e["pinned"]
            and e.get("category") != "episode"
            and not eid.startswith("kb-wiki-")
            and not (e.get("fileRefs") or [])
            and eid not in linked_ids
            and int(e.get("hitCount") or 0) == 0
            and age_days > 30.0
        ):
            orphans.append({"id": eid, "title": title, "reason": "超过 30 天无引用、无关联、零命中", "ts": e.get("updatedAt") or ""})

    wiki_issues: list[dict[str, Any]] = []
    if proj != GLOBAL_PROJECT:
        try:
            wiki = kb_wiki.WikiStore(store)
            tree = wiki.get_tree(proj, repo_root=repo_root)
            for nid in (tree.get("contaminatedNotes") or []):
                wiki_issues.append({"id": nid, "title": f"Wiki:{nid}", "reason": "Wiki 正文混入流水/重复切片"})
            if tree.get("archDiagramStale"):
                wiki_issues.append({"id": "arch-flow-diagram", "title": "系统核心引擎动态架构流程图", "reason": "架构图已过时待重绘"})
        except Exception:
            pass

    raw_gaps = store.query_gaps(proj, days=14, limit=15)
    unresolved_gaps: list[dict[str, Any]] = []
    covered_gaps: list[dict[str, Any]] = []
    for g in raw_gaps:
        q_txt = str(g.get("query") or "").strip()
        if not q_txt:
            continue
        try:
            # Read-only engine.search avoids writing back to kb_queries
            hit_res = engine.search(proj, q_txt, include_global=True, include_candidates=False, limit=1)
            if hit_res.get("items"):
                covered_gaps.append(g)
                continue
        except Exception:
            pass
        if len(unresolved_gaps) < 10:
            unresolved_gaps.append(g)

    return {
        "ok": True,
        "projectKey": proj,
        "duplicates": dup_pairs[:30],
        "exactDuplicates": exact_dups[:120],
        "dupCompactionRuns": dup_compactions[:120],
        "badSummaries": bad_summaries[:120],
        "junk": junk[:120],
        "orphans": orphans[:30],
        "stalled": stalled[:30],
        "stale": stale[:40],
        "legacyEpisodes": legacy_episodes[:80],
        "wikiContamination": wiki_issues[:10],
        "gaps": unresolved_gaps,
        "coveredGaps": covered_gaps[:20],
    }


def apply_lint(
    store: KbStore,
    project_key: str,
    lint_res: dict[str, Any],
    actor: str = "kb-lint",
    *,
    dry_run: bool = False,
    max_episodes: int = 40,
    adaptive_snr: bool = True,
) -> dict[str, int]:
    """Apply deterministic lint fixes (supports dry_run=True for 100% consistent preview)."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    reclassified = 0
    archived_exact_dups = 0
    archived_dup_compactions = 0
    normalized_summaries = 0
    archived_junk = 0
    archived_episodes = 0
    cleaned_legacy_wiki = 0
    auto_resolved_gaps = 0
    archived_ids: set[str] = set()

    for item in lint_res.get("legacyEpisodes") or []:
        e = store.get_entry(item["id"])
        if e and e["status"] != "archived" and e.get("category") != "episode":
            if not dry_run:
                store.upsert_entry(
                    {**e, "category": "episode"},
                    actor=actor,
                    harness="lint",
                    reason="lint_reclassify_episode",
                    allow_pinned_override=True,
                    refresh_index=False,
                )
            reclassified += 1

    for item in lint_res.get("exactDuplicates") or []:
        e = store.get_entry(item["id"])
        if e and not e["pinned"] and e["status"] != "archived" and e["id"] not in archived_ids:
            archived_ids.add(e["id"])
            if not dry_run:
                store.upsert_entry(
                    {**e, "status": "archived", "supersededBy": item.get("intoId") or e.get("supersededBy") or ""},
                    actor=actor,
                    harness="lint",
                    reason="lint_archive_exact_dup",
                    refresh_index=False,
                )
            archived_exact_dups += 1

    for item in lint_res.get("dupCompactionRuns") or []:
        e = store.get_entry(item["id"])
        if e and not e["pinned"] and e["status"] != "archived" and e["id"] not in archived_ids:
            archived_ids.add(e["id"])
            if not dry_run:
                store.upsert_entry(
                    {**e, "status": "archived"},
                    actor=actor,
                    harness="lint",
                    reason="lint_archive_dup_compact_run",
                    refresh_index=False,
                )
            archived_dup_compactions += 1

    for item in lint_res.get("junk") or []:
        e = store.get_entry(item["id"])
        if e and not e["pinned"] and e["status"] != "archived" and e["id"] not in archived_ids:
            archived_ids.add(e["id"])
            if not dry_run:
                store.upsert_entry(
                    {**e, "status": "archived"},
                    actor=actor,
                    harness="lint",
                    reason="lint_archive_junk",
                    refresh_index=False,
                )
            archived_junk += 1

    for item in lint_res.get("badSummaries") or []:
        e = store.get_entry(item["id"])
        if not e or e["status"] == "archived" or e["id"] in archived_ids:
            continue
        body_core = kb_quality.strip_compaction_header(e.get("body") or "")
        m_part = re.search(r"\((\d+)/(\d+)\)", str(e.get("title") or ""))
        if m_part:
            new_sum = kb_quality.extract_chunk_summary(body_core or e.get("body") or "", int(m_part.group(1)), int(m_part.group(2)))
        else:
            new_sum = kb_quality.normalize_single_line(e.get("summary") or body_core, 200)
        if new_sum and new_sum != e.get("summary"):
            if not dry_run:
                store.upsert_entry(
                    {**e, "summary": new_sum},
                    actor=actor,
                    harness="lint",
                    reason="lint_normalize_summary",
                    allow_pinned_override=True,
                    refresh_index=False,
                )
            normalized_summaries += 1

    # Archive legacy bare kb-wiki-{nid} mirrors if project-scoped mirror already exists
    if proj != GLOBAL_PROJECT:
        for e in store.list_entries(project_key=proj, limit=400):
            eid = str(e.get("id") or "")
            if eid.startswith("kb-wiki-") and not eid.startswith(f"kb-wiki-{proj}-") and str(e.get("sourceHarness") or "") == "wiki":
                nid_guess = eid[len("kb-wiki-"):]
                scoped_id = kb_wiki._wiki_mirror_id(proj, nid_guess)
                if scoped_id != eid and store.get_entry(scoped_id) and e["status"] != "archived":
                    if not dry_run:
                        store.delete_entry(eid, actor=actor, harness="lint")
                    cleaned_legacy_wiki += 1

    for g in lint_res.get("coveredGaps") or []:
        q_txt = str(g.get("query") or "").strip()
        if not q_txt:
            continue
        if not dry_run:
            try:
                store.resolve_gap(
                    proj,
                    q_txt,
                    status="auto_resolved",
                    reason="已有知识卡覆盖",
                    actor=actor,
                    harness="lint",
                )
            except Exception:
                pass
        auto_resolved_gaps += 1

    active_non_ep = [
        e for e in store.list_entries(project_key=proj, status="active", limit=600)
        if e["id"] not in archived_ids and e.get("category") != "episode" and str(e.get("sourceHarness") or "") != "wiki"
    ]
    curated_active = len(active_non_ep)
    eff_max_episodes = min(max_episodes, max(9, curated_active)) if adaptive_snr else max_episodes

    episodes = [
        e for e in store.list_entries(project_key=proj, category="episode", status="active", limit=600)
        if not e["pinned"] and e["id"] not in archived_ids
    ]
    if len(episodes) > eff_max_episodes:
        # Preserve hitCount > 0 and newer episodes; archive oldest zero-hit episodes first
        episodes.sort(key=lambda r: (1 if int(r.get("hitCount") or 0) > 0 else 0, str(r.get("updatedAt") or "")))
        for e in episodes[: len(episodes) - eff_max_episodes]:
            if not dry_run:
                store.upsert_entry(
                    {**e, "status": "archived"},
                    actor=actor,
                    harness="lint",
                    reason="episode_retention",
                    refresh_index=False,
                )
            archived_episodes += 1

    if not dry_run and (reclassified or archived_exact_dups or archived_dup_compactions or normalized_summaries or archived_junk or archived_episodes or cleaned_legacy_wiki):
        store.refresh_index(proj)
    return {
        "reclassifiedEpisodes": reclassified,
        "archivedExactDups": archived_exact_dups,
        "archivedDupCompactions": archived_dup_compactions,
        "normalizedSummaries": normalized_summaries,
        "archivedJunk": archived_junk,
        "archivedEpisodes": archived_episodes,
        "cleanedLegacyWiki": cleaned_legacy_wiki,
        "autoResolvedGaps": auto_resolved_gaps,
    }


def trim_episodes_for_snr(
    store: KbStore,
    project_key: str,
    *,
    actor: str = "operator",
    max_episodes: int = 40,
) -> dict[str, Any]:
    """Snapshot and archive oldest zero-hit episodes so active episodes stay balanced with curated cards."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    snap_id = store.create_snapshot(proj, f"trim-{uuid.uuid4().hex[:8]}")
    curated_active = len([
        e for e in store.list_entries(project_key=proj, status="active", limit=600)
        if e.get("category") != "episode" and str(e.get("sourceHarness") or "") != "wiki"
    ])
    eff_cap = min(max_episodes, max(9, curated_active))
    episodes = [
        e for e in store.list_entries(project_key=proj, category="episode", status="active", limit=600)
        if not e.get("pinned")
    ]
    episodes.sort(key=lambda r: (1 if int(r.get("hitCount") or 0) > 0 else 0, str(r.get("updatedAt") or "")))
    to_archive = episodes[: max(0, len(episodes) - eff_cap)]
    for e in to_archive:
        store.upsert_entry(
            {**e, "status": "archived"},
            actor=actor,
            harness="cockpit",
            reason="episode_retention",
            refresh_index=False,
        )
    if to_archive:
        store.refresh_index(proj)
    kept = len(episodes) - len(to_archive)
    denom = curated_active + kept
    snr_after = 1.0 if denom == 0 else round(curated_active / float(denom), 3)
    store.log_event(
        proj,
        "trim_episodes",
        actor=actor,
        harness="cockpit",
        detail={"archived": len(to_archive), "kept": kept, "curatedActive": curated_active, "snrAfter": snr_after},
    )
    return {
        "ok": True,
        "projectKey": proj,
        "archivedEpisodes": len(to_archive),
        "keptEpisodes": kept,
        "curatedActive": curated_active,
        "snrAfter": snr_after,
        "snapshotId": snap_id,
    }


def merge_entries(store: KbStore, project_key: str, src_id: str, into_id: str, actor: str = "operator") -> dict[str, Any]:
    """Merge src_id into into_id with bi-temporal invalidation (never deletes src)."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    src = store.get_entry(src_id)
    into = store.get_entry(into_id)
    if not src or not into:
        raise ValueError("合并条目不存在")
    if src["id"] == into["id"]:
        raise ValueError("不能将条目合并到自身")
    if src["projectKey"] != proj or into["projectKey"] != proj or src["scope"] != into["scope"]:
        raise ValueError("禁止跨项目或跨作用域合并条目")
    if (src["pinned"] or into["pinned"]) and actor not in ("operator", "cockpit"):
        raise PermissionError("Pin 锁定条目仅管理员可合并")

    merged_ev = list(dict.fromkeys((into.get("evidence") or []) + (src.get("evidence") or []) + [f"merged:{src['id']}"]))[:20]
    merged_tags = [t for t in dict.fromkeys((into.get("tags") or []) + (src.get("tags") or [])) if t != "possible-dup"][:20]
    merged_refs = list(dict.fromkeys((into.get("fileRefs") or []) + (src.get("fileRefs") or [])))[:20]
    now = _now_iso()

    updated_into = store.upsert_entry(
        {
            **into,
            "evidence": merged_ev,
            "tags": merged_tags,
            "fileRefs": merged_refs,
            "confidence": min(0.99, max(float(into.get("confidence", 0.75)), float(src.get("confidence", 0.75))) + 0.04),
            "verifiedAt": now,
        },
        actor=actor,
        harness="merge",
        reason="merge_into",
        allow_pinned_override=True,
    )
    updated_src = store.upsert_entry(
        {
            **src,
            "status": "stale",
            "freshness": "deprecated",
            "supersededBy": into["id"],
            "validTo": now,
            "staleReason": f"已合并至 {into['id']}",
        },
        actor=actor,
        harness="merge",
        reason="merge_superseded",
        allow_pinned_override=True,
    )
    origin = "manual" if actor in ("operator", "cockpit") else "llm"
    store.add_link(proj, into["id"], src["id"], "supersedes", weight=1.0, origin=origin)
    store.invalidate_link(proj, src_id=src["id"], dst_id=into["id"], rel="possible_dup")
    return {"ok": True, "into": updated_into, "src": updated_src}


def _next_run_str(cfg: dict[str, Any]) -> str:
    if not cfg.get("scheduleEnabled", True):
        return "已关闭"
    t = str(cfg.get("scheduleTime") or "03:30")
    return f"每日 {t}"


def health(
    store: KbStore,
    engine: KbEngine,
    project_key: str,
    repo_root: str,
    cfg: dict[str, Any],
    scheduler_status: dict[str, Any] | None = None,
    *,
    has_llm: bool = False,
) -> dict[str, Any]:
    """Compute 0-100 health score, grade, counts, lint issues & actionable inbox."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    from . import gateway_turbo
    return gateway_turbo.GLOBAL_CACHE.get_or_compute(
        "kb",
        ("kb_health", id(store), proj, bool(has_llm)),
        lambda: _health_uncached(store, engine, proj, repo_root, cfg, scheduler_status, has_llm=has_llm),
        ttl=15.0,
        swr=25.0,
    )


def _health_uncached(
    store: KbStore,
    engine: KbEngine,
    proj: str,
    repo_root: str,
    cfg: dict[str, Any],
    scheduler_status: dict[str, Any] | None = None,
    *,
    has_llm: bool = False,
) -> dict[str, Any]:
    counts = store.count_entries_by_status(proj)
    entries = store.list_entries(project_key=proj, exclude_statuses=("archived",), limit=1000)

    denom = counts["curatedActive"] + counts["episode"]
    snr = 1.0 if denom == 0 else round(counts["curatedActive"] / float(denom), 3)

    issues = lint(store, engine, proj, repo_root)
    runs = store.list_curate_runs(project_key="" if proj == GLOBAL_PROJECT else proj, limit=1)
    last_run = (runs[0].get("finishedAt") or runs[0].get("startedAt") or "") if runs else ""
    last_age_hours = (time.time() - _parse_ts(last_run)) / 3600.0 if last_run else 999.0

    score = 100
    breakdown: list[dict[str, Any]] = []

    def deduct(label: str, pts: int, cnt: int) -> None:
        nonlocal score
        if pts > 0 and cnt > 0:
            score -= pts
            breakdown.append({"label": label, "deduct": pts, "count": cnt})

    deduct("过时待核验", min(25, len(issues["stale"]) * 3), len(issues["stale"]))
    deduct("滞留候选卡", min(12, len(issues["stalled"]) * 2), len(issues["stalled"]))
    deduct("标题近似重复", min(15, len(issues["duplicates"]) * 4), len(issues["duplicates"]))
    deduct("完全重复条目", min(25, len(issues["exactDuplicates"]) * 3), len(issues["exactDuplicates"]))
    deduct("重复压缩归档", min(20, len(issues["dupCompactionRuns"]) * 2), len(issues["dupCompactionRuns"]))
    deduct("格式损坏/重复摘要", min(15, len(issues["badSummaries"]) * 2), len(issues["badSummaries"]))
    deduct("低质垃圾条目", min(20, len(issues["junk"]) * 2), len(issues["junk"]))
    deduct("Wiki正文/架构图污染", min(20, len(issues["wikiContamination"]) * 15), len(issues["wikiContamination"]))
    deduct("孤立无引用卡", min(8, len(issues["orphans"])), len(issues["orphans"]))
    recurring_gaps = [g for g in issues["gaps"] if int(g.get("count") or 0) >= 2]
    deduct("高频零命中缺口", min(8, len(recurring_gaps) * 2), len(recurring_gaps))
    snr_deduct = 0
    if counts["episode"] >= 10 and snr < 0.25:
        snr_deduct = 20
        deduct("信噪比过低 (SNR < 25%)", 20, counts["episode"])
    elif counts["episode"] >= 10 and snr < 0.50:
        snr_deduct = 10
        deduct("信噪比偏低 (SNR < 50%)", 10, counts["episode"])
    if last_age_hours > 48.0:
        deduct("超过48h未治理", 8, 1)
    score = max(0, min(100, score))
    grade = "A" if score >= 90 else ("B" if score >= 75 else ("C" if score >= 60 else "D"))

    inbox: list[dict[str, Any]] = []
    for w in issues["wikiContamination"]:
        inbox.append({"type": "wiki_contaminated", "id": w["id"], "title": w["title"], "reason": w["reason"], "ts": ""})
    if snr_deduct > 0:
        target_ep = max(9, counts["curatedActive"])
        inbox.append({
            "type": "low_snr",
            "id": "",
            "title": f"活跃流水偏多（{counts['episode']} 条流水 vs {counts['curatedActive']} 条核心卡，信噪比 {int(round(snr * 100))}%）",
            "reason": f"流水占比过高导致信噪比低于 50%（扣 {snr_deduct} 分），可一键将最早零命中流水移入归档（自动快照可回滚）",
            "ts": "",
            "excessCount": max(1, counts["episode"] - target_ep),
        })
    for d in issues["exactDuplicates"][:10]:
        inbox.append({"type": "duplicate", "id": d["id"], "otherId": d["intoId"], "title": d["title"], "reason": d["reason"], "ts": ""})
    for s in issues["stale"]:
        inbox.append({"type": "stale", "id": s["id"], "title": s["title"], "reason": s["reason"], "ts": s.get("ts") or ""})
    for d in issues["duplicates"]:
        inbox.append({
            "type": "duplicate",
            "id": d["id"],
            "otherId": d["otherId"],
            "title": f"{d['title']} ↔ {d['otherTitle']}",
            "reason": d["reason"],
            "ts": "",
        })
    for e in entries:
        if e["status"] == "candidate":
            inbox.append({"type": "candidate", "id": e["id"], "title": e["title"], "reason": e.get("summary") or "待审核候选卡", "ts": e.get("updatedAt") or ""})
    for j in issues["junk"][:15]:
        inbox.append({"type": "junk", "id": j["id"], "title": j["title"], "reason": j["reason"], "ts": ""})
    for g in issues["gaps"]:
        cnt = int(g.get("count") or 0)
        reason = f"近14天零命中检索 {cnt} 次（高频缺口）" if cnt >= 2 else "近14天零命中检索 1 次（偶发，可补卡或忽略）"
        inbox.append({"type": "gap", "title": g["query"], "reason": reason, "ts": g.get("lastAt") or "", "count": cnt})

    return {
        "ok": True,
        "projectKey": proj,
        "score": score,
        "grade": grade,
        "snr": snr,
        "scoreBreakdown": breakdown,
        "counts": counts,
        "issues": issues,
        "inbox": inbox[:40],
        "lastRun": last_run or "从未",
        "nextRun": _next_run_str(cfg),
        "mode": "llm" if (has_llm and cfg.get("llmMode") != "structural") else "structural",
    }


def _git_evidence_for_entry(repo_root: str, git_head: str, refs: list[str]) -> tuple[str, str]:
    if not repo_root or not git_head or not refs or not (Path(repo_root) / ".git").exists():
        return "", ""
    rel_refs = [r for r in refs if not re.match(r"^[A-Za-z]:[/\\]|^/", r)][:8]
    if not rel_refs:
        return "", ""
    log_txt = ""
    diff_txt = ""
    try:
        p1 = subprocess.run(
            ["git", "-C", repo_root, "log", "--oneline", "-n", "10", f"{git_head}..HEAD", "--", *rel_refs],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if p1.returncode == 0:
            log_txt = "\n".join(p1.stdout.splitlines()[:10])
        p2 = subprocess.run(
            ["git", "-C", repo_root, "diff", git_head, "HEAD", "--", *rel_refs],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
            creationflags=_CREATE_NO_WINDOW,
        )
        if p2.returncode == 0:
            diff_txt = p2.stdout[:3000]
    except Exception:
        pass
    return log_txt, diff_txt


def _current_git_head(repo_root: str) -> str:
    if not repo_root or not (Path(repo_root) / ".git").exists():
        return ""
    try:
        p = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "--short", "HEAD"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


_EXCLUDE_PROBE_PREFIXES = (
    "frontend/dist/",
    "dist/",
    "build/",
    "target/",
    "docs/archive/",
    "docs/evidence/",
    "tools/reports/",
    "var/",
    "logs/",
    "backups/",
    "node_modules/",
)


def probe_repo_for_gap(repo_root: str, query: str) -> dict[str, Any]:
    """Read-only probe of tracked repo files and code lines matching a gap query."""
    q = str(query or "").strip()
    if not q or not repo_root or not (Path(repo_root) / ".git").exists():
        return {"matchedFiles": [], "snippets": [], "hitCount": 0}
    q_low = q.lower()
    matched_files: list[str] = []
    snippets: list[str] = []
    try:
        p1 = subprocess.run(
            ["git", "-C", repo_root, "ls-files"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=2.5, creationflags=_CREATE_NO_WINDOW,
        )
        if p1.returncode == 0:
            for ln in p1.stdout.splitlines():
                rel = ln.strip().replace("\\", "/")
                if not rel or "/src/main/resources/static/" in ("/" + rel) or any(rel.startswith(px) for px in _EXCLUDE_PROBE_PREFIXES):
                    continue
                if q_low in rel.lower():
                    matched_files.append(rel)
                    if len(matched_files) >= 8:
                        break
    except Exception:
        pass

    try:
        p2 = subprocess.run(
            [
                "git", "-C", repo_root, "grep", "-n", "-i", "-F", "--max-count=2", "--", q,
                ":(exclude)frontend/dist",
                ":(exclude)**/src/main/resources/static",
                ":(exclude)docs/archive",
                ":(exclude)docs/evidence",
                ":(exclude)tools/reports",
                ":(exclude)var",
                ":(exclude)logs",
                ":(exclude)backups",
            ],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=2.5, creationflags=_CREATE_NO_WINDOW,
        )
        if p2.returncode == 0:
            total_chars = 0
            for ln in p2.stdout.splitlines():
                line = ln.strip()
                if not line:
                    continue
                fpath = line.split(":", 1)[0].replace("\\", "/")
                if fpath and fpath not in matched_files and len(matched_files) < 8:
                    matched_files.append(fpath)
                clipped = line[:180]
                if total_chars + len(clipped) > 2400:
                    break
                snippets.append(clipped)
                total_chars += len(clipped)
                if len(snippets) >= 12:
                    break
    except Exception:
        pass

    return {
        "matchedFiles": matched_files[:8],
        "snippets": snippets[:12],
        "hitCount": len(matched_files) + len(snippets),
    }


def draft_card_from_gap(mgr: Any, project_key: str, query: str) -> dict[str, Any]:
    """Check coverage, probe repo evidence, and draft a KB card (or mark irrelevant) for a gap query."""
    store, engine, cfg = mgr._ensure_engine()
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    q = str(query or "").strip()[:200]
    if not q:
        raise ValueError("缺口关键词不能为空")

    # 1. Already covered in KB?
    existing = engine.search(proj, q, include_global=True, limit=3).get("items") or []
    if existing:
        return {
            "ok": True,
            "alreadyCovered": True,
            "relevant": False,
            "existing": existing,
            "reason": "知识库已有相关条目覆盖该关键词",
            "evidenceCount": 0,
        }

    is_noise, noise_reason = kb_quality.is_gap_noise_query(q)
    repo_root = mgr._resolve_project_root(proj)
    probe = probe_repo_for_gap(repo_root, q)
    if is_noise and probe["hitCount"] == 0:
        return {
            "ok": True,
            "relevant": False,
            "mode": "structural",
            "reason": f"{noise_reason}，且代码仓库无直接关联",
            "evidenceCount": 0,
        }

    provider = mgr._resolve_llm_provider(cfg)
    if provider:
        messages = [
            {
                "role": "system",
                "content": (
                    "You evaluate a zero-hit Knowledge Base search query against repository code evidence. "
                    "If the query is conversational noise, an unrelated external tool, or has no meaningful repository evidence, "
                    'return {"relevant":false,"reason":"..."}. Otherwise draft a concise engineering KB card in Chinese. '
                    'Output STRICT JSON ONLY: {"relevant":true|false,"reason":"...","category":"architecture_rule|pitfall_fix|backtest_workflow|hotspot|user_habit","title":"<=80 chars","summary":"<=160 chars one line","body":"<=1000 chars Markdown","fileRefs":[...],"tags":[...]}'
                ),
            },
            {
                "role": "user",
                "content": json.dumps({"project": proj, "query": q, "matchedFiles": probe["matchedFiles"], "snippets": probe["snippets"]}, ensure_ascii=False),
            },
        ]
        try:
            res = openai_api.stream_chat_completion(provider, messages, temperature=0.1, max_tokens=900, stream=False, timeout_sec=40)
            parsed = _extract_json_object(str(res.get("content") or ""))
            if parsed is not None:
                if not parsed.get("relevant"):
                    return {
                        "ok": True,
                        "relevant": False,
                        "mode": "llm",
                        "reason": str(parsed.get("reason") or "与当前项目关联度低，建议忽略")[:200],
                        "evidenceCount": probe["hitCount"],
                    }
                clean = sanitize_entry_payload({
                    "projectKey": proj,
                    "category": parsed.get("category") or "architecture_rule",
                    "title": parsed.get("title") or q,
                    "summary": parsed.get("summary") or "",
                    "body": parsed.get("body") or "",
                    "fileRefs": list(dict.fromkeys(list(parsed.get("fileRefs") or []) + probe["matchedFiles"]))[:8],
                    "tags": list(dict.fromkeys(list(parsed.get("tags") or []) + ["from-gap"]))[:10],
                })
                return {
                    "ok": True,
                    "relevant": True,
                    "mode": "llm",
                    "draft": clean,
                    "evidenceCount": probe["hitCount"],
                }
        except Exception:
            pass

    if probe["hitCount"] > 0:
        files_txt = ", ".join(probe["matchedFiles"][:4])
        body_lines = [f"围绕 `{q}` 的仓库检索线索：", ""]
        if probe["matchedFiles"]:
            body_lines.append("### 关联文件")
            for fp in probe["matchedFiles"][:8]:
                body_lines.append(f"- `{fp}`")
            body_lines.append("")
        if probe["snippets"]:
            body_lines.append("### 命中代码片段")
            for sn in probe["snippets"][:8]:
                body_lines.append(f"- `{sn}`")
        clean = sanitize_entry_payload({
            "projectKey": proj,
            "category": "architecture_rule",
            "title": f"{q} 模块与实现定位",
            "summary": f"涉及 {files_txt} 等文件（由仓库代码检索自动起草）",
            "body": "\n".join(body_lines)[:1600],
            "fileRefs": probe["matchedFiles"][:6],
            "tags": ["from-gap"],
        })
        return {
            "ok": True,
            "relevant": True,
            "mode": "structural",
            "draft": clean,
            "evidenceCount": probe["hitCount"],
        }

    return {
        "ok": True,
        "relevant": False,
        "mode": "structural",
        "reason": "当前代码仓库中未检索到与该关键词直接相关的文件或代码片段，建议忽略此缺口",
        "evidenceCount": 0,
    }


def distill_episodes(
    mgr: Any,
    project_key: str,
    *,
    dry_run: bool = False,
    actor: str = "kb-evolve",
    max_cards: int = 3,
) -> dict[str, Any]:
    """Cluster recurring active episodes into structured candidate knowledge cards with derived_from links."""
    store, _engine, cfg = mgr._ensure_engine()
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    episodes = [
        e for e in store.list_entries(project_key=proj, category="episode", exclude_statuses=("archived",), limit=300)
        if not e.get("pinned") and "distilled" not in (e.get("tags") or [])
    ]
    if len(episodes) < 3:
        return {"ok": True, "projectKey": proj, "distilled": 0, "createdIds": [], "clusters": 0}

    # Cluster by shared non-generic fileRef or title/summary token Jaccard >= 0.45
    used_ids: set[str] = set()
    clusters: list[tuple[str, list[dict[str, Any]]]] = []
    by_ref: dict[str, list[dict[str, Any]]] = {}
    for ep in episodes:
        for rf in (ep.get("fileRefs") or [])[:6]:
            norm_rf = str(rf).strip().replace("\\", "/")
            if norm_rf and not norm_rf.startswith(".allharness"):
                by_ref.setdefault(norm_rf, []).append(ep)
    for rf, grp in sorted(by_ref.items(), key=lambda kv: len(kv[1]), reverse=True):
        avail = [e for e in grp if e["id"] not in used_ids]
        if len(avail) >= 3:
            clusters.append((f"file:{rf}", avail[:8]))
            for e in avail[:8]:
                used_ids.add(e["id"])

    rem = [e for e in episodes if e["id"] not in used_ids]
    tok_map = {e["id"]: _tokens(f"{e.get('title', '')} {e.get('summary', '')}") for e in rem}
    for i, ea in enumerate(rem):
        if ea["id"] in used_ids:
            continue
        grp = [ea]
        for eb in rem[i + 1 :]:
            if eb["id"] in used_ids:
                continue
            if _jaccard(tok_map[ea["id"]], tok_map[eb["id"]]) >= 0.45:
                grp.append(eb)
        if len(grp) >= 3:
            clusters.append((f"topic:{ea.get('title', '')[:40]}", grp[:8]))
            for e in grp[:8]:
                used_ids.add(e["id"])

    if not clusters:
        return {"ok": True, "projectKey": proj, "distilled": 0, "createdIds": [], "clusters": 0}

    provider = None if dry_run else mgr._resolve_llm_provider(cfg)
    created_ids: list[str] = []
    cur_head = _current_git_head(mgr._resolve_project_root(proj))
    for label, grp in clusters[: max(1, int(max_cards or 3))]:
        if dry_run:
            created_ids.append(f"dry-distill-{len(created_ids) + 1}")
            continue
        all_refs = list(dict.fromkeys(r for e in grp for r in (e.get("fileRefs") or []) if str(r).strip()))[:8]
        all_actors = list(dict.fromkeys(str(e.get("sourceActor") or "").strip() for e in grp if str(e.get("sourceActor") or "").strip()))[:6]
        ep_ids = [e["id"] for e in grp]
        card_payload: dict[str, Any] | None = None
        if provider:
            msgs = [
                {
                    "role": "system",
                    "content": (
                        "Distill a cluster of recurring engineering episodes into ONE concise, reusable KB card in Chinese. "
                        'Output STRICT JSON ONLY: {"category":"pitfall_fix|architecture_rule|backtest_workflow","title":"<=80 chars","summary":"<=160 chars","body":"<=900 chars Markdown","tags":["..."]}'
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps({
                        "project": proj,
                        "cluster": label,
                        "fileRefs": all_refs,
                        "episodes": [{"id": e["id"], "title": e["title"], "summary": e["summary"], "body": str(e.get("body") or "")[:360]} for e in grp[:6]],
                    }, ensure_ascii=False),
                },
            ]
            try:
                res = openai_api.stream_chat_completion(provider, msgs, temperature=0.1, max_tokens=900, stream=False, timeout_sec=40)
                parsed = _extract_json_object(str(res.get("content") or ""))
                if parsed and parsed.get("title") and parsed.get("summary"):
                    card_payload = {
                        "category": parsed.get("category") if parsed.get("category") in ("pitfall_fix", "architecture_rule", "backtest_workflow") else "pitfall_fix",
                        "title": parsed["title"],
                        "summary": parsed["summary"],
                        "body": parsed.get("body") or parsed["summary"],
                        "tags": list(dict.fromkeys(list(parsed.get("tags") or []) + ["distilled", "auto-evolve"]))[:10],
                    }
            except Exception:
                card_payload = None

        if card_payload is None:
            topic = label.split(":", 1)[-1]
            bullets = "\n".join(f"- `{e['id']}`: {kb_quality.normalize_single_line(e.get('summary') or e.get('title'), 160)}" for e in grp[:6])
            card_payload = {
                "category": "pitfall_fix" if label.startswith("file:") else "architecture_rule",
                "title": f"共性经验沉淀: {topic[:70]}",
                "summary": f"从 {len(grp)} 条高频协作流水中提炼的共性规范与排障要点（涉及 {', '.join(all_refs[:3]) or proj}）",
                "body": f"围绕 `{topic}` 的 {len(grp)} 次协作/交接流水共性沉淀（参与者: {', '.join(all_actors) or 'agents'}）：\n\n{bullets}",
                "tags": ["distilled", "auto-evolve"],
            }

        clean = sanitize_entry_payload({
            **card_payload,
            "scope": "global" if proj == GLOBAL_PROJECT else "project",
            "projectKey": proj,
            "fileRefs": all_refs,
            "evidence": [f"episode:{eid}" for eid in ep_ids[:10]],
            "status": "candidate",
            "confidence": 0.76,
            "gitHead": cur_head,
        })
        saved = store.upsert_entry(clean, actor=actor, harness="evolve", reason="episode_distill")
        created_ids.append(saved["id"])
        for eid in ep_ids:
            store.add_link(proj, saved["id"], eid, "derived_from", weight=1.0, origin="auto")
            store.add_tag(eid, "distilled")

    return {"ok": True, "projectKey": proj, "distilled": len(created_ids), "createdIds": created_ids, "clusters": len(clusters)}


def heal_project(
    mgr: Any,
    project_key: str,
    *,
    dry_run: bool = False,
    trigger: str = "heal",
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Self-heal a project KB: snapshot -> drift audit -> lint/reclassify -> merge dups/stalled -> heal stale -> gap triage -> distill -> wiki -> links."""
    def step(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    store, engine, cfg = mgr._ensure_engine()
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    with _JOBS_LOCK:
        if not dry_run:
            if proj in _HEAL_ACTIVE:
                raise RuntimeError(f"项目 {proj} 正在执行自愈，请勿重复并发触发")
            _HEAL_ACTIVE.add(proj)

    try:
        repo_root = mgr._resolve_project_root(proj)
        run_id = f"heal-{uuid.uuid4().hex[:10]}"
        started_at = _now_iso()
        snap_id = "" if dry_run else store.create_snapshot(proj, run_id)

        if not dry_run and repo_root and proj != GLOBAL_PROJECT:
            step(10, "正在执行代码漂移与时效预检…")
            try:
                engine.audit_freshness(proj, repo_root)
            except Exception:
                pass

        step(18, "正在执行全面体检 (Lint) 与重复/垃圾清理…")
        lint_res = lint(store, engine, proj, repo_root)
        lint_stats = apply_lint(store, proj, lint_res, actor="kb-heal", dry_run=dry_run)

        step(32, "正在合并明显重复条目与处置滞留候选卡…")
        merged_dups = 0
        resolved_stalled = 0
        for dup in (lint_res.get("duplicates") or [])[:12]:
            ea = store.get_entry(dup["id"])
            eb = store.get_entry(dup["otherId"])
            if not ea or not eb or ea["status"] == "archived" or eb["status"] == "archived":
                continue
            if ea["pinned"] or eb["pinned"]:
                continue
            ta = kb_quality.normalize_single_line(ea["title"], 120).lower()
            tb = kb_quality.normalize_single_line(eb["title"], 120).lower()
            if ta == tb and ea["category"] == eb["category"]:
                keep, drop = (ea, eb) if (ea["hitCount"], ea["usefulCount"], ea["updatedAt"]) >= (eb["hitCount"], eb["usefulCount"], eb["updatedAt"]) else (eb, ea)
                if not dry_run:
                    try:
                        merge_entries(store, proj, drop["id"], keep["id"], actor="kb-heal")
                    except Exception:
                        continue
                merged_dups += 1

        now_ts = time.time()
        root_path = Path(repo_root) if repo_root else None
        for st_item in (lint_res.get("stalled") or [])[:15]:
            cand = store.get_entry(st_item["id"])
            if not cand or cand["status"] != "candidate" or cand["pinned"]:
                continue
            age_days = (now_ts - _parse_ts(cand.get("updatedAt") or "")) / 86400.0
            refs = [r for r in (cand.get("fileRefs") or []) if not re.match(r"^[A-Za-z]:[/\\]|^/", r)]
            refs_ok = bool(refs and root_path and root_path.exists() and all((root_path / r).exists() for r in refs[:4]))
            if int(cand.get("usefulCount") or 0) >= 1 or (refs_ok and float(cand.get("confidence") or 0.0) >= 0.82):
                if not dry_run:
                    store.upsert_entry({**cand, "status": "active", "freshness": "fresh", "verifiedAt": _now_iso()}, actor="kb-heal", harness="heal", reason="heal_promote_stalled")
                resolved_stalled += 1
            elif age_days > 21.0 and int(cand.get("hitCount") or 0) == 0 and float(cand.get("confidence") or 0.7) <= 0.65:
                if not dry_run:
                    store.upsert_entry({**cand, "status": "archived"}, actor="kb-heal", harness="heal", reason="heal_archive_stalled")
                resolved_stalled += 1

        step(46, "正在核验与修复疑似过时知识卡…")
        entries = store.list_entries(project_key=proj, exclude_categories=("episode",), exclude_statuses=("archived",), limit=400)
        stale_targets = [
            e for e in entries
            if e["status"] != "archived"
            and not e["pinned"]
            and not str(e.get("id") or "").startswith("kb-wiki-")
            and (e["status"] == "stale" or str(e.get("freshness") or "") in ("stale", "aging"))
        ][:8]

        provider = None if dry_run else mgr._resolve_llm_provider(cfg)
        cur_head = _current_git_head(repo_root)
        fixed = 0
        deprecated = 0
        needs_human = 0
        used_tokens = 0
        token_budget = int(cfg.get("maxTokensPerRun") or 16000)
        errors: list[str] = []

        if not dry_run and provider and stale_targets:
            for e in stale_targets:
                if used_tokens >= token_budget:
                    needs_human += 1
                    continue
                log_txt, diff_txt = _git_evidence_for_entry(repo_root, str(e.get("gitHead") or ""), e.get("fileRefs") or [])
                prompt_data = {
                    "card": {"id": e["id"], "category": e["category"], "title": e["title"], "summary": e["summary"], "body": e["body"][:1200], "fileRefs": e.get("fileRefs") or []},
                    "gitLog": log_txt,
                    "gitDiff": diff_txt,
                }
                messages = [
                    {
                        "role": "system",
                        "content": (
                            "You are auditing a possibly-stale Knowledge Base card against recent git changes. "
                            'Output STRICT JSON ONLY: {"verdict":"KEEP|UPDATE|DEPRECATE","summary":"...","body":"<=600 chars","reason":"..."}'
                        ),
                    },
                    {"role": "user", "content": json.dumps(prompt_data, ensure_ascii=False)},
                ]
                try:
                    res = openai_api.stream_chat_completion(provider, messages, temperature=0.1, max_tokens=900, stream=False, timeout_sec=45)
                    usage = res.get("usage") or {}
                    used_tokens += int(usage.get("total_tokens") or 0)
                    parsed = _extract_json_object(str(res.get("content") or ""))
                    if not parsed:
                        needs_human += 1
                        continue
                    verdict = str(parsed.get("verdict") or "").upper()
                    if verdict == "KEEP":
                        store.upsert_entry(
                            {**e, "status": "active", "freshness": "fresh", "verifiedAt": _now_iso(), "gitHead": cur_head or e.get("gitHead", ""), "staleReason": ""},
                            actor="kb-heal", harness="llm-heal", reason="heal_keep",
                        )
                        fixed += 1
                    elif verdict == "UPDATE":
                        clean = sanitize_entry_payload(parsed)
                        store.upsert_entry(
                            {
                                **e,
                                "status": "active",
                                "freshness": "fresh",
                                "verifiedAt": _now_iso(),
                                "gitHead": cur_head or e.get("gitHead", ""),
                                "staleReason": "",
                                "summary": clean.get("summary") or e["summary"],
                                "body": (clean.get("body") or e["body"])[:2400],
                                "evidence": list(dict.fromkeys((e.get("evidence") or []) + [f"heal:{run_id}"]))[:20],
                            },
                            actor="kb-heal", harness="llm-heal", reason="heal_update",
                        )
                        fixed += 1
                    elif verdict == "DEPRECATE":
                        store.upsert_entry(
                            {**e, "status": "stale", "freshness": "deprecated", "staleReason": str(parsed.get("reason") or "代码演进导致失效")[:160]},
                            actor="kb-heal", harness="llm-heal", reason="heal_deprecate",
                        )
                        deprecated += 1
                    else:
                        needs_human += 1
                except Exception as exc:
                    needs_human += 1
                    errors.append(f"card({e['id']}): {str(exc)[:80]}")
        else:
            for e in stale_targets:
                if e.get("category") == "hotspot" and repo_root and not dry_run:
                    r = engine.refresh_git_hotspots(proj, repo_root)
                    if r.get("updated"):
                        fixed += 1
                    else:
                        needs_human += 1
                else:
                    needs_human += 1

        step(55, "正在分诊并处理零命中缺口…")
        gaps_auto_resolved = int(lint_stats.get("autoResolvedGaps") or 0)
        gaps_dismissed = 0
        gaps_drafted = 0
        pending_gaps: list[dict[str, Any]] = []
        for g in (lint_res.get("gaps") or [])[:6]:
            q_txt = str(g.get("query") or "").strip()
            if not q_txt:
                continue
            probe = probe_repo_for_gap(repo_root, q_txt)
            is_noise, noise_reason = kb_quality.is_gap_noise_query(q_txt)
            if is_noise and probe["hitCount"] == 0:
                if not dry_run:
                    try:
                        store.resolve_gap(proj, q_txt, status="dismissed", reason=noise_reason, actor="kb-heal", harness="heal")
                    except Exception:
                        pass
                gaps_dismissed += 1
            else:
                pending_gaps.append({"query": q_txt, "count": int(g.get("count") or 1), "matchedFiles": probe["matchedFiles"], "snippets": probe["snippets"][:6], "hitCount": probe["hitCount"]})

        if pending_gaps and not dry_run and provider and used_tokens < token_budget:
            triage_msgs = [
                {
                    "role": "system",
                    "content": (
                        "You triage zero-hit Knowledge Base queries using repository code evidence. "
                        "For each query choose action: FILL (has clear repo evidence worth a reusable engineering card), "
                        "DISMISS (noise/unrelated/no repo evidence), or KEEP (uncertain). "
                        'Output STRICT JSON ONLY: {"items":[{"query":"...","action":"FILL|DISMISS|KEEP","reason":"...","category":"architecture_rule|pitfall_fix|backtest_workflow|hotspot","title":"<=80 chars","summary":"<=160 chars","body":"<=800 chars","fileRefs":[...]}]}'
                    ),
                },
                {"role": "user", "content": json.dumps({"project": proj, "gaps": pending_gaps}, ensure_ascii=False)},
            ]
            try:
                t_res = openai_api.stream_chat_completion(provider, triage_msgs, temperature=0.1, max_tokens=1400, stream=False, timeout_sec=50)
                t_usage = t_res.get("usage") or {}
                used_tokens += int(t_usage.get("total_tokens") or 0)
                t_parsed = _extract_json_object(str(t_res.get("content") or "")) or {}
                by_q = {kb_quality.normalize_gap_query(item["query"]): item for item in pending_gaps}
                for act_item in (t_parsed.get("items") or []):
                    if not isinstance(act_item, dict):
                        continue
                    q_raw = str(act_item.get("query") or "").strip()
                    orig = by_q.get(kb_quality.normalize_gap_query(q_raw))
                    if not orig:
                        continue
                    act = str(act_item.get("action") or "KEEP").upper()
                    if act == "FILL" and str(act_item.get("title") or "").strip() and str(act_item.get("summary") or "").strip():
                        clean_gap = sanitize_entry_payload({
                            "projectKey": proj,
                            "category": act_item.get("category") or "architecture_rule",
                            "title": act_item.get("title"),
                            "summary": act_item.get("summary"),
                            "body": act_item.get("body") or act_item.get("summary"),
                            "fileRefs": list(dict.fromkeys(list(act_item.get("fileRefs") or []) + orig["matchedFiles"]))[:8],
                            "tags": ["from-gap", "ai-heal"],
                            "status": "candidate",
                            "gitHead": cur_head,
                        })
                        saved = store.upsert_entry(clean_gap, actor="kb-heal", harness="llm-heal", reason="heal_fill_gap")
                        store.resolve_gap(proj, orig["query"], status="filled", entry_id=saved["id"], reason="自愈AI起草候选卡", actor="kb-heal", harness="llm-heal")
                        gaps_drafted += 1
                    elif act == "DISMISS":
                        store.resolve_gap(proj, orig["query"], status="dismissed", reason=str(act_item.get("reason") or "与项目无关或噪声查询")[:160], actor="kb-heal", harness="llm-heal")
                        gaps_dismissed += 1
            except Exception as exc:
                errors.append(f"gap_triage: {str(exc)[:80]}")
        elif pending_gaps:
            for orig in pending_gaps:
                if repo_root and (Path(repo_root) / ".git").exists() and orig["hitCount"] == 0 and orig["count"] <= 1:
                    if not dry_run:
                        try:
                            store.resolve_gap(proj, orig["query"], status="dismissed", reason="仓库无匹配证据的偶发查询", actor="kb-heal", harness="heal")
                        except Exception:
                            pass
                    gaps_dismissed += 1

        step(76, "正在提炼高频流水为结构化知识卡…")
        distill_res = distill_episodes(mgr, proj, dry_run=dry_run, actor="kb-heal", max_cards=2)
        distilled_cards = int(distill_res.get("distilled") or 0)

        step(84, "正在检查并增量刷新项目 Wiki 与动态架构图…")
        wiki_refreshed = 0
        wiki_reason = "无需刷新"
        if proj != GLOBAL_PROJECT:
            try:
                wiki = kb_wiki.WikiStore(store)
                tree = wiki.get_tree(proj, repo_root=repo_root)
                wh = tree.get("health") or {}
                need_wiki = bool(
                    tree.get("totalNotes", 0) > 0 and (
                        tree.get("needsRefresh")
                        or tree.get("drift")
                        or tree.get("kbDrift")
                        or tree.get("contaminatedNotes")
                        or tree.get("archDiagramStale")
                        or (wh.get("stale", 0) + wh.get("deprecated", 0)) > 0
                    )
                )
                if need_wiki:
                    if dry_run:
                        wiki_refreshed = max(1, int(tree.get("totalNotes") or 6))
                        wiki_reason = "预计刷新Wiki与架构图"
                    else:
                        syn = kb_wiki.synthesize_project_sync(
                            mgr,
                            proj,
                            mode=str(cfg.get("llmMode") or "auto"),
                            include_html=True,
                            incremental=True,
                            actor="kb-heal",
                        )
                        wiki_refreshed = int(syn.get("notesCount") or 0)
                        wiki_reason = f"已刷新{wiki_refreshed}篇"
            except Exception as exc:
                wiki_refreshed = 0
                wiki_reason = f"刷新失败:{str(exc)[:60]}"
                errors.append(f"wiki: {str(exc)[:100]}")

        step(90, "正在重建知识关系图谱边…")
        links_count = 0 if dry_run else rebuild_links(store, proj)

        cleaned_dups = lint_stats["archivedExactDups"] + lint_stats["archivedDupCompactions"] + merged_dups
        gaps_resolved = gaps_auto_resolved + gaps_dismissed + gaps_drafted
        diff_summary = (
            f"{'[预览] ' if dry_run else ''}自愈: 去重 {cleaned_dups} · 归档垃圾 {lint_stats['archivedJunk']} · "
            f"精简流水 {lint_stats['archivedEpisodes']} · 提炼 {distilled_cards} · 修复过时 {fixed} · "
            f"处置缺口 {gaps_resolved} · Wiki刷新 {wiki_refreshed}({wiki_reason})"
        )
        run_record = {
            "runId": run_id,
            "projectKey": proj,
            "trigger": trigger,
            "mode": "llm" if provider else "structural",
            "model": str(provider.get("model") or provider.get("name") or "") if provider else "structural-local",
            "status": "dry_run" if dry_run else ("completed_with_warnings" if errors else "completed"),
            "stats": {
                "fixed": fixed,
                "deprecated": deprecated,
                "needsHuman": needs_human,
                "mergedDups": merged_dups,
                "resolvedStalled": resolved_stalled,
                "distilledCards": distilled_cards,
                "wikiRefreshed": wiki_refreshed,
                "links": links_count,
                "gapsResolved": gaps_resolved,
                "gapsDismissed": gaps_dismissed,
                "gapsDrafted": gaps_drafted,
                **lint_stats,
            },
            "diffSummary": diff_summary,
            "snapshotId": snap_id,
            "tokenUsage": {"total_tokens": used_tokens} if used_tokens else {},
            "error": "; ".join(errors)[:240],
            "startedAt": started_at,
            "finishedAt": _now_iso(),
        }
        if not dry_run:
            store.record_curate_run(run_record)
        step(100, diff_summary)
        return {"ok": True, "run": run_record}
    finally:
        if not dry_run:
            with _JOBS_LOCK:
                _HEAL_ACTIVE.discard(proj)


def start_heal_job(mgr: Any, project_key: str, *, dry_run: bool = False) -> dict[str, Any]:
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    with _JOBS_LOCK:
        if len(_JOBS) > 100:
            done_ids = [k for k, v in _JOBS.items() if v.get("status") != "running"]
            for k in done_ids[:-40]:
                _JOBS.pop(k, None)
        for job in _JOBS.values():
            if job["projectKey"] == proj and job["status"] == "running":
                return dict(job)
        jid = f"healjob-{uuid.uuid4().hex[:10]}"
        job = {
            "id": jid,
            "projectKey": proj,
            "status": "running",
            "progress": 5,
            "message": "正在初始化自愈任务…",
            "result": None,
            "error": "",
            "startedAt": _now_iso(),
        }
        _JOBS[jid] = job

    def _run() -> None:
        def cb(pct: int, msg: str) -> None:
            with _JOBS_LOCK:
                if jid in _JOBS:
                    _JOBS[jid]["progress"] = pct
                    _JOBS[jid]["message"] = msg

        try:
            res = heal_project(mgr, proj, dry_run=dry_run, trigger="heal", progress_cb=cb)
            with _JOBS_LOCK:
                _JOBS[jid]["status"] = "completed"
                _JOBS[jid]["progress"] = 100
                _JOBS[jid]["result"] = res
                _JOBS[jid]["message"] = (res.get("run") or {}).get("diffSummary") or "自愈完成"
        except Exception as exc:
            with _JOBS_LOCK:
                _JOBS[jid]["status"] = "failed"
                _JOBS[jid]["error"] = str(exc)
                _JOBS[jid]["message"] = f"自愈失败: {exc}"

    threading.Thread(target=_run, daemon=True, name=f"kb-heal-{proj[:16]}").start()
    return dict(job)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        j = _JOBS.get(str(job_id or "").strip())
        return dict(j) if j else None


_VALID_LINK_RELS = frozenset({"related", "shares_file", "supersedes", "depends_on", "contradicts", "fixes", "derived_from"})
_OPERATOR_ONLY_GOVERN_ACTIONS = frozenset({"heal", "curate", "move_scope", "prune_ghost_projects", "rollback"})
_SUPERVISED_READ_ACTIONS = frozenset({"inbox", "lint", "gap_draft", "snapshots"})


def govern_project(
    mgr: Any,
    project_key: str,
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    actor: str = "agent",
    harness: str = "agent",
    is_operator: bool = False,
) -> dict[str, Any]:
    """Unified, policy-enforced autonomous KB governance entrypoint for Agents & Operators."""
    store, engine, cfg = mgr._ensure_engine()
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    act = str(action or "inbox").strip().lower()
    data = dict(payload or {})
    autonomy_mode = str(cfg.get("autonomyMode") or "semi_auto")
    repo_root = mgr._resolve_project_root(proj)

    if not is_operator:
        if act in _OPERATOR_ONLY_GOVERN_ACTIONS:
            raise PermissionError(f"自治操作 {act} 仅限本机 operator 权限执行")
        if autonomy_mode == "supervised" and act not in _SUPERVISED_READ_ACTIONS:
            raise PermissionError(f"当前知识库处于 supervised（人工监督）模式，仅允许只读巡检操作，禁止自动变更 ({act})")
        if autonomy_mode == "supervised" and act == "lint":
            data["dryRun"] = True
            data["apply"] = False

    if act == "inbox":
        hl = health(store, engine, proj, repo_root, cfg, mgr.scheduler.status(cfg), has_llm=mgr._resolve_llm_provider(cfg) is not None)
        ep_cnt = int((hl.get("counts") or {}).get("episode") or 0)
        return {
            "ok": True,
            "action": "inbox",
            "projectKey": proj,
            "autonomyMode": autonomy_mode,
            "score": hl["score"],
            "grade": hl["grade"],
            "snr": hl["snr"],
            "counts": hl["counts"],
            "distillableEpisodes": ep_cnt >= 3,
            "inbox": hl["inbox"],
            "issues": hl["issues"],
        }

    if act == "snapshots":
        return {"ok": True, "action": "snapshots", "projectKey": proj, "snapshots": store.list_snapshots(proj, limit=20)}

    if act == "rollback":
        snap_id = str(data.get("snapshotId") or "").strip()
        if not snap_id:
            raise ValueError("缺少 snapshotId")
        return {"action": "rollback", **store.rollback_snapshot(proj, snap_id, actor=actor)}

    if act == "lint":
        lr = lint(store, engine, proj, repo_root)
        do_apply = bool(data.get("apply", False)) and not bool(data.get("dryRun", False))
        applied = None
        if do_apply:
            snap_id = store.create_snapshot(proj, f"gov-lint-{uuid.uuid4().hex[:8]}")
            applied = {"snapshotId": snap_id, **apply_lint(store, proj, lr, actor=actor)}
            rebuild_links(store, proj)
        return {"ok": True, "action": "lint", "projectKey": proj, "lint": lr, "applied": applied}

    if act == "trim_episodes":
        return {"action": "trim_episodes", **trim_episodes_for_snr(store, proj, actor=actor)}

    if act == "distill_episodes":
        return {"action": "distill_episodes", **distill_episodes(mgr, proj, dry_run=bool(data.get("dryRun", False)), actor=actor)}

    if act == "gap_draft":
        return {"action": "gap_draft", **draft_card_from_gap(mgr, proj, str(data.get("query") or ""))}

    if act == "gap_resolve":
        sub = str(data.get("resolveAction") or data.get("subAction") or "dismiss").strip().lower()
        q_str = str(data.get("query") or "").strip()
        if not q_str and not bool(data.get("all", False)):
            raise ValueError("缺少缺口 query 参数")
        queries = [str(g.get("query") or "") for g in store.query_gaps(proj, days=14, limit=50)] if bool(data.get("all", False)) else [q_str]
        res_list = []
        for qi in [x for x in queries if x]:
            if sub == "reopen":
                res_list.append({"query": qi, "reopened": store.reopen_gap(proj, qi, actor=actor)})
            else:
                st = "filled" if sub == "fill" else "dismissed"
                res_list.append(store.resolve_gap(proj, qi, status=st, entry_id=str(data.get("entryId") or ""), reason=str(data.get("reason") or ""), actor=actor, harness=harness))
        return {"ok": True, "action": "gap_resolve", "projectKey": proj, "count": len(res_list), "resolved": res_list}

    if act == "verify":
        eid = str(data.get("id") or "").strip()
        entry = store.get_entry(eid)
        if not entry or entry["projectKey"] != proj:
            raise ValueError(f"知识卡不存在或不属于 {proj}: {eid}")
        if entry["pinned"] and not is_operator:
            raise PermissionError("Pin 锁定条目仅管理员可变更")
        verdict = str(data.get("verdict") or "fresh").strip().lower()
        if verdict not in ("fresh", "update", "deprecate"):
            raise ValueError("verdict 必须是 fresh / update / deprecate")
        now = _now_iso()
        cur_head = _current_git_head(repo_root)
        patch = dict(entry)
        if verdict == "deprecate":
            patch.update({"status": "stale", "freshness": "deprecated", "staleReason": str(data.get("reason") or "Agent 核验已失效")[:160]})
        else:
            clean = sanitize_entry_payload(data)
            patch.update({
                "status": "active",
                "freshness": "fresh",
                "staleReason": "",
                "verifiedAt": now,
                "gitHead": cur_head or entry.get("gitHead", ""),
            })
            if verdict == "update":
                if clean.get("summary"):
                    patch["summary"] = clean["summary"]
                if clean.get("body"):
                    patch["body"] = clean["body"]
                if clean.get("fileRefs"):
                    patch["fileRefs"] = clean["fileRefs"]
        updated = store.upsert_entry(patch, actor=actor, harness=harness, reason="agent_verify", allow_pinned_override=is_operator)
        return {"ok": True, "action": "verify", "verdict": verdict, "item": updated}

    if act == "promote":
        eid = str(data.get("id") or "").strip()
        entry = store.get_entry(eid)
        if not entry or entry["projectKey"] != proj:
            raise ValueError(f"知识卡不存在或不属于 {proj}: {eid}")
        ok_q, q_reason = kb_quality.validate_card_quality(entry)
        if not ok_q:
            raise ValueError(f"知识卡质量校验未通过: {q_reason}")
        updated = store.upsert_entry(
            {**entry, "status": "active", "freshness": "fresh", "staleReason": "", "verifiedAt": _now_iso()},
            actor=actor, harness=harness, reason="agent_promote", allow_pinned_override=is_operator,
        )
        return {"ok": True, "action": "promote", "item": updated}

    if act == "archive":
        eid = str(data.get("id") or "").strip()
        entry = store.get_entry(eid)
        if not entry or entry["projectKey"] != proj:
            raise ValueError(f"知识卡不存在或不属于 {proj}: {eid}")
        if entry["pinned"] and not is_operator:
            raise PermissionError("Pin 锁定条目仅管理员可归档")
        snap_id = store.create_snapshot(proj, f"gov-arch-{uuid.uuid4().hex[:8]}")
        updated = store.upsert_entry(
            {**entry, "status": "archived", "staleReason": str(data.get("reason") or entry.get("staleReason") or "")[:160]},
            actor=actor, harness=harness, reason="agent_archive", allow_pinned_override=is_operator,
        )
        return {"ok": True, "action": "archive", "snapshotId": snap_id, "item": updated}

    if act == "merge":
        src_id = str(data.get("id") or "").strip()
        into_id = str(data.get("intoId") or "").strip()
        snap_id = store.create_snapshot(proj, f"gov-merge-{uuid.uuid4().hex[:8]}")
        res = merge_entries(store, proj, src_id, into_id, actor=actor if is_operator else "agent")
        return {"action": "merge", "snapshotId": snap_id, **res}

    if act == "link":
        src_id = str(data.get("id") or data.get("srcId") or "").strip()
        dst_id = str(data.get("intoId") or data.get("dstId") or "").strip()
        rel = str(data.get("rel") or "related").strip().lower()
        if rel not in _VALID_LINK_RELS:
            raise ValueError(f"不支持的关系类型: {rel}")
        if not src_id or not dst_id or src_id == dst_id:
            raise ValueError("link 需要两个不同的有效条目 ID")
        src_ent = store.get_entry(src_id)
        dst_ent = store.get_entry(dst_id)
        if not src_ent or not dst_ent:
            raise ValueError("关联条目不存在")
        if src_ent["projectKey"] != proj or dst_ent["projectKey"] != proj:
            raise PermissionError("禁止跨项目建立关联边")
        lk = store.add_link(proj, src_id, dst_id, rel, weight=float(data.get("weight") or 1.0), origin="agent" if not is_operator else "manual")
        store.log_event(proj, "agent_link", entry_id=src_id, actor=actor, harness=harness, detail={"dstId": dst_id, "rel": rel})
        return {"ok": True, "action": "link", "link": lk}

    if act == "unlink":
        src_id = str(data.get("id") or data.get("srcId") or "").strip()
        dst_id = str(data.get("intoId") or data.get("dstId") or "").strip()
        rel = str(data.get("rel") or "").strip().lower()
        removed = store.invalidate_link(proj, src_id=src_id, dst_id=dst_id, rel=rel)
        store.log_event(proj, "agent_unlink", entry_id=src_id, actor=actor, harness=harness, detail={"dstId": dst_id, "rel": rel, "removed": removed})
        return {"ok": True, "action": "unlink", "removed": removed}

    if act == "move_scope":
        eid = str(data.get("id") or "").strip()
        target_proj = norm_project_key(str(data.get("targetProject") or ""))
        if not eid or not target_proj:
            raise ValueError("move_scope 需要 id 与 targetProject")
        entry = store.get_entry(eid)
        if not entry or entry["projectKey"] != proj:
            raise ValueError(f"条目不存在或不属于 {proj}: {eid}")
        if target_proj == proj:
            return {"ok": True, "action": "move_scope", "item": entry, "unchanged": True}
        snap_id = store.create_snapshot(proj, f"gov-move-{uuid.uuid4().hex[:8]}")
        for lk in store.list_links(proj, entry_id=eid, include_invalid=False, limit=200):
            store.invalidate_link(proj, src_id=lk["srcId"], dst_id=lk["dstId"], rel=lk["rel"])
        moved = store.upsert_entry(
            {**entry, "projectKey": target_proj, "scope": "global" if target_proj == GLOBAL_PROJECT else "project"},
            actor=actor, harness=harness, reason="move_scope", allow_pinned_override=True,
        )
        store.refresh_index(proj)
        rebuild_links(store, target_proj)
        return {"ok": True, "action": "move_scope", "snapshotId": snap_id, "fromProject": proj, "toProject": target_proj, "item": moved}

    if act == "prune_ghost_projects":
        keep: set[str] = {GLOBAL_PROJECT}
        try:
            from . import project_ai_context
            for p in project_ai_context.list_active_projects(mgr.board, include_runtime=False, include_paths=False):
                k = norm_project_key(str(p.get("key") or ""))
                if k:
                    keep.add(k)
        except Exception:
            pass
        if getattr(mgr.board, "default_project", ""):
            dk = norm_project_key(str(mgr.board.default_project))
            if dk:
                keep.add(dk)
        return {"action": "prune_ghost_projects", **store.prune_ghost_projects(keep, dry_run=bool(data.get("dryRun", False)), actor=actor)}

    if act == "heal":
        return {"action": "heal", **heal_project(mgr, proj, dry_run=bool(data.get("dryRun", False)), trigger="govern-heal")}

    if act == "curate":
        return {"action": "curate", **mgr.curate_project(proj, trigger="govern-curate", dry_run=bool(data.get("dryRun", False)), actor=actor)}

    raise ValueError(f"不支持的自治治理动作: {act}")
