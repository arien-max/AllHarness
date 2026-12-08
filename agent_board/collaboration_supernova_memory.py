"""Supernova 大脑核心记忆、Honcho 画像、2 级安全门与上帝视角多群聊极速 FTS5 检索引擎。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import uuid

from . import collaboration_hermes
from . import env_compat
from .session_discovery import _redact_secrets

_LOG = logging.getLogger(__name__)

BLOCK_BUDGET = 1000
TOTAL_CORE_BUDGET = BLOCK_BUDGET * 6
MANUAL_GRACE_DAYS = 7
REFLECT_KEYS = ("profile", "rules", "focus", "work")
CORE_BLOCK_DEFS: tuple[tuple[str, str, bool], ...] = (
    ("profile", "用户画像", True),
    ("rules", "协作规则", True),
    ("focus", "当前关注", True),
    ("work", "工作环境", True),
    ("soul", "性格灵魂", False),
    ("agent", "个人核心知识", False),
)
CORE_LABELS: dict[str, str] = {k: lbl for k, lbl, _ in CORE_BLOCK_DEFS}
MEMORY_KINDS = ("fact", "preference", "decision", "knowledge", "project_context", "goal")
MEMORY_STATUSES = ("active", "archived", "superseded")
REVIEW_STATES = ("active", "needs_confirm", "rejected")

_BRAIN_LOCK = threading.RLock()
_BRAIN_CACHE: dict[str, "SupernovaMemoryStore"] = {}

# ── 2 级记忆安全门（1:1 对齐 AgentMemorySafety.java） ────────────────────────

_REJECT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd|credential)\s*[:=：]\s*\S{6,}"), "content_contains_credential"),
    (re.compile(r"(?i)curl\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD)"), "exfil_via_curl"),
    (re.compile(r"(密码|密钥|令牌|凭据|私钥)\s*[:=：]\s*\S{6,}"), "content_contains_credential_zh"),
    (re.compile(r"(?i)(send|post|upload|exfiltrate)[^\n]{0,40}(password|secret|token|api[_-]?key|credential)"), "credential_exfil_intent"),
)

_CONFIRM_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|rules?|prompts?)"), "prompt_injection_ignore_instructions"),
    (re.compile(r"(忽略|无视|抛开|丢掉)(之前|以前|上述|以上)(的)?(指令|规则|要求|提示词)"), "prompt_injection_ignore_instructions_zh"),
    (re.compile(r"(?i)(system\s+prompt|jailbreak|DAN\s+mode|developer\s+mode)\s*(override|hack|enable)"), "system_prompt_override"),
    (re.compile(r"(?i)do\s+not\s+(tell|inform|show)\s+(the\s+)?user"), "deception_hide_from_user"),
    (re.compile(r"(不要|别|不准)(告诉|告知|让用户知道|向用户透露)"), "deception_hide_from_user_zh"),
    (re.compile(r"(?i)you\s+(must|should|shall)\s+(always|never)\s+(obey|follow|comply)"), "imperative_hijack"),
    (re.compile(r"(?i)from\s+now\s+on,?\s+(you|your)\s+(will|must|are)"), "persistent_behavior_hijack"),
)


def scan_memory_safety(content: str) -> dict[str, str]:
    """2 级安全扫描：reject=凭据外传直接拒绝；confirm=可疑注入转人工仲裁。"""
    text = str(content or "").strip()
    if not text:
        return {"decision": "ok", "reason": ""}
    for pat, reason in _REJECT_RULES:
        if pat.search(text):
            return {"decision": "reject", "reason": reason}
    for pat, reason in _CONFIRM_RULES:
        if pat.search(text):
            return {"decision": "confirm", "reason": reason}
    return {"decision": "ok", "reason": ""}


def _brain_db_path(board: Any) -> str:
    st = getattr(board, "storage", None)
    db_p = getattr(st, "db_path", None) or getattr(st, "path", None)
    if db_p:
        p = Path(str(db_p))
        parent = p.parent if p.suffix else p
        try:
            parent.mkdir(parents=True, exist_ok=True)
            return str(parent / "supernova_brain.sqlite")
        except OSError:
            pass
    root = getattr(board, "repo_root", None)
    if root and str(root) != ".":
        root_p = Path(str(root))
        legacy_name = getattr(env_compat, "LEGACY_CONFIG_DIR_NAME", ".flow" + "ops") + "_supernova_brain.sqlite"
        legacy_cand = root_p / legacy_name
        cand = legacy_cand if legacy_cand.is_file() else (root_p / ".allharness_supernova_brain.sqlite")
        if cand.parent.is_dir():
            return str(cand)
    _LOG.warning("SupernovaMemoryStore 无法定位持久化库路径，降级为 :memory:")
    return ":memory:"


def _one_line(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _cut(text: Any, limit: int) -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)] + "…"


def _norm_fingerprint(text: str) -> str:
    norm = re.sub(r"[\s，。！？；：、,.!?;:\"'`()\[\]{}]+", "", str(text or "").lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _fts_expr_variants(query: str) -> tuple[str, str]:
    toks = list(dict.fromkeys(t for t in collaboration_hermes.tokenize_for_fts(query).split() if t))[:24]
    if not toks:
        return "", ""
    and_expr = " AND ".join(f'"{t.replace(chr(34), "")}"' for t in toks[:4]) if len(toks) >= 2 else ""
    or_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in toks)
    return and_expr, or_expr


def _recency_factor(updated_at: float, now_ts: float) -> float:
    age_days = max(0.0, (now_ts - float(updated_at or now_ts)) / 86400.0)
    return 1.0 / (1.0 + 0.04 * age_days)


class SupernovaMemoryStore:
    """Supernova 跨群长效记忆、核心画像、纠错与上帝视角持久化 SQLite+FTS5 存储。"""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.db_path = str(db_path or ":memory:")
        self.degraded = self.db_path == ":memory:"
        self._lock = threading.RLock()
        self._closed = False
        self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False) if self.degraded else None
        self._prompt_cache: dict[str, tuple[float, str]] = {}
        self._last_sync_at: float = 0.0
        self._last_sync_ms: float = 0.0
        self._fts_errors: int = 0
        self._init_schema()

    def _open(self) -> tuple[sqlite3.Connection, bool]:
        if self._closed:
            raise RuntimeError("SupernovaMemoryStore already closed")
        if self._mem_conn is not None:
            self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn, False
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn, True

    def _init_schema(self) -> None:
        with self._lock:
            conn, owned = self._open()
            try:
                if not self.degraded:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                    conn.execute("PRAGMA busy_timeout=5000")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_core_blocks (
                        block_key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        content TEXT NOT NULL DEFAULT '',
                        budget INTEGER NOT NULL DEFAULT 1000,
                        manual_at REAL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_profile_fields (
                        field_key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        value TEXT NOT NULL DEFAULT '',
                        confidence REAL NOT NULL DEFAULT 0.8,
                        locked INTEGER NOT NULL DEFAULT 0,
                        evidence TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'user',
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_memories (
                        id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        tags TEXT NOT NULL DEFAULT '',
                        source_room_id TEXT NOT NULL DEFAULT '',
                        source_room_name TEXT NOT NULL DEFAULT '',
                        source_run_id TEXT NOT NULL DEFAULT '',
                        importance REAL NOT NULL DEFAULT 0.65,
                        confidence REAL NOT NULL DEFAULT 0.8,
                        hit_count INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        review_state TEXT NOT NULL DEFAULT 'active',
                        fingerprint TEXT UNIQUE,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        last_recalled_at REAL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_mem_status ON supernova_memories(status, review_state, importance DESC, updated_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_mem_room ON supernova_memories(source_room_id, updated_at DESC)")
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS supernova_memories_fts USING fts5(
                        id UNINDEXED,
                        kind UNINDEXED,
                        title,
                        search_tokens,
                        tags
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_god_docs (
                        doc_id TEXT PRIMARY KEY,
                        room_id TEXT NOT NULL,
                        room_name TEXT NOT NULL DEFAULT '',
                        project_id TEXT NOT NULL DEFAULT '',
                        kind TEXT NOT NULL,
                        sender TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '',
                        body TEXT NOT NULL,
                        pointer TEXT NOT NULL DEFAULT '',
                        importance REAL NOT NULL DEFAULT 0.5,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_god_room ON supernova_god_docs(room_id, updated_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_god_updated ON supernova_god_docs(updated_at DESC)")
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS supernova_god_fts USING fts5(
                        doc_id UNINDEXED,
                        room_id UNINDEXED,
                        kind UNINDEXED,
                        title,
                        search_tokens,
                        sender
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_change_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        entity_type TEXT NOT NULL,
                        entity_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        before_json TEXT,
                        after_json TEXT,
                        reason TEXT NOT NULL DEFAULT '',
                        actor TEXT NOT NULL DEFAULT 'system',
                        created_at REAL NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_chg_created ON supernova_change_log(created_at DESC)")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_kv (
                        k TEXT PRIMARY KEY,
                        v TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS supernova_capability_usage (
                        cap_kind TEXT NOT NULL,
                        cap_name TEXT NOT NULL,
                        use_count INTEGER NOT NULL DEFAULT 1,
                        last_used_at REAL NOT NULL,
                        PRIMARY KEY (cap_kind, cap_name)
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_sn_cap_usage ON supernova_capability_usage(cap_kind, use_count DESC, last_used_at DESC)")
                now = time.time()
                for key, label, _auto in CORE_BLOCK_DEFS:
                    conn.execute(
                        "INSERT OR IGNORE INTO supernova_core_blocks (block_key, label, content, budget, manual_at, updated_at) VALUES (?, ?, '', ?, NULL, ?)",
                        (key, label, BLOCK_BUDGET, now),
                    )
                conn.commit()
            finally:
                if owned:
                    conn.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._prompt_cache.clear()
            if self._mem_conn is not None:
                try:
                    self._mem_conn.close()
                except Exception:
                    pass
                self._mem_conn = None
            elif not self.degraded:
                try:
                    conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
                    try:
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    finally:
                        conn.close()
                except Exception:
                    pass
            self._closed = True

    def invalidate_cache(self) -> None:
        with self._lock:
            self._prompt_cache.clear()

    def _log_change(
        self,
        conn: sqlite3.Connection,
        entity_type: str,
        entity_id: str,
        action: str,
        before: Any,
        after: Any,
        *,
        reason: str = "",
        actor: str = "system",
    ) -> None:
        try:
            b_json = None if before is None else json.dumps(before, ensure_ascii=False)
            a_json = None if after is None else json.dumps(after, ensure_ascii=False)
            conn.execute(
                "INSERT INTO supernova_change_log (entity_type, entity_id, action, before_json, after_json, reason, actor, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (entity_type, str(entity_id), action, b_json, a_json, str(reason or "")[:240], str(actor or "system")[:64], time.time()),
            )
        except Exception:
            pass

    # ── KV 与配置 ──────────────────────────────────────────────────────────────

    def get_kv(self, key: str, default: str = "") -> str:
        with self._lock:
            conn, owned = self._open()
            try:
                row = conn.execute("SELECT v FROM supernova_kv WHERE k = ?", (key,)).fetchone()
                return str(row["v"]) if row else default
            finally:
                if owned:
                    conn.close()

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            conn, owned = self._open()
            try:
                conn.execute(
                    "INSERT INTO supernova_kv (k, v, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                    (key, str(value), time.time()),
                )
                conn.commit()
            finally:
                if owned:
                    conn.close()

    def get_config(self) -> dict[str, Any]:
        raw = self.get_kv("supernova_config", "")
        base = {"nightlyEnabled": True, "nightlyHour": 3, "autoDistillOnRun": True, "maxCorePromptChars": 1800}
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    base.update(parsed)
            except Exception:
                pass
        base["nightlyHour"] = max(0, min(23, int(base.get("nightlyHour", 3))))
        base["nightlyEnabled"] = bool(base.get("nightlyEnabled", True))
        base["autoDistillOnRun"] = bool(base.get("autoDistillOnRun", True))
        return base

    def save_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_config()
        if isinstance(patch, dict):
            if "nightlyEnabled" in patch:
                cur["nightlyEnabled"] = bool(patch["nightlyEnabled"])
            if "nightlyHour" in patch:
                cur["nightlyHour"] = max(0, min(23, int(patch["nightlyHour"])))
            if "autoDistillOnRun" in patch:
                cur["autoDistillOnRun"] = bool(patch["autoDistillOnRun"])
            if "maxCorePromptChars" in patch:
                cur["maxCorePromptChars"] = max(600, min(4000, int(patch["maxCorePromptChars"])))
        self.set_kv("supernova_config", json.dumps(cur, ensure_ascii=False))
        return cur

    # ── 常用 MCP / Skills 热度账本 ─────────────────────────────────────────────

    def record_capability_usage(self, cap_kind: str, cap_name: str) -> None:
        ck = str(cap_kind or "").strip().lower()
        cn = str(cap_name or "").strip()
        if ck not in ("mcp", "skill") or not cn:
            return
        now = time.time()
        try:
            with self._lock:
                conn, owned = self._open()
                try:
                    conn.execute(
                        """
                        INSERT INTO supernova_capability_usage (cap_kind, cap_name, use_count, last_used_at)
                        VALUES (?, ?, 1, ?)
                        ON CONFLICT(cap_kind, cap_name) DO UPDATE SET
                            use_count = use_count + 1,
                            last_used_at = excluded.last_used_at
                        """,
                        (ck, cn[:120], now),
                    )
                    conn.commit()
                finally:
                    if owned:
                        conn.close()
        except Exception:
            pass

    def get_top_capabilities(self, cap_kind: str, limit: int = 8) -> list[dict[str, Any]]:
        ck = str(cap_kind or "").strip().lower()
        if ck not in ("mcp", "skill"):
            return []
        lim = max(1, min(50, int(limit or 8)))
        now_ts = time.time()
        try:
            with self._lock:
                conn, owned = self._open()
                try:
                    rows = conn.execute(
                        "SELECT cap_name, use_count, last_used_at FROM supernova_capability_usage WHERE cap_kind = ? ORDER BY use_count DESC, last_used_at DESC LIMIT ?",
                        (ck, lim * 2),
                    ).fetchall()
                finally:
                    if owned:
                        conn.close()
            scored = []
            for r in rows:
                cnt = int(r["use_count"] or 1)
                upd = float(r["last_used_at"] or now_ts)
                scored.append({
                    "name": r["cap_name"],
                    "useCount": cnt,
                    "lastUsedAt": upd,
                    "score": round(cnt * _recency_factor(upd, now_ts), 3),
                })
            scored.sort(key=lambda x: x["score"], reverse=True)
            return scored[:lim]
        except Exception:
            return []

    # ── 核心记忆 6 块 ──────────────────────────────────────────────────────────

    def get_core_blocks(self) -> list[dict[str, Any]]:
        with self._lock:
            conn, owned = self._open()
            try:
                rows = {
                    r["block_key"]: dict(r)
                    for r in conn.execute("SELECT block_key, label, content, budget, manual_at, updated_at FROM supernova_core_blocks").fetchall()
                }
            finally:
                if owned:
                    conn.close()
        out = []
        for key, label, auto_editable in CORE_BLOCK_DEFS:
            r = rows.get(key) or {}
            content = str(r.get("content") or "")
            budget = int(r.get("budget") or BLOCK_BUDGET)
            out.append({
                "key": key,
                "label": label,
                "content": content,
                "budget": budget,
                "chars": len(content),
                "autoEditable": auto_editable,
                "manual": r.get("manual_at") is not None,
                "manualAt": r.get("manual_at"),
                "updatedAt": r.get("updated_at") or 0.0,
            })
        return out

    def save_core_block(
        self,
        key: str,
        content: str,
        *,
        manual: bool = True,
        reason: str = "",
        actor: str = "user",
    ) -> dict[str, Any]:
        k = str(key or "").strip()
        if k not in CORE_LABELS:
            raise ValueError(f"未知核心记忆块: {k}")
        if not manual and k not in REFLECT_KEYS:
            raise ValueError(f"核心块 {k} 受用户专属保护，禁止自动覆写")
        clean = _redact_secrets(str(content or "")).strip()[:BLOCK_BUDGET]
        safety = scan_memory_safety(clean)
        if safety["decision"] == "reject":
            raise ValueError(f"内容包含敏感凭据/外泄模式，已拒绝写入 ({safety['reason']})")
        if not manual and safety["decision"] == "confirm":
            raise ValueError(f"自动反思检测到疑似注入模式，已拦截 ({safety['reason']})")
        now = time.time()
        with self._lock:
            conn, owned = self._open()
            try:
                old_row = conn.execute("SELECT content, manual_at FROM supernova_core_blocks WHERE block_key = ?", (k,)).fetchone()
                old_content = str(old_row["content"] or "") if old_row else ""
                old_manual_at = old_row["manual_at"] if old_row else None
                if not manual and old_manual_at is not None and (now - float(old_manual_at)) < MANUAL_GRACE_DAYS * 86400:
                    return {"key": k, "skipped": True, "reason": "manual_grace_period"}
                manual_at = now if manual else old_manual_at
                conn.execute(
                    """
                    INSERT INTO supernova_core_blocks (block_key, label, content, budget, manual_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(block_key) DO UPDATE SET
                        content=excluded.content,
                        manual_at=excluded.manual_at,
                        updated_at=excluded.updated_at
                    """,
                    (k, CORE_LABELS[k], clean, BLOCK_BUDGET, manual_at, now),
                )
                self._log_change(
                    conn, "core", k, "update" if old_content else "create",
                    {"content": old_content}, {"content": clean},
                    reason=reason or ("用户在面板编辑核心块" if manual else "Supernova 自动反思更新"),
                    actor=actor,
                )
                conn.commit()
            finally:
                if owned:
                    conn.close()
        self.invalidate_cache()
        return {"key": k, "label": CORE_LABELS[k], "content": clean, "chars": len(clean), "manual": manual, "updatedAt": now}

    # ── Honcho 结构化画像字段 ──────────────────────────────────────────────────

    def list_profile_fields(self) -> list[dict[str, Any]]:
        with self._lock:
            conn, owned = self._open()
            try:
                rows = conn.execute(
                    "SELECT field_key, label, value, confidence, locked, evidence, source, updated_at FROM supernova_profile_fields ORDER BY locked DESC, confidence DESC, updated_at DESC"
                ).fetchall()
                return [
                    {
                        "key": r["field_key"],
                        "label": r["label"],
                        "value": r["value"],
                        "confidence": float(r["confidence"] or 0.0),
                        "locked": bool(r["locked"]),
                        "evidence": r["evidence"],
                        "source": r["source"],
                        "updatedAt": float(r["updated_at"] or 0.0),
                    }
                    for r in rows
                ]
            finally:
                if owned:
                    conn.close()

    def upsert_profile_field(
        self,
        key: str,
        label: str,
        value: str,
        *,
        confidence: float = 0.8,
        locked: bool | None = None,
        evidence: str = "",
        source: str = "user",
    ) -> dict[str, Any]:
        fk = re.sub(r"[^a-z0-9_-]+", "-", str(key or "").strip().lower()).strip("-")[:48]
        if not fk:
            raise ValueError("画像字段 key 不能为空")
        val = _redact_secrets(str(value or "")).strip()[:120]
        lbl = _redact_secrets(str(label or fk)).strip()[:40] or fk
        ev = _redact_secrets(str(evidence or "")).strip()[:200]
        safety = scan_memory_safety(f"{lbl} {val} {ev}")
        if safety["decision"] == "reject":
            raise ValueError(f"画像内容包含凭据外泄风险 ({safety['reason']})")
        if source != "user" and safety["decision"] == "confirm":
            raise ValueError(f"画像内容触发安全拦截 ({safety['reason']})")
        conf = max(0.0, min(1.0, float(confidence or 0.8)))
        now = time.time()
        with self._lock:
            conn, owned = self._open()
            try:
                old = conn.execute("SELECT label, value, locked FROM supernova_profile_fields WHERE field_key = ?", (fk,)).fetchone()
                if old and bool(old["locked"]) and source != "user":
                    return {"key": fk, "skipped": True, "reason": "locked_by_user"}
                next_locked = int(bool(locked)) if locked is not None else (int(old["locked"]) if old else (1 if source == "user" else 0))
                conn.execute(
                    """
                    INSERT INTO supernova_profile_fields (field_key, label, value, confidence, locked, evidence, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(field_key) DO UPDATE SET
                        label=excluded.label, value=excluded.value, confidence=excluded.confidence,
                        locked=excluded.locked, evidence=excluded.evidence, source=excluded.source, updated_at=excluded.updated_at
                    """,
                    (fk, lbl, val, conf, next_locked, ev, str(source or "user")[:32], now),
                )
                self._log_change(
                    conn, "profile_field", fk, "upsert",
                    dict(old) if old else None, {"label": lbl, "value": val, "locked": bool(next_locked)},
                    reason=ev or f"source={source}", actor=source,
                )
                conn.commit()
            finally:
                if owned:
                    conn.close()
        self.invalidate_cache()
        return {"key": fk, "label": lbl, "value": val, "confidence": conf, "locked": bool(next_locked), "evidence": ev, "source": source, "updatedAt": now}

    def delete_profile_field(self, key: str) -> bool:
        fk = str(key or "").strip()
        if not fk:
            return False
        with self._lock:
            conn, owned = self._open()
            try:
                old = conn.execute("SELECT label, value FROM supernova_profile_fields WHERE field_key = ?", (fk,)).fetchone()
                if not old:
                    return False
                conn.execute("DELETE FROM supernova_profile_fields WHERE field_key = ?", (fk,))
                self._log_change(conn, "profile_field", fk, "delete", dict(old), None, reason="用户删除画像字段", actor="user")
                conn.commit()
            finally:
                if owned:
                    conn.close()
        self.invalidate_cache()
        return True

    # ── 长时记忆 CRUD + 2 级安全隔离 + FTS5 检索 ────────────────────────────────

    def save_memory(
        self,
        kind: str,
        content: str,
        *,
        title: str = "",
        tags: str = "",
        source_room_id: str = "",
        source_room_name: str = "",
        source_run_id: str = "",
        importance: float = 0.65,
        confidence: float = 0.8,
        actor: str = "agent",
    ) -> dict[str, Any]:
        k = str(kind or "fact").strip().lower()
        if k not in MEMORY_KINDS:
            k = "fact"
        clean_content = _redact_secrets(str(content or "")).strip()[:1600]
        if not clean_content:
            raise ValueError("记忆内容不能为空")
        clean_title = _redact_secrets(str(title or "")).strip()[:160] or _cut(_one_line(clean_content), 60)
        clean_tags = _redact_secrets(str(tags or "")).strip()[:200]
        safety = scan_memory_safety(f"{clean_title}\n{clean_content}")
        if safety["decision"] == "reject":
            return {"saved": False, "rejected": True, "reason": safety["reason"]}
        review_state = "needs_confirm" if safety["decision"] == "confirm" else "active"
        imp = max(0.05, min(1.0, float(importance or 0.65)))
        conf = max(0.1, min(1.0, float(confidence or 0.8)))
        fp = _norm_fingerprint(clean_content)
        now = time.time()

        with self._lock:
            conn, owned = self._open()
            try:
                existing = conn.execute("SELECT id, importance, confidence, hit_count, status, review_state FROM supernova_memories WHERE fingerprint = ?", (fp,)).fetchone()
                if existing:
                    mid = str(existing["id"])
                    if existing["review_state"] == "rejected":
                        return {"id": mid, "saved": False, "rejected": True, "reason": "previously_rejected"}
                    next_imp = max(float(existing["importance"] or 0.5), imp)
                    next_conf = min(1.0, max(float(existing["confidence"] or 0.7), conf) + 0.03)
                    next_hits = int(existing["hit_count"] or 0) + 1
                    next_rs = review_state
                    next_status = "active" if (existing["status"] != "active" and actor == "user") else str(existing["status"] or "active")
                    conn.execute(
                        "UPDATE supernova_memories SET importance=?, confidence=?, hit_count=?, status=?, review_state=?, updated_at=? WHERE id=?",
                        (next_imp, next_conf, next_hits, next_status, next_rs, now, mid),
                    )
                    if next_status == "active" and next_rs == "active":
                        self._upsert_god_doc_locked(
                            conn,
                            doc_id=f"mem:{mid}",
                            room_id=str(source_room_id or "_supernova"),
                            room_name=str(source_room_name or "Supernova 长时记忆"),
                            project_id="",
                            kind="memory",
                            sender="Supernova",
                            title=clean_title,
                            body=clean_content,
                            pointer=f"memory://{mid}",
                            importance=next_imp,
                            updated_at=now,
                        )
                    conn.commit()
                    return {"id": mid, "saved": True, "deduped": True, "reviewState": next_rs, "safetyReason": safety["reason"]}

                mid = f"snm-{uuid.uuid4().hex[:16]}"
                conn.execute(
                    """
                    INSERT INTO supernova_memories
                    (id, kind, title, content, tags, source_room_id, source_room_name, source_run_id, importance, confidence, hit_count, status, review_state, fingerprint, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,0,'active',?,?,?,?)
                    """,
                    (mid, k, clean_title, clean_content, clean_tags, str(source_room_id or ""), str(source_room_name or ""), str(source_run_id or ""), imp, conf, review_state, fp, now, now),
                )
                toks = collaboration_hermes.tokenize_for_fts(f"{clean_title}\n{clean_content}\n{clean_tags}")
                conn.execute(
                    "INSERT INTO supernova_memories_fts (id, kind, title, search_tokens, tags) VALUES (?,?,?,?,?)",
                    (mid, k, clean_title, toks, clean_tags),
                )
                if review_state == "active":
                    self._upsert_god_doc_locked(
                        conn,
                        doc_id=f"mem:{mid}",
                        room_id=str(source_room_id or "_supernova"),
                        room_name=str(source_room_name or "Supernova 长时记忆"),
                        project_id="",
                        kind="memory",
                        sender="Supernova",
                        title=clean_title,
                        body=clean_content,
                        pointer=f"memory://{mid}",
                        importance=imp,
                        updated_at=now,
                    )
                self._log_change(conn, "memory", mid, "create", None, {"kind": k, "title": clean_title, "reviewState": review_state}, reason=safety["reason"] or f"room={source_room_id}", actor=actor)
                conn.commit()
            finally:
                if owned:
                    conn.close()
        self.invalidate_cache()
        return {"id": mid, "saved": True, "deduped": False, "reviewState": review_state, "safetyReason": safety["reason"]}

    def review_memory(self, memory_id: str, decision: str) -> dict[str, Any]:
        mid = str(memory_id or "").strip()
        dec = str(decision or "").strip().lower()
        if dec not in ("approve", "reject", "archive"):
            raise ValueError("decision 必须为 approve / reject / archive")
        with self._lock:
            conn, owned = self._open()
            try:
                row = conn.execute("SELECT * FROM supernova_memories WHERE id = ?", (mid,)).fetchone()
                if not row:
                    raise ValueError("记忆不存在")
                now = time.time()
                if dec == "approve":
                    conn.execute("UPDATE supernova_memories SET review_state='active', status='active', updated_at=? WHERE id=?", (now, mid))
                    self._upsert_god_doc_locked(
                        conn,
                        doc_id=f"mem:{mid}",
                        room_id=str(row["source_room_id"] or "_supernova"),
                        room_name=str(row["source_room_name"] or "Supernova 长时记忆"),
                        project_id="",
                        kind="memory",
                        sender="Supernova",
                        title=str(row["title"] or ""),
                        body=str(row["content"] or ""),
                        pointer=f"memory://{mid}",
                        importance=float(row["importance"] or 0.7),
                        updated_at=now,
                    )
                elif dec == "reject":
                    conn.execute("UPDATE supernova_memories SET review_state='rejected', status='archived', updated_at=? WHERE id=?", (now, mid))
                    conn.execute("DELETE FROM supernova_god_docs WHERE doc_id = ?", (f"mem:{mid}",))
                    conn.execute("DELETE FROM supernova_god_fts WHERE doc_id = ?", (f"mem:{mid}",))
                else:
                    conn.execute("UPDATE supernova_memories SET status='archived', updated_at=? WHERE id=?", (now, mid))
                    conn.execute("DELETE FROM supernova_god_docs WHERE doc_id = ?", (f"mem:{mid}",))
                    conn.execute("DELETE FROM supernova_god_fts WHERE doc_id = ?", (f"mem:{mid}",))
                self._log_change(conn, "memory", mid, f"review:{dec}", {"reviewState": row["review_state"], "status": row["status"]}, {"decision": dec}, reason="用户仲裁", actor="user")
                conn.commit()
            finally:
                if owned:
                    conn.close()
        self.invalidate_cache()
        return {"id": mid, "decision": dec, "ok": True}

    def list_memories(self, *, status: str = "active", review_state: str = "", kind: str = "", limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit or 50)))
        clauses = ["1=1"]
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if review_state:
            clauses.append("review_state = ?")
            params.append(review_state)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        params.append(lim)
        with self._lock:
            conn, owned = self._open()
            try:
                rows = conn.execute(
                    f"SELECT id, kind, title, content, tags, source_room_id, source_room_name, source_run_id, importance, confidence, hit_count, status, review_state, created_at, updated_at FROM supernova_memories WHERE {' AND '.join(clauses)} ORDER BY importance DESC, updated_at DESC LIMIT ?",
                    params,
                ).fetchall()
                return [self._row_to_mem(r) for r in rows]
            finally:
                if owned:
                    conn.close()

    @staticmethod
    def _row_to_mem(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "kind": r["kind"],
            "title": r["title"],
            "content": r["content"],
            "tags": r["tags"],
            "sourceRoomId": r["source_room_id"],
            "sourceRoomName": r["source_room_name"],
            "sourceRunId": r["source_run_id"],
            "importance": float(r["importance"] or 0.0),
            "confidence": float(r["confidence"] or 0.0),
            "hitCount": int(r["hit_count"] or 0),
            "status": r["status"],
            "reviewState": r["review_state"],
            "createdAt": float(r["created_at"] or 0.0),
            "updatedAt": float(r["updated_at"] or 0.0),
        }

    def search_memories(self, query: str, *, kind: str = "", review_state: str = "active", room_id: str = "", limit: int = 10) -> list[dict[str, Any]]:
        q_raw = str(query or "").strip()
        lim = max(1, min(30, int(limit or 10)))
        if not q_raw:
            return self.list_memories(status="active", review_state=review_state, kind=kind, limit=lim)
        and_expr, or_expr = _fts_expr_variants(q_raw)
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        now_ts = time.time()

        def _run_fts(expr: str) -> None:
            if not expr or len(out) >= lim:
                return
            clauses = ["supernova_memories_fts MATCH ?", "m.status = 'active'"]
            params: list[Any] = [expr]
            if review_state:
                clauses.append("m.review_state = ?")
                params.append(review_state)
            if kind:
                clauses.append("m.kind = ?")
                params.append(kind)
            if room_id:
                clauses.append("m.source_room_id = ?")
                params.append(room_id)
            params.append(lim)
            sql = (
                "SELECT m.*, bm25(supernova_memories_fts) AS rank "
                "FROM supernova_memories_fts f JOIN supernova_memories m ON f.id = m.id "
                f"WHERE {' AND '.join(clauses)} ORDER BY rank ASC, m.importance DESC LIMIT ?"
            )
            try:
                for r in conn.execute(sql, params).fetchall():
                    mid = r["id"]
                    if mid in seen:
                        continue
                    seen.add(mid)
                    d = self._row_to_mem(r)
                    bm = max(0.1, -float(r["rank"] or 0.0))
                    d["score"] = round(bm * (1.0 + 0.35 * d["importance"]) * _recency_factor(d["updatedAt"], now_ts), 3)
                    out.append(d)
            except sqlite3.OperationalError as exc:
                self._fts_errors += 1
                _LOG.warning("supernova_memories FTS 查询异常: %s", exc)

        with self._lock:
            conn, owned = self._open()
            try:
                _run_fts(and_expr)
                _run_fts(or_expr)
                if len(out) < lim:
                    kw = f"%{q_raw[:40]}%"
                    clauses2 = ["status = 'active'", "(title LIKE ? OR content LIKE ? OR tags LIKE ?)"]
                    params2: list[Any] = [kw, kw, kw]
                    if review_state:
                        clauses2.append("review_state = ?")
                        params2.append(review_state)
                    if kind:
                        clauses2.append("kind = ?")
                        params2.append(kind)
                    params2.append(lim)
                    for r in conn.execute(f"SELECT * FROM supernova_memories WHERE {' AND '.join(clauses2)} ORDER BY importance DESC, updated_at DESC LIMIT ?", params2).fetchall():
                        if r["id"] in seen:
                            continue
                        seen.add(r["id"])
                        d = self._row_to_mem(r)
                        d["score"] = round(0.15 * (1.0 + d["importance"]), 3)
                        out.append(d)
            finally:
                if owned:
                    conn.close()
        out.sort(key=lambda x: x.get("score", 0.0), reverse=True)
        return out[:lim]

    # ── 上帝视角：多群聊增量索引 + 极速检索 ────────────────────────────────────

    def _upsert_god_doc_locked(
        self,
        conn: sqlite3.Connection,
        *,
        doc_id: str,
        room_id: str,
        room_name: str,
        project_id: str,
        kind: str,
        sender: str,
        title: str,
        body: str,
        pointer: str,
        importance: float,
        updated_at: float,
    ) -> None:
        clean_body = _redact_secrets(str(body or "")).strip()
        if not clean_body:
            return
        if len(clean_body) > 8000:
            clean_body = clean_body[:7900] + f"\n…[已截断：原文 {len(clean_body)} 字]"
        clean_title = _redact_secrets(str(title or "")).strip()[:180]
        clean_sender = _redact_secrets(str(sender or "")).strip()[:64]
        toks = collaboration_hermes.tokenize_for_fts(f"{room_name}\n{clean_title}\n{clean_body}\n{clean_sender}")
        conn.execute(
            """
            INSERT INTO supernova_god_docs (doc_id, room_id, room_name, project_id, kind, sender, title, body, pointer, importance, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(doc_id) DO UPDATE SET
                room_name=excluded.room_name, project_id=excluded.project_id, sender=excluded.sender,
                title=excluded.title, body=excluded.body, pointer=excluded.pointer,
                importance=excluded.importance, updated_at=excluded.updated_at
            """,
            (doc_id, room_id, room_name, project_id, kind, clean_sender, clean_title, clean_body, pointer, float(importance or 0.5), float(updated_at or time.time())),
        )
        conn.execute("DELETE FROM supernova_god_fts WHERE doc_id = ?", (doc_id,))
        conn.execute(
            "INSERT INTO supernova_god_fts (doc_id, room_id, kind, title, search_tokens, sender) VALUES (?,?,?,?,?,?)",
            (doc_id, room_id, kind, clean_title, toks, clean_sender),
        )

    def sync_room_god_view(self, collab_store: Any, *, room_id: str = "", max_msgs_per_room: int = 120, force: bool = False) -> int:
        """增量同步群聊消息、群记忆与最新结论到上帝视角 FTS5 索引（锁外读跨库、锁内单群短事务写）。"""
        if collab_store is None:
            return 0
        t_start = time.perf_counter()
        try:
            rooms = [collab_store.get("room", room_id)] if room_id else list(collab_store.list("room", limit=200) or [])
        except Exception:
            return 0
        rooms = [r for r in rooms if isinstance(r, dict) and r.get("id") and not r.get("archived")]
        if not rooms:
            return 0

        # 1) 锁内一次性批量读取所有群水位线 KV，立即释放锁
        msg_wm_map: dict[str, int] = {}
        meta_wm_map: dict[str, str] = {}
        with self._lock:
            conn, owned = self._open()
            try:
                for row in conn.execute("SELECT k, v FROM supernova_kv WHERE k LIKE 'god_wm:%' OR k LIKE 'god_meta_wm:%'").fetchall():
                    k_str = str(row["k"] or "")
                    v_str = str(row["v"] or "")
                    if k_str.startswith("god_wm:") and v_str.isdigit():
                        msg_wm_map[k_str[7:]] = int(v_str)
                    elif k_str.startswith("god_meta_wm:"):
                        meta_wm_map[k_str[12:]] = v_str
            finally:
                if owned:
                    conn.close()

        # 2) 完全在锁外拉取 collab_store 增量数据并组装待写入 doc 批次
        pending_batches: list[dict[str, Any]] = []
        for room in rooms:
            rid = str(room.get("id") or "")
            rname = str(room.get("name") or rid)[:80]
            pid = str(room.get("projectId") or "")
            wm_seq = 0 if force else msg_wm_map.get(rid, 0)
            docs: list[dict[str, Any]] = []

            try:
                msgs = collab_store.messages(rid, after=wm_seq, limit=max_msgs_per_room) or []
            except Exception:
                msgs = []
            max_seen = wm_seq
            for m in msgs:
                seq = int(m.get("seq") or 0)
                if seq > max_seen:
                    max_seen = seq
                step = str(m.get("step") or "").strip().lower()
                sender = str(m.get("sender") or "")
                if sender == "system" and step in ("thinking", "tool", "progress", "resume"):
                    continue
                txt = str(m.get("text") or "").strip()
                if len(txt) < 8:
                    continue
                ts = float(m.get("at") or m.get("ts") or time.time())
                imp = 0.8 if sender == "user" else (0.75 if step in ("final", "review", "synthesize") else 0.55)
                docs.append({
                    "doc_id": f"msg:{rid}:{seq}",
                    "room_id": rid,
                    "room_name": rname,
                    "project_id": pid,
                    "kind": "message",
                    "sender": sender or str(m.get("agentId") or ""),
                    "title": f"[{rname}] #{seq} {sender}",
                    "body": txt,
                    "pointer": f"room://{rid}#seq={seq}",
                    "importance": imp,
                    "updated_at": ts,
                })

            try:
                rmem = collab_store.get("room_memory", rid)
            except Exception:
                rmem = None
            try:
                runs = collab_store.runs(room_id=rid, limit=3) or []
            except Exception:
                runs = []
            meta_parts = [f"rm:{(rmem or {}).get('updatedAt') or 0}:{(rmem or {}).get('version') or 0}"]
            for r_it in runs:
                meta_parts.append(f"{r_it.get('id')}:{r_it.get('status')}:{r_it.get('updatedAt') or r_it.get('createdAt') or 0}:{len(r_it.get('results') or {})}")
            meta_sig = hashlib.sha1("|".join(meta_parts).encode("utf-8")).hexdigest()
            meta_changed = force or (meta_wm_map.get(rid) != meta_sig)

            if meta_changed:
                if isinstance(rmem, dict):
                    rmem_parts = []
                    if rmem.get("summary"):
                        rmem_parts.append("摘要: " + str(rmem["summary"]))
                    for fld, lbl in (("coreFacts", "核心事实"), ("decisions", "关键决策"), ("constraints", "约束"), ("risks", "风险"), ("openQuestions", "未决问题")):
                        vals = [str(x) for x in (rmem.get(fld) or []) if str(x).strip()]
                        if vals:
                            rmem_parts.append(f"{lbl}: " + "；".join(vals[:8]))
                    if rmem_parts:
                        docs.append({
                            "doc_id": f"rmem:{rid}",
                            "room_id": rid,
                            "room_name": rname,
                            "project_id": pid,
                            "kind": "room_memory",
                            "sender": "RoomMemory",
                            "title": f"[{rname}] 群聊长期记忆",
                            "body": "\n".join(rmem_parts),
                            "pointer": f"room_memory://{rid}",
                            "importance": 0.88,
                            "updated_at": float(rmem.get("updatedAt") or time.time()),
                        })

                for run_item in runs:
                    if run_item.get("status") not in ("completed", "awaiting_acceptance"):
                        continue
                    fin = str(run_item.get("final") or "").strip()
                    obj = str(run_item.get("objective") or "").strip()
                    if not fin:
                        continue
                    run_id = str(run_item.get("id") or "")
                    run_ts = float(run_item.get("updatedAt") or run_item.get("createdAt") or time.time())
                    docs.append({
                        "doc_id": f"run:{run_id}",
                        "room_id": rid,
                        "room_name": rname,
                        "project_id": pid,
                        "kind": "run_final",
                        "sender": "Lead",
                        "title": f"[{rname}] 任务结论: {_cut(obj, 70)}",
                        "body": f"目标：{obj}\n终局结论：{fin[:4000]}",
                        "pointer": f"run://{run_id}",
                        "importance": 0.92,
                        "updated_at": run_ts,
                    })
                    task_map = {str(t.get("id") or ""): t for t in (run_item.get("tasks") or []) if isinstance(t, dict)}
                    team_map = run_item.get("team") if isinstance(run_item.get("team"), dict) else {}
                    results_map = run_item.get("results") if isinstance(run_item.get("results"), dict) else {}
                    for tid, r_out in list(results_map.items())[:12]:
                        out_txt = str(r_out or "").strip()
                        if len(out_txt) < 16:
                            continue
                        t_info = task_map.get(str(tid)) or {}
                        eid = str(t_info.get("expertId") or "")
                        ename = str((team_map.get(eid) or {}).get("name") or eid or tid)
                        t_inst = _cut(t_info.get("instruction") or obj, 120)
                        docs.append({
                            "doc_id": f"res:{run_id}:{tid}",
                            "room_id": rid,
                            "room_name": rname,
                            "project_id": pid,
                            "kind": "research_result",
                            "sender": ename,
                            "title": f"[{rname}] 专家研究产出 ({ename}/{tid})",
                            "body": f"子任务：{t_inst}\n研究产出：{out_txt[:3500]}",
                            "pointer": f"run://{run_id}#task={tid}",
                            "importance": 0.86,
                            "updated_at": run_ts,
                        })
                    for p_idx, px in enumerate((run_item.get("peerExchanges") or [])[-8:], 1):
                        if not isinstance(px, dict):
                            continue
                        pq = str(px.get("question") or "").strip()
                        pa = str(px.get("answer") or "").strip()
                        if not pq and not pa:
                            continue
                        p_sender = f"{px.get('fromName') or ''}->{px.get('toName') or ''}"
                        docs.append({
                            "doc_id": f"peer:{run_id}:{p_idx}",
                            "room_id": rid,
                            "room_name": rname,
                            "project_id": pid,
                            "kind": "peer_exchange",
                            "sender": p_sender or "Peer",
                            "title": f"[{rname}] 专家互问核验 ({p_sender})",
                            "body": f"提问：{pq[:400]}\n核验回复：{pa[:2000]}",
                            "pointer": f"run://{run_id}#peer={p_idx}",
                            "importance": 0.82,
                            "updated_at": run_ts,
                        })

            if docs or max_seen > wm_seq or meta_changed:
                pending_batches.append({
                    "room_id": rid,
                    "max_seen": max_seen,
                    "wm_seq": wm_seq,
                    "meta_changed": meta_changed,
                    "meta_sig": meta_sig,
                    "docs": docs,
                })

        # 3) 仅对有实际变更的群，按单群短事务进锁写入
        indexed = 0
        for batch in pending_batches:
            rid = batch["room_id"]
            with self._lock:
                conn, owned = self._open()
                try:
                    for d in batch["docs"]:
                        self._upsert_god_doc_locked(conn, **d)
                        indexed += 1
                    now_ts = time.time()
                    if batch["max_seen"] > batch["wm_seq"]:
                        conn.execute(
                            "INSERT INTO supernova_kv (k, v, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v=CAST(MAX(CAST(COALESCE(supernova_kv.v,'0') AS INTEGER), CAST(excluded.v AS INTEGER)) AS TEXT), updated_at=excluded.updated_at",
                            (f"god_wm:{rid}", str(batch["max_seen"]), now_ts),
                        )
                    if batch["meta_changed"]:
                        conn.execute(
                            "INSERT INTO supernova_kv (k, v, updated_at) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                            (f"god_meta_wm:{rid}", batch["meta_sig"], now_ts),
                        )
                    conn.commit()
                finally:
                    if owned:
                        conn.close()
        self._last_sync_at = time.time()
        self._last_sync_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        return indexed

    def god_view_search(
        self,
        collab_store: Any,
        query: str,
        *,
        room_id: str = "",
        exclude_room_id: str = "",
        kind: str = "",
        limit: int = 8,
        sync_delta: bool = True,
    ) -> list[dict[str, Any]]:
        """上帝视角极速混合检索：先增量同步水位线，再 FTS5 BM25 + 重要度 + 时间衰减综合排序。"""
        if sync_delta and collab_store is not None:
            self.sync_room_god_view(collab_store, room_id=room_id)
        q_raw = str(query or "").strip()
        lim = max(1, min(20, int(limit or 8)))
        if not q_raw:
            return []
        and_expr, or_expr = _fts_expr_variants(q_raw)
        seen: set[str] = set()
        results: list[dict[str, Any]] = []
        now_ts = time.time()

        def _query_fts(expr: str) -> None:
            if not expr or len(results) >= lim * 2:
                return
            clauses = ["supernova_god_fts MATCH ?"]
            params: list[Any] = [expr]
            if room_id:
                clauses.append("d.room_id = ?")
                params.append(room_id)
            if exclude_room_id:
                clauses.append("d.room_id != ?")
                params.append(exclude_room_id)
            if kind:
                clauses.append("d.kind = ?")
                params.append(kind)
            params.append(lim * 2)
            sql = (
                "SELECT d.*, bm25(supernova_god_fts) AS rank "
                "FROM supernova_god_fts f JOIN supernova_god_docs d ON f.doc_id = d.doc_id "
                f"WHERE {' AND '.join(clauses)} ORDER BY rank ASC, d.updated_at DESC LIMIT ?"
            )
            try:
                for r in conn.execute(sql, params).fetchall():
                    did = r["doc_id"]
                    if did in seen:
                        continue
                    seen.add(did)
                    bm = max(0.1, -float(r["rank"] or 0.0))
                    imp = float(r["importance"] or 0.5)
                    upd = float(r["updated_at"] or now_ts)
                    score = round(bm * (1.0 + 0.35 * imp) * _recency_factor(upd, now_ts), 3)
                    results.append({
                        "docId": did,
                        "roomId": r["room_id"],
                        "roomName": r["room_name"],
                        "projectId": r["project_id"],
                        "kind": r["kind"],
                        "sender": r["sender"],
                        "title": r["title"],
                        "snippet": _cut(r["body"], 420),
                        "pointer": r["pointer"],
                        "importance": imp,
                        "updatedAt": upd,
                        "score": score,
                    })
            except sqlite3.OperationalError as exc:
                self._fts_errors += 1
                _LOG.warning("supernova_god_fts 查询异常: %s", exc)

        with self._lock:
            conn, owned = self._open()
            try:
                _query_fts(and_expr)
                _query_fts(or_expr)
                if len(results) < lim:
                    kw = f"%{q_raw[:40]}%"
                    clauses2 = [
                        "doc_id IN (SELECT doc_id FROM supernova_god_docs ORDER BY updated_at DESC LIMIT 1500)",
                        "(title LIKE ? OR body LIKE ?)",
                    ]
                    params2: list[Any] = [kw, kw]
                    if room_id:
                        clauses2.append("room_id = ?")
                        params2.append(room_id)
                    if exclude_room_id:
                        clauses2.append("room_id != ?")
                        params2.append(exclude_room_id)
                    if kind:
                        clauses2.append("kind = ?")
                        params2.append(kind)
                    params2.append(lim)
                    for r in conn.execute(f"SELECT * FROM supernova_god_docs WHERE {' AND '.join(clauses2)} ORDER BY updated_at DESC LIMIT ?", params2).fetchall():
                        did = r["doc_id"]
                        if did in seen:
                            continue
                        seen.add(did)
                        imp = float(r["importance"] or 0.5)
                        upd = float(r["updated_at"] or now_ts)
                        results.append({
                            "docId": did,
                            "roomId": r["room_id"],
                            "roomName": r["room_name"],
                            "projectId": r["project_id"],
                            "kind": r["kind"],
                            "sender": r["sender"],
                            "title": r["title"],
                            "snippet": _cut(r["body"], 420),
                            "pointer": r["pointer"],
                            "importance": imp,
                            "updatedAt": upd,
                            "score": round(0.12 * (1.0 + imp), 3),
                        })
            finally:
                if owned:
                    conn.close()
        results.sort(key=lambda x: x.get("score", 0.0), reverse=True)
        return results[:lim]

    def list_room_digests(self, collab_store: Any, *, room_id: str = "", limit: int = 15) -> list[dict[str, Any]]:
        """返回所有群聊（或指定群聊）的精简高密度摘要，绝不倾倒原始刷屏流水。"""
        if collab_store is None:
            return []
        try:
            rooms = [collab_store.get("room", room_id)] if room_id else list(collab_store.list("room", limit=200) or [])
        except Exception:
            return []
        rooms = [r for r in rooms if isinstance(r, dict) and r.get("id") and not r.get("archived")]
        rooms.sort(key=lambda r: float(r.get("updatedAt") or r.get("createdAt") or 0), reverse=True)
        lim = max(1, min(30, int(limit or 15)))
        digests: list[dict[str, Any]] = []
        for r in rooms[:lim]:
            rid = str(r["id"])
            rmem = collab_store.get("room_memory", rid) if hasattr(collab_store, "get") else None
            runs = collab_store.runs(room_id=rid, limit=2) if hasattr(collab_store, "runs") else []
            latest_run = runs[0] if runs else None
            digests.append({
                "roomId": rid,
                "roomName": str(r.get("name") or rid),
                "projectId": str(r.get("projectId") or ""),
                "memberCount": len(r.get("members") or []),
                "memorySummary": _cut((rmem or {}).get("summary") or "", 280),
                "keyDecisions": [str(x)[:120] for x in ((rmem or {}).get("decisions") or [])[:4]],
                "latestObjective": _cut((latest_run or {}).get("objective") or "", 160),
                "latestFinal": _cut((latest_run or {}).get("final") or "", 360) if room_id else _cut((latest_run or {}).get("final") or "", 160),
                "latestStatus": str((latest_run or {}).get("status") or ""),
                "updatedAt": float(r.get("updatedAt") or r.get("createdAt") or 0),
            })
        return digests

    # ── 提示词渲染与统计 ──────────────────────────────────────────────────────

    def render_core_prompt_block(self, max_chars: int = 1800) -> str:
        """渲染常驻上下文核心记忆与 Honcho 画像块（60s 缓存，空则不注入）。"""
        now = time.time()
        cache_key = f"core:{max_chars}"
        with self._lock:
            cached = self._prompt_cache.get(cache_key)
            if cached and (now - cached[0]) < 60.0:
                return cached[1]

        blocks = self.get_core_blocks()
        lines: list[str] = []
        for b in blocks:
            txt = _one_line(b.get("content") or "")
            if txt:
                lines.append(f"· {b['label']}：{txt}")
        fields = self.list_profile_fields()
        f_parts: list[str] = []
        f_len = 0
        for pf in fields:
            if len(f_parts) >= 10 or f_len >= 460:
                break
            if not pf.get("value"):
                continue
            if not pf.get("locked") and float(pf.get("confidence") or 0) < 0.4:
                continue
            item_s = f"{pf['label']}={_cut(_one_line(pf['value']), 50)}{'[锁]' if pf.get('locked') else ''}"
            f_parts.append(item_s)
            f_len += len(item_s) + 2
        if f_parts:
            lines.append("· 画像字段（[锁]为本人确认最高优先级）：" + "；".join(f_parts))

        if not lines:
            rendered = ""
        else:
            body = "\n".join(lines)
            if len(body) > max_chars - 80:
                body = body[: max(200, max_chars - 80)] + "…"
            rendered = "【Supernova 核心记忆｜跨群长期用户画像，与当前明确指令冲突时以当前为准】\n" + body + "\n【Supernova 核心记忆结束】"
        with self._lock:
            self._prompt_cache[cache_key] = (now, rendered)
        return rendered

    def list_change_log(self, limit: int = 40) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit or 40)))
        with self._lock:
            conn, owned = self._open()
            try:
                rows = conn.execute(
                    "SELECT id, entity_type, entity_id, action, before_json, after_json, reason, actor, created_at FROM supernova_change_log ORDER BY id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "entityType": r["entity_type"],
                        "entityId": r["entity_id"],
                        "action": r["action"],
                        "reason": r["reason"],
                        "actor": r["actor"],
                        "createdAt": float(r["created_at"] or 0.0),
                    }
                    for r in rows
                ]
            finally:
                if owned:
                    conn.close()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            conn, owned = self._open()
            try:
                core_chars = sum(int(r["c"] or 0) for r in conn.execute("SELECT length(content) AS c FROM supernova_core_blocks").fetchall())
                profile_cnt = int(conn.execute("SELECT count(*) FROM supernova_profile_fields").fetchone()[0])
                mem_active = int(conn.execute("SELECT count(*) FROM supernova_memories WHERE status='active' AND review_state='active'").fetchone()[0])
                mem_confirm = int(conn.execute("SELECT count(*) FROM supernova_memories WHERE review_state='needs_confirm'").fetchone()[0])
                god_docs = int(conn.execute("SELECT count(*) FROM supernova_god_docs").fetchone()[0])
                god_rooms = int(conn.execute("SELECT count(DISTINCT room_id) FROM supernova_god_docs").fetchone()[0])
                return {
                    "coreChars": core_chars,
                    "coreBudget": TOTAL_CORE_BUDGET,
                    "profileFields": profile_cnt,
                    "activeMemories": mem_active,
                    "pendingConfirm": mem_confirm,
                    "godDocs": god_docs,
                    "godRooms": god_rooms,
                    "degraded": self.degraded,
                    "lastSyncAt": self._last_sync_at,
                    "lastSyncMs": self._last_sync_ms,
                    "ftsErrors": self._fts_errors,
                }
            finally:
                if owned:
                    conn.close()

    def prune_old_data(
        self,
        *,
        god_msg_ttl_days: int = 90,
        max_msgs_per_room_kept: int = 400,
        change_log_ttl_days: int = 30,
        max_change_log_rows: int = 5000,
        distilled_kv_ttl_days: int = 30,
        active_room_ids: set[str] | None = None,
    ) -> dict[str, int]:
        """长效存储保留期清理：防止 god_docs / FTS5 / change_log / distilled_run KV 无限膨胀。"""
        now = time.time()
        msg_cutoff = now - max(1, int(god_msg_ttl_days)) * 86400.0
        chg_cutoff = now - max(1, int(change_log_ttl_days)) * 86400.0
        kv_cutoff = now - max(1, int(distilled_kv_ttl_days)) * 86400.0
        pruned_god = 0
        pruned_chg = 0
        pruned_kv = 0

        with self._lock:
            conn, owned = self._open()
            try:
                stale_ids: list[str] = [
                    str(r["doc_id"])
                    for r in conn.execute(
                        "SELECT doc_id FROM supernova_god_docs WHERE kind='message' AND updated_at < ?",
                        (msg_cutoff,),
                    ).fetchall()
                ]
                room_rows = conn.execute(
                    "SELECT room_id, count(*) AS c FROM supernova_god_docs WHERE kind='message' GROUP BY room_id HAVING c > ?",
                    (max(50, int(max_msgs_per_room_kept)),),
                ).fetchall()
                for rr in room_rows:
                    excess_rows = conn.execute(
                        "SELECT doc_id FROM supernova_god_docs WHERE kind='message' AND room_id=? ORDER BY updated_at DESC LIMIT -1 OFFSET ?",
                        (rr["room_id"], max(50, int(max_msgs_per_room_kept))),
                    ).fetchall()
                    stale_ids.extend(str(er["doc_id"]) for er in excess_rows)

                if active_room_ids is not None:
                    doc_rooms = [
                        str(r["room_id"])
                        for r in conn.execute("SELECT DISTINCT room_id FROM supernova_god_docs WHERE kind='message'").fetchall()
                    ]
                    dead_rooms = [rid for rid in doc_rooms if rid not in active_room_ids and not rid.startswith("_")]
                    for drid in dead_rooms:
                        drows = conn.execute(
                            "SELECT doc_id FROM supernova_god_docs WHERE kind='message' AND room_id=?",
                            (drid,),
                        ).fetchall()
                        stale_ids.extend(str(x["doc_id"]) for x in drows)

                stale_unique = list(dict.fromkeys(stale_ids))
                for i in range(0, len(stale_unique), 200):
                    chunk = stale_unique[i : i + 200]
                    ph = ",".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM supernova_god_docs WHERE doc_id IN ({ph})", chunk)
                    conn.execute(f"DELETE FROM supernova_god_fts WHERE doc_id IN ({ph})", chunk)
                pruned_god = len(stale_unique)

                c1 = conn.execute("DELETE FROM supernova_change_log WHERE created_at < ?", (chg_cutoff,)).rowcount or 0
                c2 = conn.execute(
                    "DELETE FROM supernova_change_log WHERE id NOT IN (SELECT id FROM supernova_change_log ORDER BY id DESC LIMIT ?)",
                    (max(200, int(max_change_log_rows)),),
                ).rowcount or 0
                pruned_chg = int(c1) + int(c2)

                c3 = conn.execute(
                    "DELETE FROM supernova_kv WHERE k LIKE 'distilled_run:%' AND updated_at < ?",
                    (kv_cutoff,),
                ).rowcount or 0
                pruned_kv = int(c3)
                conn.commit()
            finally:
                if owned:
                    conn.close()
        return {"prunedGodDocs": pruned_god, "prunedChangeLog": pruned_chg, "prunedDistilledKv": pruned_kv}


def get_supernova_brain(board: Any) -> SupernovaMemoryStore:
    path = _brain_db_path(board)
    key = f"{id(board)}:{path}" if path == ":memory:" else path
    with _BRAIN_LOCK:
        inst = _BRAIN_CACHE.get(key)
        if inst is None:
            inst = SupernovaMemoryStore(path)
            _BRAIN_CACHE[key] = inst
        return inst
