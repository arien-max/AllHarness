"""Hermes Agent 融合自进化内核：SQLite FTS5 跨会话召回、过程性技能自沉淀、有界动态重规划与异构单步分叉。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from . import env_compat
from .session_discovery import _redact_secrets

_LOG = logging.getLogger(__name__)
MAX_DYNAMIC_REPLANS = 1
_FTS_LOCK = threading.RLock()
_FTS_CACHE: dict[str, "CollabArchiveFTS"] = {}
_ZH_STOP = frozenset({"我们", "这个", "那个", "什么", "如何", "一下", "进行", "是否", "可以", "以及", "当时", "已经", "需要"})

_REPLAN_ASK_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\[(?:请求增派子任务|REQUEST_SUBTASK)\s+@(?P<target>[^\]\n]+)\]\s*[:：]\s*(?P<inst>.+)$",
    re.IGNORECASE,
)


def tokenize_for_fts(text: str) -> str:
    """中英双语 FTS5 分词：ASCII 词元原样保留 + 中文连续双字 2-gram（过滤停用词）。"""
    s = str(text or "").strip()
    if not s:
        return ""
    tokens: list[str] = []
    for t in re.findall(r"[A-Za-z0-9_./:-]{2,}", s):
        tokens.append(t.lower())
    for seg in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for i in range(len(seg) - 1):
                bg = seg[i : i + 2]
                if bg not in _ZH_STOP:
                    tokens.append(bg)
    return " ".join(tokens[:4096])


def _fts_db_path(board: Any) -> str:
    st = getattr(board, "storage", None)
    db_p = getattr(st, "db_path", None) or getattr(st, "path", None)
    if db_p:
        p = Path(str(db_p))
        parent = p.parent if p.suffix else p
        try:
            parent.mkdir(parents=True, exist_ok=True)
            return str(parent / "collab_archive_fts.sqlite")
        except OSError:
            pass
    root = getattr(board, "repo_root", None)
    if root and str(root) != ".":
        root_p = Path(str(root))
        legacy_cand = root_p / (getattr(env_compat, "LEGACY_CONFIG_DIR_NAME", ".flow" + "ops") + "_collab_fts.sqlite")
        cand = legacy_cand if legacy_cand.is_file() else (root_p / ".allharness_collab_fts.sqlite")
        if cand.parent.is_dir():
            return str(cand)
    _LOG.warning("CollabArchiveFTS 无法定位持久化库路径，降级为进程内 :memory: 索引")
    return ":memory:"


class CollabArchiveFTS:
    """基于 SQLite FTS5 的归档、历史结论与过程技能跨会话检索索引。"""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.db_path = str(db_path or ":memory:")
        self.degraded = self.db_path == ":memory:"
        self._lock = threading.RLock()
        self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False) if self.degraded else None
        with self._lock:
            conn, owned = self._open()
            try:
                if not self.degraded:
                    conn.execute("PRAGMA journal_mode=DELETE")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS collab_docs (
                        doc_id TEXT PRIMARY KEY,
                        room_id TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL,
                        pointer TEXT NOT NULL,
                        body TEXT NOT NULL,
                        tags TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_collab_docs_room_upd ON collab_docs(room_id, updated_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_collab_docs_updated ON collab_docs(updated_at DESC)")
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS collab_docs_fts USING fts5(
                        doc_id UNINDEXED,
                        room_id UNINDEXED,
                        kind UNINDEXED,
                        title,
                        search_tokens,
                        tags
                    )
                    """
                )
                conn.commit()
            finally:
                if owned:
                    conn.close()

    def _open(self) -> tuple[sqlite3.Connection, bool]:
        if self._mem_conn is not None:
            self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn, False
        c = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c, True

    def index_document(
        self,
        doc_id: str,
        *,
        room_id: str,
        kind: str,
        title: str,
        body: str,
        pointer: str = "",
        tags: str = "",
        updated_at: float | None = None,
    ) -> None:
        did = str(doc_id or "").strip()
        if not did or not str(body or "").strip():
            return
        clean_title = _redact_secrets(str(title or "")).strip()[:200]
        raw_clean = _redact_secrets(str(body or "")).strip()
        if len(raw_clean) > 12000:
            ptr_lbl = str(pointer or "原始产物")
            clean_body = raw_clean[:11850] + f"\n…[已截断：原文 {len(raw_clean)} 字，完整内容见 {ptr_lbl}]"
        else:
            clean_body = raw_clean
        clean_tags = str(tags or "").strip()[:240]
        tok_str = tokenize_for_fts(f"{clean_title}\n{clean_body}\n{clean_tags}")
        ts = time.time() if updated_at is None else float(updated_at)
        with self._lock:
            conn, owned = self._open()
            try:
                old_row = conn.execute("SELECT rowid FROM collab_docs WHERE doc_id=?", (did,)).fetchone()
                if old_row is not None:
                    conn.execute("DELETE FROM collab_docs_fts WHERE rowid=?", (old_row[0],))
                conn.execute(
                    """
                    INSERT INTO collab_docs (doc_id, room_id, kind, title, pointer, body, tags, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(doc_id) DO UPDATE SET
                        room_id=excluded.room_id, kind=excluded.kind, title=excluded.title,
                        pointer=excluded.pointer, body=excluded.body, tags=excluded.tags, updated_at=excluded.updated_at
                    """,
                    (did, str(room_id or ""), str(kind or "archive"), clean_title, str(pointer or ""), clean_body, clean_tags, ts),
                )
                new_rid = conn.execute("SELECT rowid FROM collab_docs WHERE doc_id=?", (did,)).fetchone()[0]
                try:
                    conn.execute(
                        "INSERT INTO collab_docs_fts (rowid, doc_id, room_id, kind, title, search_tokens, tags) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (new_rid, did, str(room_id or ""), str(kind or "archive"), clean_title, tok_str, clean_tags),
                    )
                except sqlite3.IntegrityError:
                    conn.execute("DELETE FROM collab_docs_fts WHERE doc_id=?", (did,))
                    conn.execute(
                        "INSERT INTO collab_docs_fts (rowid, doc_id, room_id, kind, title, search_tokens, tags) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (new_rid, did, str(room_id or ""), str(kind or "archive"), clean_title, tok_str, clean_tags),
                    )
                conn.commit()
            finally:
                if owned:
                    conn.close()

    def search(
        self,
        query: str,
        *,
        room_id: str = "",
        kind: str = "",
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        q_raw = str(query or "").strip()
        lim = max(1, min(20, int(limit or 6)))
        if not q_raw:
            return []
        q_toks = list(dict.fromkeys(t for t in tokenize_for_fts(q_raw).split() if t))[:24]
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        fts_error = False

        def _run_fts(expr: str, need: int) -> None:
            nonlocal fts_error
            if not expr or need <= 0:
                return
            clauses = ["collab_docs_fts MATCH ?"]
            params: list[Any] = [expr]
            if room_id:
                clauses.append("d.room_id = ?")
                params.append(room_id)
            if kind:
                clauses.append("d.kind = ?")
                params.append(kind)
            params.append(need)
            sql = (
                "SELECT d.doc_id, d.room_id, d.kind, d.title, d.pointer, d.body, d.tags, d.updated_at, "
                "bm25(collab_docs_fts) AS rank "
                "FROM collab_docs_fts f JOIN collab_docs d ON f.doc_id = d.doc_id "
                f"WHERE {' AND '.join(clauses)} ORDER BY rank ASC, d.updated_at DESC LIMIT ?"
            )
            try:
                for row in conn.execute(sql, params).fetchall():
                    did = row["doc_id"]
                    if did in seen_ids:
                        continue
                    seen_ids.add(did)
                    results.append({
                        "docId": did,
                        "roomId": row["room_id"],
                        "kind": row["kind"],
                        "title": row["title"],
                        "pointer": row["pointer"],
                        "snippet": str(row["body"] or "")[:600],
                        "tags": row["tags"],
                        "score": round(-float(row["rank"] or 0.0), 3),
                    })
            except sqlite3.OperationalError:
                fts_error = True

        with self._lock:
            conn, owned = self._open()
            try:
                if q_toks:
                    if len(q_toks) >= 2:
                        and_expr = " AND ".join(f'"{t.replace(chr(34), "")}"' for t in q_toks[:4])
                        _run_fts(and_expr, lim)
                    if len(results) < lim:
                        or_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in q_toks)
                        _run_fts(or_expr, lim)
                if not results and (fts_error or not q_toks or bool(room_id)):
                    like_kw = f"%{q_raw[:40]}%"
                    clauses2 = ["(title LIKE ? OR body LIKE ?)"]
                    params2: list[Any] = [like_kw, like_kw]
                    if room_id:
                        clauses2.append("room_id = ?")
                        params2.append(room_id)
                    if kind:
                        clauses2.append("kind = ?")
                        params2.append(kind)
                    params2.append(lim)
                    for row in conn.execute(
                        f"SELECT doc_id, room_id, kind, title, pointer, body, tags FROM collab_docs WHERE {' AND '.join(clauses2)} ORDER BY updated_at DESC LIMIT ?",
                        params2,
                    ).fetchall():
                        results.append({
                            "docId": row["doc_id"],
                            "roomId": row["room_id"],
                            "kind": row["kind"],
                            "title": row["title"],
                            "pointer": row["pointer"],
                            "snippet": str(row["body"] or "")[:600],
                            "tags": row["tags"],
                            "score": 0.1,
                        })
            finally:
                if owned:
                    conn.close()
        return results[:lim]

    def close(self) -> None:
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn = None


def get_archive_fts(board: Any) -> CollabArchiveFTS:
    path = _fts_db_path(board)
    key = f"{id(board)}:{path}" if path == ":memory:" else path
    with _FTS_LOCK:
        inst = _FTS_CACHE.get(key)
        if inst is None:
            inst = CollabArchiveFTS(path)
            _FTS_CACHE[key] = inst
        return inst


def index_compaction_archive(board: Any, room_id: str, archive_doc: dict[str, Any] | None, full_md: str) -> None:
    if not isinstance(archive_doc, dict) or not str(full_md or "").strip():
        return
    try:
        fts = get_archive_fts(board)
        arch_id = str(archive_doc.get("archiveId") or f"arch-{int(time.time())}")
        sec_ptrs = archive_doc.get("sectionPointers") or []
        if isinstance(sec_ptrs, list) and sec_ptrs:
            lines = full_md.splitlines()
            for idx, sp in enumerate(sec_ptrs[:24]):
                if not isinstance(sp, dict):
                    continue
                s_ln = max(1, int(sp.get("startLine") or 1))
                e_ln = max(s_ln, int(sp.get("endLine") or min(len(lines), s_ln + 80)))
                chunk = "\n".join(lines[s_ln - 1 : e_ln])
                if chunk.strip():
                    fts.index_document(
                        f"{arch_id}:sec:{idx}",
                        room_id=room_id,
                        kind="compaction_archive",
                        title=str(sp.get("title") or f"归档片段 #{idx + 1}"),
                        body=chunk,
                        pointer=str(sp.get("pointer") or f"archive:{arch_id}#L{s_ln}-L{e_ln}"),
                        tags="atc compaction archive",
                    )
        else:
            fts.index_document(
                arch_id,
                room_id=room_id,
                kind="compaction_archive",
                title=f"群聊无损归档 {arch_id}",
                body=full_md,
                pointer=f"archive:{arch_id}#L1-L{archive_doc.get('lineCount') or 1}",
                tags="atc compaction archive",
            )
    except Exception:
        pass


def index_completed_run(board: Any, run: dict[str, Any] | None) -> None:
    if not isinstance(run, dict) or not run.get("id"):
        return
    try:
        fts = get_archive_fts(board)
        rid = str(run["id"])
        room_id = str(run.get("roomId") or "")
        obj = str(run.get("objective") or "").strip()
        final = str(run.get("final") or "").strip()
        if not final:
            return
        ver_lines = [
            f"- {tid}: {'PASS' if v.get('ok') else 'FAIL'} ({v.get('command')})"
            for tid, v in (run.get("verifyResults") or {}).items()
            if isinstance(v, dict)
        ]
        body = f"目标：{obj}\n\n最终结论：\n{final[:8000]}"
        if ver_lines:
            body += "\n\n确定性验证：\n" + "\n".join(ver_lines)
        fts.index_document(
            f"run:{rid}",
            room_id=room_id,
            kind="run_conclusion",
            title=obj[:140] or f"协作任务 {rid[:8]}",
            body=body,
            pointer=f"run:{rid}",
            tags=f"run {run.get('phase') or ''}",
        )
    except Exception:
        pass


def archive_microcompacted_tool(
    board: Any,
    room_id: str,
    run_id: str,
    step_key: str,
    tool_name: str,
    raw_text: str,
) -> str:
    """在 Microcompact 折叠旧工具输出前，先将原文写入 FTS5 归档并返回真实可查 docId。"""
    body = str(raw_text or "").strip()
    if not body:
        return ""
    digest = hashlib.sha1(body.encode("utf-8", errors="ignore")).hexdigest()[:10]
    doc_id = f"tool:{run_id}:{step_key}:{digest}"
    try:
        get_archive_fts(board).index_document(
            doc_id,
            room_id=str(room_id or ""),
            kind="tool_archive",
            title=f"{step_key}/{tool_name}"[:140],
            body=body,
            pointer=f"run:{run_id}#step:{step_key}",
            tags=f"microcompact {tool_name}",
        )
        return doc_id
    except Exception:
        return ""


def execute_recall_archive_tool(board: Any, run: dict[str, Any], args: dict[str, Any]) -> tuple[str, bool, str]:
    """只读工具 `collab_recall_archive` 执行入口：跨会话按需检索无损归档、历史结论与过程技能。"""
    q = str((args or {}).get("query") or (args or {}).get("q") or "").strip()
    if not q:
        return "缺少检索词 query", True, "ArchiveFTS"
    scope = str((args or {}).get("scope") or "room").strip().lower()
    kind = str((args or {}).get("kind") or "").strip()
    lim = max(1, min(12, int((args or {}).get("limit") or 5)))
    room_id = "" if scope == "all" else str((run or {}).get("roomId") or "")
    fts = get_archive_fts(board)
    hits = fts.search(q, room_id=room_id, kind=kind, limit=lim)
    if not hits and room_id:
        hits = fts.search(q, room_id="", kind=kind, limit=lim)
    warn = "\n[注意：当前检索处于内存降级模式（index_db_unavailable），跨会话历史可能不完整]" if fts.degraded else ""
    if not hits:
        return f"未在跨会话归档索引中命中与「{q}」相关的记录。{warn}", False, "ArchiveFTS"
    blocks = []
    for i, h in enumerate(hits, 1):
        ptr = f" ({h['pointer']})" if h.get("pointer") else ""
        blocks.append(f"[{i}] [{h['kind']}] {h['title']}{ptr}\n{h['snippet']}")
    return "\n\n---\n\n".join(blocks) + warn, False, "ArchiveFTS"


# ── Hermes 过程性技能自沉淀与实战进化 ─────────────────────────────────────────


def _extract_keywords(text: str, limit: int = 8) -> list[str]:
    toks = re.findall(r"[A-Za-z0-9_.-]{3,28}|[\u4e00-\u9fff]{2,6}", str(text or ""))
    out: list[str] = []
    seen: set[str] = set()
    for t in toks:
        tl = t.lower()
        if tl not in seen:
            seen.add(tl)
            out.append(t)
        if len(out) >= limit:
            break
    return out


def _window_confidence(contributors: dict[str, str], succ: int, fail: int) -> float:
    if contributors:
        vals = list(contributors.values())[-20:]
        w_ok = sum(1 for v in vals if v == "ok")
        w_fail = sum(1 for v in vals if v != "ok")
        return round(max(0.1, min(0.99, (w_ok + 1) / (w_ok + w_fail + 2))), 3)
    return round(max(0.1, min(0.99, (succ + 1) / (succ + fail + 2))), 3)


def crystallize_procedural_skill(board: Any, store: Any, run: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hermes 技能自沉淀：仅在人工验收完成且存在真实纠偏/验证通过/故障自愈/分叉信号时提炼过程技能。"""
    if not isinstance(run, dict) or store is None:
        return None
    if run.get("status") != "completed":
        return None
    if run.get("skillCrystallized"):
        return None

    pivots = run.get("pivotEvents") or []
    verifies = run.get("verifyResults") or {}
    has_verify_pass = any(isinstance(v, dict) and v.get("ok") for v in verifies.values())
    tool_calls = run.get("toolCalls") or []
    has_err = any(isinstance(tc, dict) and tc.get("status") == "error" for tc in tool_calls)
    has_ok = any(isinstance(tc, dict) and tc.get("status") == "complete" for tc in tool_calls)
    has_error_recovery = has_err and has_ok
    if not (pivots or has_verify_pass or has_error_recovery or run.get("handoffEvents") or run.get("forkHistory")):
        return None

    from .collaboration_guard import classify_task_intent

    obj = str(run.get("objective") or "").strip()
    intent = classify_task_intent(obj)
    host_os = "windows" if os.name == "nt" else "posix"
    anti_patterns: list[str] = []
    for pv in pivots[:5]:
        if isinstance(pv, dict) and pv.get("reason"):
            anti_patterns.append(str(pv["reason"])[:180])
    for tc in tool_calls:
        if isinstance(tc, dict) and tc.get("status") == "error":
            t_nm = str(tc.get("tool") or "").strip()[:60]
            err_p = str(tc.get("resultPreview") or "").splitlines()[0].strip()[:120] if tc.get("resultPreview") else ""
            item = f"避免无效调用 {t_nm}: {err_p}" if err_p else f"避免无效调用 {t_nm}"
            if item not in anti_patterns:
                anti_patterns.append(item)
            if len(anti_patterns) >= 6:
                break

    proven_steps: list[str] = []
    for tc in tool_calls:
        if isinstance(tc, dict) and tc.get("status") == "complete":
            t_nm = str(tc.get("tool") or "").strip()[:60]
            if t_nm and t_nm not in proven_steps:
                proven_steps.append(t_nm)
            if len(proven_steps) >= 6:
                break
    verify_cmds = [str(v.get("command") or "") for v in verifies.values() if isinstance(v, dict) and v.get("ok") and v.get("command")]
    if not (anti_patterns or proven_steps or verify_cmds):
        return None

    kws = _extract_keywords(obj, limit=6)
    fp_src = f"{intent}:{host_os}:{'|'.join(sorted(k.lower() for k in kws[:4]))}"
    skill_id = "skill-" + hashlib.sha1(fp_src.encode("utf-8", errors="ignore")).hexdigest()[:12]
    existing = store.get("procedural_skill", skill_id)
    now = time.time()
    run_id = str(run.get("id") or "")
    if isinstance(existing, dict):
        contributors = dict(existing.get("contributorRuns") or {})
        already_counted = bool(run_id and run_id in contributors)
        succ = int(existing.get("successCount") or 1) + (0 if already_counted else 1)
        fail = int(existing.get("failCount") or 0)
        if run_id:
            contributors[run_id] = "ok"
            if len(contributors) > 24:
                for old_k in list(contributors.keys())[:-24]:
                    contributors.pop(old_k, None)
        merged_anti = list(dict.fromkeys((existing.get("antiPatterns") or []) + anti_patterns))[:8]
        merged_steps = list(dict.fromkeys((existing.get("provenSteps") or []) + proven_steps))[:8]
        skill_obj = dict(
            existing,
            antiPatterns=merged_anti,
            provenSteps=merged_steps,
            verifyCommand=(verify_cmds[0] if verify_cmds else existing.get("verifyCommand") or ""),
            triggers=list(dict.fromkeys((existing.get("triggers") or []) + kws))[:10],
            contributorRuns=contributors,
            successCount=succ,
            confidence=_window_confidence(contributors, succ, fail),
            sourceRunId=run_id,
            updatedAt=now,
        )
    else:
        contributors = {run_id: "ok"} if run_id else {}
        title = f"[{intent}/{host_os}] " + (obj[:48] if obj else "协作实战技能")
        skill_obj = {
            "id": skill_id,
            "title": title,
            "intent": intent,
            "hostOs": host_os,
            "triggers": kws,
            "antiPatterns": anti_patterns[:6],
            "provenSteps": proven_steps[:6],
            "verifyCommand": verify_cmds[0] if verify_cmds else "",
            "contributorRuns": contributors,
            "successCount": 1,
            "failCount": 0,
            "confidence": 0.67,
            "sourceRunId": run_id,
            "createdAt": now,
            "updatedAt": now,
        }

    saved = store.save("procedural_skill", skill_obj)
    run["skillCrystallized"] = skill_id
    try:
        body = (
            f"适用场景：{skill_obj['title']}\n"
            + ("避坑清单：\n" + "\n".join(f"- {x}" for x in skill_obj["antiPatterns"]) + "\n" if skill_obj["antiPatterns"] else "")
            + ("有效工具路径：" + ", ".join(skill_obj["provenSteps"]) if skill_obj["provenSteps"] else "")
        )
        get_archive_fts(board).index_document(
            skill_id,
            room_id=str(run.get("roomId") or ""),
            kind="procedural_skill",
            title=skill_obj["title"],
            body=body,
            pointer=f"skill:{skill_id}",
            tags=" ".join(skill_obj["triggers"]),
            updated_at=now,
        )
    except Exception:
        pass
    return saved


def update_skill_feedback(store: Any, run: dict[str, Any] | None, *, succeeded: bool) -> None:
    if store is None or not isinstance(run, dict):
        return
    run_id = str(run.get("id") or "")
    ids = run.get("recalledSkillIds") or []
    for sid in ids[:6]:
        sk = store.get("procedural_skill", str(sid))
        if not isinstance(sk, dict):
            continue
        contributors = dict(sk.get("contributorRuns") or {})
        if run_id and run_id in contributors:
            continue
        if run_id:
            contributors[run_id] = "ok" if succeeded else "fail"
            if len(contributors) > 24:
                for old_k in list(contributors.keys())[:-24]:
                    contributors.pop(old_k, None)
        succ = int(sk.get("successCount") or 0) + (1 if succeeded else 0)
        fail = int(sk.get("failCount") or 0) + (0 if succeeded else 1)
        sk["contributorRuns"] = contributors
        sk["successCount"] = succ
        sk["failCount"] = fail
        sk["confidence"] = _window_confidence(contributors, succ, fail)
        sk["updatedAt"] = time.time()
        store.save("procedural_skill", sk)


def recall_procedural_skills(
    board: Any,
    store: Any,
    objective: str,
    intent: str,
    *,
    limit: int = 3,
) -> tuple[str, list[str]]:
    """按宿主机 OS、时间衰减置信度、任务意图与关键词召回实战过程技能。"""
    if store is None:
        return "", []
    all_skills = [s for s in (store.list("procedural_skill", limit=500) or []) if isinstance(s, dict)]
    if not all_skills:
        return "", []
    host_os = "windows" if os.name == "nt" else "posix"
    obj_low = str(objective or "").lower()
    now = time.time()
    scored: list[tuple[float, dict[str, Any]]] = []
    for sk in all_skills:
        if sk.get("hostOs") and sk["hostOs"] != host_os:
            continue
        conf = float(sk.get("confidence") or 0.5)
        age_days = max(0.0, (now - float(sk.get("updatedAt") or now)) / 86400.0)
        eff_conf = conf * (0.88 ** (age_days / 30.0))
        if eff_conf < 0.3:
            continue
        score = eff_conf
        if sk.get("intent") == intent:
            score += 0.6
        hits = sum(1 for kw in (sk.get("triggers") or []) if str(kw).lower() in obj_low)
        score += min(1.5, hits * 0.45)
        if hits > 0 or sk.get("intent") == intent:
            scored.append((score, sk))
    if not scored:
        return "", []
    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [x[1] for x in scored[:limit]]
    lines = ["【Hermes 实战经验技能召回（来自本机历史成功闭环，可优先避坑）】"]
    ids: list[str] = []
    for sk in picked:
        ids.append(str(sk["id"]))
        anti = "；".join((sk.get("antiPatterns") or [])[:2])
        prov = "、".join((sk.get("provenSteps") or [])[:4])
        uses = int(sk.get("successCount") or 1)
        row = f"- {sk.get('title')}（置信 {int(float(sk.get('confidence') or 0.5) * 100)}% · 实战 {uses} 次）"
        if anti:
            row += f" | 避坑：{anti}"
        if prov:
            row += f" | 推荐工具：{prov}"
        lines.append(row[:260])
    block = "\n".join(lines)[:850]
    return block, ids


def list_procedural_skills(store: Any, limit: int = 100) -> list[dict[str, Any]]:
    if store is None:
        return []
    items = [x for x in (store.list("procedural_skill", limit=limit) or []) if isinstance(x, dict)]
    items.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)
    return items


def delete_procedural_skill(store: Any, skill_id: str) -> dict[str, Any]:
    sid = str(skill_id or "").strip()
    if not sid or store is None:
        raise ValueError("缺少 skillId")
    sk = store.get("procedural_skill", sid)
    if not sk:
        raise ValueError("技能不存在")
    sk["archived"] = True
    sk["updatedAt"] = time.time()
    store.save("procedural_skill", sk)
    return {"ok": True, "id": sid}


# ── 有界动态重规划 & 单步异构分叉 ─────────────────────────────────────────────


def extract_and_apply_dynamic_replan(
    service: Any,
    run: dict[str, Any],
    *,
    review_report: dict[str, Any] | None = None,
    worker_outputs: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """有界动态重规划：每个 Run 最多 1 次，安全追加缺口子任务并严格校验专家与依赖无环。"""
    if int(run.get("replanCount") or 0) >= MAX_DYNAMIC_REPLANS:
        return []
    room = run.get("room") if isinstance(run.get("room"), dict) else {}
    team = run.get("team") if isinstance(run.get("team"), dict) else {}
    max_tasks = int(room.get("maxTasks") or 6)
    existing_tasks = list(run.get("tasks") or [])
    if len(existing_tasks) >= max_tasks:
        return []

    existing_ids = {str(t.get("id") or "") for t in existing_tasks}
    workers = {
        eid: exp for eid, exp in team.items()
        if isinstance(exp, dict) and exp.get("role") == "worker" and exp.get("enabled", True) is not False
    }
    if not workers:
        return []

    candidates: list[dict[str, Any]] = []
    if isinstance(review_report, dict) and isinstance(review_report.get("newTasks"), list):
        for item in review_report["newTasks"]:
            if isinstance(item, dict):
                candidates.append(item)

    if not candidates and isinstance(worker_outputs, dict):
        by_name = {str(e.get("name") or "").strip(): eid for eid, e in workers.items() if str(e.get("name") or "").strip()}
        for txt in worker_outputs.values():
            for line in str(txt or "").splitlines():
                m = _REPLAN_ASK_RE.match(line)
                if not m:
                    continue
                tgt_name = m.group("target").strip()
                tgt_eid = by_name.get(tgt_name) or next(iter(workers.keys()))
                candidates.append({
                    "id": f"replan_{len(existing_tasks) + len(candidates) + 1}",
                    "expertId": tgt_eid,
                    "instruction": m.group("inst").strip()[:600],
                    "acceptance": "补足主流程识别到的关键缺口并给出可核验证据",
                })

    added: list[dict[str, Any]] = []
    for idx, raw_t in enumerate(candidates, 1):
        if len(existing_tasks) + len(added) >= max_tasks:
            break
        eid = str(raw_t.get("expertId") or "").strip()
        if eid not in workers:
            continue
        inst = str(raw_t.get("instruction") or "").strip()
        if len(inst) < 4:
            continue
        tid = str(raw_t.get("id") or f"replan_{len(existing_tasks) + idx}").strip()
        if tid in existing_ids:
            tid = f"{tid}_r{idx}"
        existing_ids.add(tid)
        deps = [str(d) for d in (raw_t.get("dependsOn") or []) if str(d) in existing_ids]
        task_obj: dict[str, Any] = {
            "id": tid,
            "expertId": eid,
            "dependsOn": deps,
            "instruction": inst[:1000],
            "acceptance": str(raw_t.get("acceptance") or "可核验证据")[:300],
        }
        if raw_t.get("verifyCommand"):
            task_obj["verifyCommand"] = str(raw_t["verifyCommand"]).strip()[:300]
        added.append(task_obj)

    if not added:
        return []
    run["tasks"] = existing_tasks + added
    run["replanCount"] = int(run.get("replanCount") or 0) + 1
    names = "；".join(f"@{team[t['expertId']]['name']}({t['id']})" for t in added)
    service.store.message(
        run["roomId"], "system",
        f"动态重规划：发现关键证据缺口，已自动增派 {len(added)} 项补充任务（{names}）",
        runId=run["id"], step="replan",
    )
    service._save(run)
    return added


def fork_step_with_expert(service: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """DSH Step Fork：从失败/中断/已完成步骤切换异构专家分叉重跑或对照评审，保留所有前序产出。"""
    run_id = str(payload.get("runId") or "").strip()
    target_eid = str(payload.get("targetExpertId") or "").strip()
    step_key = str(payload.get("stepKey") or "").strip()
    resume_hint = str(payload.get("resumeHint") or "").strip()[:1000]
    if not run_id or not target_eid:
        raise ValueError("缺少 runId 或 targetExpertId")

    with service.lock:
        run = service.store.get("run", run_id)
        if not run:
            raise ValueError("任务不存在")
        if run["id"] in service.workers:
            raise ValueError("任务仍在执行中，请先停止后再切换专家")
        target_exp = service.store.get("expert", target_eid)
        if not target_exp or not target_exp.get("enabled", True):
            raise ValueError("目标专家不存在或已停用")

        team = run.setdefault("team", {})
        eff_exp = dict(target_exp)
        if eff_exp.get("backend") == "api":
            prov = service.board.runner.openai_store.get_provider(eff_exp["providerId"], purpose="chat")
            if not prov:
                raise ValueError("目标专家的 API 配置不可用")
            eff_exp["model"] = eff_exp.get("model") or str(prov.get("model") or "")
            eff_exp["providerBaseUrl"] = str(prov.get("baseUrl") or "")
        else:
            from .collaboration import chat_capable, resolve_permission
            h_item = service._harness_item(eff_exp.get("harness"))
            if not chat_capable(h_item):
                raise ValueError("目标专家的 CLI/harness 不可用")
            eff_exp["resolvedPermission"] = resolve_permission(h_item, eff_exp.get("permissionMode") or "read-only")
        team[target_eid] = eff_exp

        # 自动定位目标 stepKey
        if not step_key:
            meta = run.get("errorMeta") if isinstance(run.get("errorMeta"), dict) else {}
            step_key = str(meta.get("stepKey") or "")
            if not step_key:
                t_errs = run.get("taskErrors") or {}
                if t_errs:
                    step_key = f"task:{next(iter(t_errs.keys()))}"
                elif run.get("status") == "rejected" and eff_exp.get("role") == "worker":
                    aff = [str(x) for x in ((run.get("review") or {}).get("affectedTaskIds") or []) if x]
                    all_tids = [str(t.get("id") or "") for t in (run.get("tasks") or []) if t.get("id")]
                    target_tids = aff or all_tids
                    for t in run.get("tasks") or []:
                        if str(t.get("id") or "") in target_tids:
                            t["expertId"] = target_eid
                    step_key = f"task:{target_tids[0]}" if target_tids else "repair"
                elif run.get("phase") == "review":
                    step_key = "review"
                elif run.get("phase") == "synthesize":
                    step_key = "synthesize"

        overrides = run.setdefault("stepExpertOverrides", {})
        if step_key:
            overrides[step_key] = target_eid
        if step_key.startswith("task:"):
            tid = step_key.split(":", 1)[1]
            for t in run.get("tasks") or []:
                if str(t.get("id") or "") == tid:
                    t["expertId"] = target_eid
        elif step_key.startswith("review") or step_key == "direct-review":
            run.setdefault("room", {})["reviewerId"] = target_eid

        run.setdefault("forkHistory", []).append({
            "stepKey": step_key or "current",
            "targetExpertId": target_eid,
            "targetExpertName": eff_exp.get("name") or target_eid,
            "at": time.time(),
        })
        service.store.save("run", run)
        service.store.message(
            run["roomId"], "system",
            f"异构分叉重跑（Step Fork）：已将步骤「{step_key or '当前受阻步'}」切换为 @{eff_exp.get('name') or target_eid} 并保留前序产出",
            runId=run["id"], agentId=target_eid, step="fork",
        )

    return service.control({
        "runId": run_id,
        "action": "resume",
        **({"resumeHint": resume_hint} if resume_hint else {}),
    })
