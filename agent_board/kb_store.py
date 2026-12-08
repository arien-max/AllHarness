"""Per-project & global lightweight Knowledge Base store (Markdown truth + SQLite FTS5 index)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import env_compat, kb_quality, security

CATEGORIES = (
    "user_habit",
    "hotspot",
    "backtest_workflow",
    "architecture_rule",
    "pitfall_fix",
    "episode",
)
STATUSES = ("active", "candidate", "stale", "archived")
GLOBAL_PROJECT = "_global"
MAX_SNAPSHOTS_PER_PROJECT = 30

_SAFE_KEY = re.compile(r"[^a-zA-Z0-9_.-]+")
_SLUG_STRIP = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def norm_project_key(value: str) -> str:
    raw = str(value or "").strip().strip("@").strip("/")
    if not raw or raw == GLOBAL_PROJECT:
        return GLOBAL_PROJECT if raw == GLOBAL_PROJECT else ""
    cleaned = _SAFE_KEY.sub("-", raw).strip("-.")[:48]
    return cleaned


def default_kb_root() -> Path:
    return Path.home() / ".allharness" / "kb"


def _config_path(state_dir: Path) -> Path:
    return Path(state_dir) / "kb_config.json"


def _valid_schedule_time(value: str) -> str:
    raw = str(value or "").strip()
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw)
    if not m:
        return "03:30"
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def _validate_storage_root(raw: str) -> Path:
    text = str(raw or "").strip()
    if not text or any(ord(ch) < 32 for ch in text):
        raise ValueError("知识库存储目录不能为空或包含控制字符")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError("知识库存储目录必须是绝对路径")
    resolved = path.resolve()
    if resolved == resolved.parent:
        raise ValueError("知识库存储目录不能直接设为磁盘根目录")
    resolved.mkdir(parents=True, exist_ok=True)
    probe = resolved / f".kb_write_probe_{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise ValueError(f"知识库目录不可写: {exc}") from exc
    return resolved


def load_kb_config(state_dir: Path) -> dict[str, Any]:
    default_root = str(default_kb_root())
    cfg: dict[str, Any] = {
        "storageRoot": default_root,
        "defaultStorageRoot": default_root,
        "envOverride": False,
        "scheduleEnabled": True,
        "scheduleTime": "03:30",
        "llmMode": "auto",
        "providerId": "",
        "maxTokensPerRun": 16000,
        "maxActiveEntries": 120,
        "mirrorToProjectRepo": False,
        "autonomyMode": "semi_auto",
        "autoEvolveEnabled": True,
        "autoEvolveCooldownSec": 300,
        "autoPromoteMinCorroborations": 2,
    }
    p = _config_path(state_dir)
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("storageRoot"), str) and raw["storageRoot"].strip():
                    cfg["storageRoot"] = raw["storageRoot"].strip()
                if "scheduleEnabled" in raw:
                    cfg["scheduleEnabled"] = bool(raw["scheduleEnabled"])
                if "scheduleTime" in raw:
                    cfg["scheduleTime"] = _valid_schedule_time(str(raw["scheduleTime"]))
                if raw.get("llmMode") in ("auto", "provider", "structural"):
                    cfg["llmMode"] = str(raw["llmMode"])
                if isinstance(raw.get("providerId"), str):
                    cfg["providerId"] = raw["providerId"].strip()
                if isinstance(raw.get("maxTokensPerRun"), int) and 2000 <= raw["maxTokensPerRun"] <= 120000:
                    cfg["maxTokensPerRun"] = raw["maxTokensPerRun"]
                if isinstance(raw.get("maxActiveEntries"), int) and 20 <= raw["maxActiveEntries"] <= 500:
                    cfg["maxActiveEntries"] = raw["maxActiveEntries"]
                if "mirrorToProjectRepo" in raw:
                    cfg["mirrorToProjectRepo"] = bool(raw["mirrorToProjectRepo"])
                if raw.get("autonomyMode") in ("supervised", "semi_auto", "full_auto"):
                    cfg["autonomyMode"] = str(raw["autonomyMode"])
                if "autoEvolveEnabled" in raw:
                    cfg["autoEvolveEnabled"] = bool(raw["autoEvolveEnabled"])
                if isinstance(raw.get("autoEvolveCooldownSec"), int) and 30 <= raw["autoEvolveCooldownSec"] <= 86400:
                    cfg["autoEvolveCooldownSec"] = raw["autoEvolveCooldownSec"]
                if isinstance(raw.get("autoPromoteMinCorroborations"), int) and 1 <= raw["autoPromoteMinCorroborations"] <= 5:
                    cfg["autoPromoteMinCorroborations"] = raw["autoPromoteMinCorroborations"]
        except Exception:
            pass
    env_root = str(os.environ.get("ALLHARNESS_KB_ROOT") or "").strip()
    if env_root:
        cfg["storageRoot"] = env_root
        cfg["envOverride"] = True
    return cfg


def _copy_kb_tree(src_root: Path, dst_root: Path) -> int:
    if not src_root.exists():
        return 0
    copied = 0
    for sub in (GLOBAL_PROJECT, "projects"):
        s_dir = src_root / sub
        if not s_dir.exists():
            continue
        for item in s_dir.rglob("*"):
            if item.is_dir():
                continue
            rel = item.relative_to(src_root)
            target = dst_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or item.stat().st_mtime > target.stat().st_mtime:
                shutil.copy2(item, target)
                copied += 1
    return copied


def save_kb_config(state_dir: Path, patch: dict[str, Any], *, migrate_existing: bool = False) -> dict[str, Any]:
    current = load_kb_config(state_dir)
    old_root = Path(current["storageRoot"]).expanduser()
    next_cfg = dict(current)
    if "storageRoot" in patch and patch["storageRoot"] is not None:
        validated = _validate_storage_root(str(patch["storageRoot"]))
        next_cfg["storageRoot"] = str(validated)
    if "scheduleEnabled" in patch:
        next_cfg["scheduleEnabled"] = bool(patch["scheduleEnabled"])
    if "scheduleTime" in patch:
        next_cfg["scheduleTime"] = _valid_schedule_time(str(patch["scheduleTime"]))
    if patch.get("llmMode") in ("auto", "provider", "structural"):
        next_cfg["llmMode"] = str(patch["llmMode"])
    if "providerId" in patch:
        next_cfg["providerId"] = str(patch["providerId"] or "").strip()[:80]
    if "maxTokensPerRun" in patch:
        try:
            val = int(patch["maxTokensPerRun"])
            next_cfg["maxTokensPerRun"] = max(2000, min(120000, val))
        except (TypeError, ValueError):
            pass
    if "maxActiveEntries" in patch:
        try:
            val = int(patch["maxActiveEntries"])
            next_cfg["maxActiveEntries"] = max(20, min(500, val))
        except (TypeError, ValueError):
            pass
    if "mirrorToProjectRepo" in patch:
        next_cfg["mirrorToProjectRepo"] = bool(patch["mirrorToProjectRepo"])
    if patch.get("autonomyMode") in ("supervised", "semi_auto", "full_auto"):
        next_cfg["autonomyMode"] = str(patch["autonomyMode"])
    if "autoEvolveEnabled" in patch:
        next_cfg["autoEvolveEnabled"] = bool(patch["autoEvolveEnabled"])
    if "autoEvolveCooldownSec" in patch:
        try:
            next_cfg["autoEvolveCooldownSec"] = max(30, min(86400, int(patch["autoEvolveCooldownSec"])))
        except (TypeError, ValueError):
            pass
    if "autoPromoteMinCorroborations" in patch:
        try:
            next_cfg["autoPromoteMinCorroborations"] = max(1, min(5, int(patch["autoPromoteMinCorroborations"])))
        except (TypeError, ValueError):
            pass

    persisted = {
        k: next_cfg[k]
        for k in (
            "storageRoot",
            "scheduleEnabled",
            "scheduleTime",
            "llmMode",
            "providerId",
            "maxTokensPerRun",
            "maxActiveEntries",
            "mirrorToProjectRepo",
            "autonomyMode",
            "autoEvolveEnabled",
            "autoEvolveCooldownSec",
            "autoPromoteMinCorroborations",
        )
    }
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    security.write_private_text(_config_path(state_dir), json.dumps(persisted, ensure_ascii=False, indent=2) + "\n")

    new_root = Path(next_cfg["storageRoot"]).expanduser().resolve()
    new_root.mkdir(parents=True, exist_ok=True)
    migrated_files = 0
    if migrate_existing and old_root.exists() and old_root.resolve() != new_root:
        migrated_files = _copy_kb_tree(old_root.resolve(), new_root)
    next_cfg["migratedFiles"] = migrated_files
    return load_kb_config(state_dir) | {"migratedFiles": migrated_files}


def _slug(title: str) -> str:
    cleaned = _SLUG_STRIP.sub("-", str(title or "").strip()).strip("-_")
    return (cleaned[:40] or "entry").lower()


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str):
        return [s.strip() for s in re.split(r"[,;\n]+", value) if s.strip()]
    return []


def _serialize_markdown(entry: dict[str, Any]) -> str:
    meta_lines = [
        "---",
        f"id: {json.dumps(entry['id'], ensure_ascii=False)}",
        f"scope: {json.dumps(entry['scope'], ensure_ascii=False)}",
        f"project_key: {json.dumps(entry['projectKey'], ensure_ascii=False)}",
        f"category: {json.dumps(entry['category'], ensure_ascii=False)}",
        f"title: {json.dumps(entry['title'], ensure_ascii=False)}",
        f"summary: {json.dumps(entry['summary'], ensure_ascii=False)}",
        f"tags: {json.dumps(entry.get('tags') or [], ensure_ascii=False)}",
        f"file_refs: {json.dumps(entry.get('fileRefs') or [], ensure_ascii=False)}",
        f"evidence: {json.dumps(entry.get('evidence') or [], ensure_ascii=False)}",
        f"status: {json.dumps(entry['status'], ensure_ascii=False)}",
        f"pinned: {'true' if entry.get('pinned') else 'false'}",
        f"confidence: {round(float(entry.get('confidence', 0.7)), 4)}",
        f"hit_count: {int(entry.get('hitCount', 0))}",
        f"useful_count: {int(entry.get('usefulCount', 0))}",
        f"stale_count: {int(entry.get('staleCount', 0))}",
        f"source_harness: {json.dumps(entry.get('sourceHarness') or '', ensure_ascii=False)}",
        f"source_actor: {json.dumps(entry.get('sourceActor') or '', ensure_ascii=False)}",
        f"git_head: {json.dumps(entry.get('gitHead') or '', ensure_ascii=False)}",
        f"valid_from: {json.dumps(entry.get('validFrom') or '', ensure_ascii=False)}",
        f"valid_to: {json.dumps(entry.get('validTo') or '', ensure_ascii=False)}",
        f"superseded_by: {json.dumps(entry.get('supersededBy') or '', ensure_ascii=False)}",
        f"freshness: {json.dumps(entry.get('freshness') or 'fresh', ensure_ascii=False)}",
        f"stale_reason: {json.dumps(entry.get('staleReason') or '', ensure_ascii=False)}",
        f"verified_at: {json.dumps(entry.get('verifiedAt') or '', ensure_ascii=False)}",
        f"created_at: {json.dumps(entry.get('createdAt') or '', ensure_ascii=False)}",
        f"updated_at: {json.dumps(entry.get('updatedAt') or '', ensure_ascii=False)}",
        "---",
        "",
        f"# {entry['title']}",
        "",
        f"> {entry['summary']}",
        "",
        (entry.get("body") or "").strip(),
        "",
    ]
    return "\n".join(meta_lines)


def _parse_markdown(text: str, md_path: Path) -> dict[str, Any] | None:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return None
    parts = re.split(r"\r?\n---\r?\n", text[4:], maxsplit=1)
    if len(parts) != 2:
        return None
    header_raw, content_raw = parts
    meta: dict[str, Any] = {}
    for line in header_raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val_raw = v.strip()
        if val_raw in ("true", "false"):
            meta[key] = val_raw == "true"
        else:
            try:
                meta[key] = json.loads(val_raw)
            except Exception:
                meta[key] = val_raw
    body_lines = content_raw.strip().splitlines()
    if body_lines and body_lines[0].startswith("# "):
        body_lines = body_lines[1:]
    while body_lines and not body_lines[0].strip():
        body_lines = body_lines[1:]
    if body_lines and body_lines[0].startswith("> "):
        body_lines = body_lines[1:]
    while body_lines and not body_lines[0].strip():
        body_lines = body_lines[1:]
    body = "\n".join(body_lines).strip()
    eid = str(meta.get("id") or "").strip()
    title = str(meta.get("title") or "").strip()
    if not eid or not title:
        return None
    scope = "global" if meta.get("scope") == "global" or meta.get("project_key") == GLOBAL_PROJECT else "project"
    proj = GLOBAL_PROJECT if scope == "global" else (norm_project_key(str(meta.get("project_key") or "")) or GLOBAL_PROJECT)
    cat = str(meta.get("category") or "architecture_rule")
    if cat not in CATEGORIES:
        cat = "architecture_rule"
    status = str(meta.get("status") or "active")
    if status not in STATUSES:
        status = "active"
    return {
        "id": eid,
        "scope": scope,
        "projectKey": proj,
        "category": cat,
        "title": title,
        "summary": str(meta.get("summary") or title)[:240],
        "body": body,
        "tags": _as_list(meta.get("tags")),
        "fileRefs": _as_list(meta.get("file_refs")),
        "evidence": _as_list(meta.get("evidence")),
        "status": status,
        "pinned": bool(meta.get("pinned", False)),
        "confidence": float(meta.get("confidence", 0.75) or 0.75),
        "hitCount": int(meta.get("hit_count", 0) or 0),
        "usefulCount": int(meta.get("useful_count", 0) or 0),
        "staleCount": int(meta.get("stale_count", 0) or 0),
        "sourceHarness": str(meta.get("source_harness") or ""),
        "sourceActor": str(meta.get("source_actor") or ""),
        "gitHead": str(meta.get("git_head") or ""),
        "validFrom": str(meta.get("valid_from") or ""),
        "validTo": str(meta.get("valid_to") or ""),
        "supersededBy": str(meta.get("superseded_by") or ""),
        "freshness": str(meta.get("freshness") or ("stale" if status == "stale" else "fresh")),
        "staleReason": str(meta.get("stale_reason") or ""),
        "verifiedAt": str(meta.get("verified_at") or ""),
        "createdAt": str(meta.get("created_at") or _now_iso()),
        "updatedAt": str(meta.get("updated_at") or _now_iso()),
        "mdPath": str(md_path),
    }


class KbStore:
    """Thread-safe Markdown + SQLite WAL/FTS5 store for AllHarness Knowledge Base."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / GLOBAL_PROJECT).mkdir(parents=True, exist_ok=True)
        (self.root / "projects").mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / ".kb_index.db"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                CREATE TABLE IF NOT EXISTS kb_entries (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    project_key TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    body TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    file_refs_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 0.7,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    useful_count INTEGER NOT NULL DEFAULT 0,
                    stale_count INTEGER NOT NULL DEFAULT 0,
                    source_harness TEXT NOT NULL DEFAULT '',
                    source_actor TEXT NOT NULL DEFAULT '',
                    git_head TEXT NOT NULL DEFAULT '',
                    valid_from TEXT NOT NULL DEFAULT '',
                    valid_to TEXT NOT NULL DEFAULT '',
                    superseded_by TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL DEFAULT '',
                    md_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_hit_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_kb_proj_status ON kb_entries(project_key, status, category);
                CREATE INDEX IF NOT EXISTS idx_kb_updated ON kb_entries(updated_at DESC);
                CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts_code USING fts5(
                    entry_id UNINDEXED,
                    project_key UNINDEXED,
                    title,
                    summary,
                    body,
                    tags,
                    file_refs,
                    tokenize='unicode61'
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts_cjk USING fts5(
                    entry_id UNINDEXED,
                    project_key UNINDEXED,
                    title,
                    summary,
                    body,
                    tags,
                    tokenize='trigram'
                );
                CREATE TABLE IF NOT EXISTS kb_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_key TEXT NOT NULL,
                    entry_id TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT '',
                    harness TEXT NOT NULL DEFAULT '',
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kb_curate_runs (
                    run_id TEXT PRIMARY KEY,
                    project_key TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    stats_json TEXT NOT NULL DEFAULT '{}',
                    diff_summary TEXT NOT NULL DEFAULT '',
                    snapshot_id TEXT NOT NULL DEFAULT '',
                    token_usage_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS kb_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_key TEXT NOT NULL,
                    src_id TEXT NOT NULL,
                    dst_id TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    origin TEXT NOT NULL DEFAULT 'auto',
                    created_at TEXT NOT NULL,
                    invalid_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_kb_links_src ON kb_links(project_key, src_id);
                CREATE INDEX IF NOT EXISTS idx_kb_links_dst ON kb_links(project_key, dst_id);
                CREATE TABLE IF NOT EXISTS kb_queries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_key TEXT NOT NULL,
                    q TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_queries_proj ON kb_queries(project_key, created_at DESC);
                CREATE TABLE IF NOT EXISTS kb_gap_resolutions (
                    project_key TEXT NOT NULL,
                    q_norm TEXT NOT NULL,
                    raw_query TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    entry_id TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    actor TEXT NOT NULL DEFAULT '',
                    resolved_at TEXT NOT NULL,
                    PRIMARY KEY (project_key, q_norm)
                );
                """
            )
            existing_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(kb_entries)").fetchall()}
            for col_name, col_def in (
                ("freshness", "TEXT NOT NULL DEFAULT 'fresh'"),
                ("stale_reason", "TEXT NOT NULL DEFAULT ''"),
                ("verified_at", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE kb_entries ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def project_dir(self, project_key: str) -> Path:
        if project_key == GLOBAL_PROJECT:
            return self.root / GLOBAL_PROJECT
        key = norm_project_key(project_key) or GLOBAL_PROJECT
        if key == GLOBAL_PROJECT:
            return self.root / GLOBAL_PROJECT
        return self.root / "projects" / key

    def _entry_md_path(self, entry: dict[str, Any]) -> Path:
        base = self.project_dir(entry["projectKey"])
        if entry["status"] == "archived":
            folder = base / "archive"
        else:
            folder = base / entry["category"]
        return folder / f"{_slug(entry['title'])}-{entry['id']}.md"

    def _row_to_entry(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "scope": row["scope"],
            "projectKey": row["project_key"],
            "category": row["category"],
            "title": row["title"],
            "summary": row["summary"],
            "body": row["body"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "fileRefs": json.loads(row["file_refs_json"] or "[]"),
            "evidence": json.loads(row["evidence_json"] or "[]"),
            "status": row["status"],
            "pinned": bool(row["pinned"]),
            "confidence": float(row["confidence"]),
            "hitCount": int(row["hit_count"]),
            "usefulCount": int(row["useful_count"]),
            "staleCount": int(row["stale_count"]),
            "sourceHarness": row["source_harness"],
            "sourceActor": row["source_actor"],
            "gitHead": row["git_head"],
            "validFrom": row["valid_from"],
            "validTo": row["valid_to"],
            "supersededBy": row["superseded_by"],
            "freshness": row["freshness"] if "freshness" in row.keys() else ("stale" if row["status"] == "stale" else "fresh"),
            "staleReason": row["stale_reason"] if "stale_reason" in row.keys() else "",
            "verifiedAt": row["verified_at"] if "verified_at" in row.keys() else "",
            "contentHash": row["content_hash"],
            "mdPath": row["md_path"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "lastHitAt": row["last_hit_at"],
        }

    def _write_md_atomic(self, entry: dict[str, Any], old_path: str = "") -> Path:
        target = self._entry_md_path(entry)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".md.tmp")
        tmp.write_text(_serialize_markdown(entry), encoding="utf-8")
        os.replace(tmp, target)
        if old_path:
            old = Path(old_path)
            try:
                if old.exists() and old.resolve() != target.resolve():
                    old.unlink(missing_ok=True)
            except OSError:
                pass
        return target

    def _sync_fts(self, entry: dict[str, Any]) -> None:
        eid = entry["id"]
        self._conn.execute("DELETE FROM kb_fts_code WHERE entry_id = ?", (eid,))
        self._conn.execute("DELETE FROM kb_fts_cjk WHERE entry_id = ?", (eid,))
        if entry["status"] == "archived":
            return
        tags_txt = " ".join(entry.get("tags") or [])
        refs_txt = " ".join(entry.get("fileRefs") or [])
        self._conn.execute(
            "INSERT INTO kb_fts_code(entry_id, project_key, title, summary, body, tags, file_refs) VALUES (?,?,?,?,?,?,?)",
            (eid, entry["projectKey"], entry["title"], entry["summary"], entry["body"], tags_txt, refs_txt),
        )
        self._conn.execute(
            "INSERT INTO kb_fts_cjk(entry_id, project_key, title, summary, body, tags) VALUES (?,?,?,?,?,?)",
            (eid, entry["projectKey"], entry["title"], entry["summary"], entry["body"], tags_txt),
        )

    def _refresh_index_md(self, project_key: str) -> None:
        pdir = self.project_dir(project_key)
        pdir.mkdir(parents=True, exist_ok=True)
        rows = self.list_entries(project_key=project_key, exclude_statuses=("archived",), limit=500)
        lines = [
            f"# Knowledge Index · {project_key}",
            "",
            f"> Updated at {_now_iso()} · {len(rows)} entries",
            "",
        ]
        for cat in CATEGORIES:
            items = [r for r in rows if r["category"] == cat and r["status"] != "archived"]
            if not items:
                continue
            lines.append(f"## {cat}")
            for it in items:
                pin_tag = " [PIN]" if it["pinned"] else ""
                st_tag = f" ({it['status']})" if it["status"] != "active" else ""
                lines.append(f"- `{it['id']}`{pin_tag}{st_tag} **{it['title']}** — {it['summary']}")
            lines.append("")
        (pdir / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")

    def log_event(self, project_key: str, action: str, *, entry_id: str = "", actor: str = "", harness: str = "", detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO kb_events(project_key, entry_id, action, actor, harness, detail_json, created_at) VALUES (?,?,?,?,?,?,?)",
                (project_key, entry_id, action, actor, harness, json.dumps(detail or {}, ensure_ascii=False), _now_iso()),
            )
            self._conn.commit()

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM kb_entries WHERE id = ?", (str(entry_id or ""),)).fetchone()
            return self._row_to_entry(row) if row else None

    def get_entries_by_ids(self, entry_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Batch-fetch entries by ID to avoid N+1 SQLite queries."""
        clean = [str(x).strip() for x in (entry_ids or []) if str(x or "").strip()]
        if not clean:
            return {}
        uniq = list(dict.fromkeys(clean))
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for i in range(0, len(uniq), 200):
                chunk = uniq[i : i + 200]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT * FROM kb_entries WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    ent = self._row_to_entry(r)
                    out[ent["id"]] = ent
        return out

    def count_entries_by_status(self, project_key: str) -> dict[str, int]:
        """Accurate SQL count of active/curatedActive/candidate/stale/archived/episode."""
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        counts = {"active": 0, "curatedActive": 0, "candidate": 0, "stale": 0, "archived": 0, "episode": 0}
        with self._lock:
            rows = self._conn.execute(
                "SELECT category, status, source_harness, COUNT(*) AS cnt "
                "FROM kb_entries WHERE project_key = ? GROUP BY category, status, source_harness",
                (proj,),
            ).fetchall()
            for r in rows:
                cnt = int(r["cnt"] or 0)
                st = str(r["status"] or "active")
                cat = str(r["category"] or "")
                sh = str(r["source_harness"] or "")
                if cat == "episode":
                    if st != "archived":
                        counts["episode"] += cnt
                    else:
                        counts["archived"] += cnt
                else:
                    counts[st] = counts.get(st, 0) + cnt
                    if st == "active" and sh != "wiki":
                        counts["curatedActive"] += cnt
        return counts

    def list_project_keys(self) -> list[str]:
        """List all project keys present in DB or filesystem (excluding _global)."""
        keys: set[str] = set()
        with self._lock:
            for r in self._conn.execute("SELECT DISTINCT project_key FROM kb_entries").fetchall():
                pk = str(r["project_key"] or "").strip()
                if pk and pk != GLOBAL_PROJECT:
                    keys.add(pk)
        proj_root = self.root / "projects"
        if proj_root.exists():
            for d in proj_root.iterdir():
                if d.is_dir() and d.name != GLOBAL_PROJECT:
                    keys.add(d.name)
        return sorted(keys)

    def prune_ghost_projects(
        self,
        keep_projects: set[str],
        *,
        dry_run: bool = False,
        actor: str = "operator",
    ) -> dict[str, Any]:
        """Identify and optionally remove empty/archived/test-leak ghost project directories & rows."""
        keep = {norm_project_key(k) or k for k in (keep_projects or set()) if k}
        keep.add(GLOBAL_PROJECT)
        leak_re = re.compile(r"^(?:demo[-_]?proj(?:ect)?|demo[-_]?repo|repo|workspace|acme-cloud-api|Alpha-App|tmp[a-z0-9_]+|other[-_]?proj)$", re.IGNORECASE)
        candidates: list[dict[str, Any]] = []
        pruned: list[str] = []
        with self._lock:
            for pk in self.list_project_keys():
                if pk in keep:
                    continue
                rows = self._conn.execute(
                    "SELECT id, status, pinned FROM kb_entries WHERE project_key = ?",
                    (pk,),
                ).fetchall()
                has_pinned = any(bool(r["pinned"]) for r in rows)
                if has_pinned:
                    continue
                non_archived = sum(1 for r in rows if str(r["status"] or "") != "archived")
                is_leak_name = bool(leak_re.match(pk))
                if len(rows) == 0 or non_archived == 0 or is_leak_name:
                    reason = "测试泄漏幽灵项目" if is_leak_name else ("空项目目录" if len(rows) == 0 else "全量已归档项目")
                    candidates.append({"projectKey": pk, "totalEntries": len(rows), "activeEntries": non_archived, "reason": reason})
                    if not dry_run:
                        self._conn.execute("DELETE FROM kb_fts_code WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_fts_cjk WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_entries WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_links WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_queries WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_gap_resolutions WHERE project_key = ?", (pk,))
                        self._conn.execute("DELETE FROM kb_events WHERE project_key = ?", (pk,))
                        pdir = self.project_dir(pk)
                        if pdir.exists():
                            shutil.rmtree(pdir, ignore_errors=True)
                        pruned.append(pk)
            if not dry_run and pruned:
                self._conn.commit()
        if not dry_run and pruned:
            self.log_event(GLOBAL_PROJECT, "prune_ghost_projects", actor=actor, harness="govern", detail={"pruned": pruned})
        return {"ok": True, "dryRun": dry_run, "candidates": candidates, "pruned": pruned, "count": len(candidates if dry_run else pruned)}

    def list_graph_snapshot(
        self,
        project_key: str,
        *,
        node_limit: int = 300,
        edge_limit: int = 1000,
    ) -> dict[str, Any]:
        """Return lightweight graph nodes & edges without reading full entry bodies."""
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        nlim = max(1, min(1000, int(node_limit)))
        elim = max(1, min(2000, int(edge_limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, title, summary, category, status, freshness, pinned, hit_count,
                       tags_json, file_refs_json, updated_at
                FROM kb_entries
                WHERE project_key = ? AND status != 'archived'
                ORDER BY pinned DESC, updated_at DESC
                LIMIT ?
                """,
                (proj, nlim + 1),
            ).fetchall()
            truncated = len(rows) > nlim
            rows = rows[:nlim]
            node_ids: set[str] = set()
            nodes: list[dict[str, Any]] = []
            for r in rows:
                eid = r["id"]
                node_ids.add(eid)
                tags = json.loads(r["tags_json"] or "[]")
                refs = json.loads(r["file_refs_json"] or "[]")
                nodes.append(
                    {
                        "id": eid,
                        "title": r["title"],
                        "summary": str(r["summary"] or "")[:140],
                        "category": r["category"],
                        "status": r["status"],
                        "freshness": r["freshness"] or "fresh",
                        "pinned": bool(r["pinned"]),
                        "hitCount": int(r["hit_count"] or 0),
                        "tags": list(tags)[:4],
                        "fileRefsCount": len(refs),
                        "updatedAt": str(r["updated_at"] or ""),
                    }
                )
            link_rows = self._conn.execute(
                """
                SELECT src_id, dst_id, rel, weight
                FROM kb_links
                WHERE project_key = ? AND (invalid_at = '' OR invalid_at IS NULL)
                ORDER BY id DESC
                LIMIT ?
                """,
                (proj, elim),
            ).fetchall()
            edges = [
                {"from": lr["src_id"], "to": lr["dst_id"], "rel": lr["rel"], "weight": float(lr["weight"])}
                for lr in link_rows
                if lr["src_id"] in node_ids and lr["dst_id"] in node_ids
            ]
            return {"nodes": nodes, "edges": edges, "truncated": truncated}

    def list_entries(
        self,
        *,
        project_key: str = "",
        category: str = "",
        status: str = "",
        include_global: bool = False,
        exclude_categories: tuple[str, ...] | list[str] = (),
        exclude_statuses: tuple[str, ...] | list[str] = (),
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if project_key:
                if include_global and project_key != GLOBAL_PROJECT:
                    clauses.append("project_key IN (?, ?)")
                    params.extend([project_key, GLOBAL_PROJECT])
                else:
                    clauses.append("project_key = ?")
                    params.append(project_key)
            if category:
                clauses.append("category = ?")
                params.append(category)
            excl = [str(c).strip() for c in (exclude_categories or ()) if str(c).strip()]
            if excl:
                placeholders = ",".join("?" for _ in excl)
                clauses.append(f"category NOT IN ({placeholders})")
                params.extend(excl)
            if status:
                clauses.append("status = ?")
                params.append(status)
            excl_st = [str(s).strip() for s in (exclude_statuses or ()) if str(s).strip()]
            if excl_st:
                placeholders_st = ",".join("?" for _ in excl_st)
                clauses.append(f"status NOT IN ({placeholders_st})")
                params.extend(excl_st)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            sql = f"SELECT * FROM kb_entries {where} ORDER BY pinned DESC, updated_at DESC LIMIT ?"
            params.append(max(1, min(5000, int(limit))))
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_entry(r) for r in rows]

    def upsert_entry(
        self,
        payload: dict[str, Any],
        *,
        actor: str = "",
        harness: str = "",
        reason: str = "upsert",
        allow_pinned_override: bool = False,
        refresh_index: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            eid = str(payload.get("id") or "").strip() or f"kb-{uuid.uuid4().hex[:10]}"
            existing = self.get_entry(eid)
            if existing and existing["pinned"] and not allow_pinned_override:
                raise PermissionError(f"条目 {eid} 已被人工 Pin 锁定，禁止自动覆盖")

            scope = "global" if payload.get("scope") == "global" or payload.get("projectKey") == GLOBAL_PROJECT else "project"
            proj = GLOBAL_PROJECT if scope == "global" else (norm_project_key(str(payload.get("projectKey") or "")) or GLOBAL_PROJECT)
            if proj == GLOBAL_PROJECT:
                scope = "global"
            cat = str(payload.get("category") or (existing["category"] if existing else "architecture_rule"))
            if cat not in CATEGORIES:
                cat = "architecture_rule"
            status = str(payload.get("status") or (existing["status"] if existing else "active"))
            if status not in STATUSES:
                status = "active"
            now = _now_iso()
            title = kb_quality.normalize_single_line(
                payload.get("title") or (existing["title"] if existing else ""),
                120,
            )
            if not title:
                raise ValueError("知识卡标题不能为空")
            summary = kb_quality.normalize_single_line(
                payload.get("summary") or (existing["summary"] if existing else title),
                240,
            )
            body_limit = 4000 if cat == "episode" else 2400
            body = str(payload.get("body") if "body" in payload else (existing["body"] if existing else summary)).strip()[:body_limit]
            entry = {
                "id": eid,
                "scope": scope,
                "projectKey": proj,
                "category": cat,
                "title": title,
                "summary": summary,
                "body": body,
                "tags": _as_list(payload["tags"]) if "tags" in payload else (existing["tags"] if existing else []),
                "fileRefs": _as_list(payload["fileRefs"]) if "fileRefs" in payload else (existing["fileRefs"] if existing else []),
                "evidence": _as_list(payload["evidence"]) if "evidence" in payload else (existing["evidence"] if existing else []),
                "status": status,
                "pinned": bool(payload["pinned"]) if "pinned" in payload else (existing["pinned"] if existing else False),
                "confidence": max(0.05, min(0.99, float(payload.get("confidence", existing["confidence"] if existing else 0.75)))),
                "hitCount": int(payload.get("hitCount", existing["hitCount"] if existing else 0)),
                "usefulCount": int(payload.get("usefulCount", existing["usefulCount"] if existing else 0)),
                "staleCount": int(payload.get("staleCount", existing["staleCount"] if existing else 0)),
                "sourceHarness": str(payload.get("sourceHarness") or harness or (existing["sourceHarness"] if existing else "")),
                "sourceActor": str(payload.get("sourceActor") or actor or (existing["sourceActor"] if existing else "")),
                "gitHead": str(payload.get("gitHead") or (existing["gitHead"] if existing else "")),
                "validFrom": str(payload.get("validFrom") or (existing["validFrom"] if existing else now)),
                "validTo": str(payload.get("validTo") or (existing["validTo"] if existing else "")),
                "supersededBy": str(payload["supersededBy"] if "supersededBy" in payload else (existing["supersededBy"] if existing else "")),
                "freshness": str(payload.get("freshness") or (existing.get("freshness") if existing else ("stale" if status == "stale" else "fresh"))),
                "staleReason": str(payload["staleReason"] if "staleReason" in payload else (existing.get("staleReason") if existing else "")),
                "verifiedAt": str(payload.get("verifiedAt") or (existing.get("verifiedAt") if existing else now)),
                "createdAt": existing["createdAt"] if existing else str(payload.get("createdAt") or now),
                "updatedAt": str(payload.get("updatedAt") or now),
                "lastHitAt": str(payload.get("lastHitAt") or (existing["lastHitAt"] if existing else "")),
            }
            content_hash = hashlib.sha256(
                json.dumps([entry["title"], entry["summary"], entry["body"], entry["status"], entry["tags"], entry["fileRefs"]], ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            entry["contentHash"] = content_hash
            md_target = self._entry_md_path(entry)
            old_md_path = existing["mdPath"] if existing else ""
            entry["mdPath"] = str(md_target)
            try:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO kb_entries (
                        id, scope, project_key, category, title, summary, body,
                        tags_json, file_refs_json, evidence_json, status, pinned,
                        confidence, hit_count, useful_count, stale_count,
                        source_harness, source_actor, git_head, valid_from, valid_to,
                        superseded_by, freshness, stale_reason, verified_at,
                        content_hash, md_path, created_at, updated_at, last_hit_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        entry["id"], entry["scope"], entry["projectKey"], entry["category"],
                        entry["title"], entry["summary"], entry["body"],
                        json.dumps(entry["tags"], ensure_ascii=False),
                        json.dumps(entry["fileRefs"], ensure_ascii=False),
                        json.dumps(entry["evidence"], ensure_ascii=False),
                        entry["status"], 1 if entry["pinned"] else 0,
                        entry["confidence"], entry["hitCount"], entry["usefulCount"], entry["staleCount"],
                        entry["sourceHarness"], entry["sourceActor"], entry["gitHead"],
                        entry["validFrom"], entry["validTo"], entry["supersededBy"],
                        entry["freshness"], entry["staleReason"], entry["verifiedAt"],
                        entry["contentHash"], entry["mdPath"], entry["createdAt"], entry["updatedAt"], entry["lastHitAt"],
                    ),
                )
                self._sync_fts(entry)
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                raise
            md_path = self._write_md_atomic(entry, old_md_path)
            entry["mdPath"] = str(md_path)
            if refresh_index:
                self._refresh_index_md(entry["projectKey"])
            self.log_event(entry["projectKey"], reason, entry_id=entry["id"], actor=actor, harness=harness, detail={"status": entry["status"], "category": entry["category"]})
            return entry

    def refresh_index(self, project_key: str) -> None:
        """Public wrapper to rebuild INDEX.md for a project."""
        with self._lock:
            self._refresh_index_md(norm_project_key(project_key) or GLOBAL_PROJECT)

    def add_tag(self, entry_id: str, tag: str) -> bool:
        """Safely append a single tag without modifying pinned or body fields."""
        clean_tag = str(tag or "").strip()[:40]
        if not clean_tag:
            return False
        with self._lock:
            existing = self.get_entry(entry_id)
            if not existing:
                return False
            tags = list(existing.get("tags") or [])
            if clean_tag in tags:
                return False
            tags = (tags + [clean_tag])[:20]
            now = _now_iso()
            updated = {**existing, "tags": tags, "updatedAt": now}
            try:
                self._conn.execute(
                    "UPDATE kb_entries SET tags_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(tags, ensure_ascii=False), now, entry_id),
                )
                self._sync_fts(updated)
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                raise
            self._write_md_atomic(updated, existing.get("mdPath") or "")
            return True

    def delete_entry(self, entry_id: str, *, actor: str = "", harness: str = "") -> bool:
        with self._lock:
            existing = self.get_entry(entry_id)
            if not existing:
                return False
            self._conn.execute("DELETE FROM kb_entries WHERE id = ?", (entry_id,))
            self._conn.execute("DELETE FROM kb_fts_code WHERE entry_id = ?", (entry_id,))
            self._conn.execute("DELETE FROM kb_fts_cjk WHERE entry_id = ?", (entry_id,))
            self._conn.execute("DELETE FROM kb_links WHERE src_id = ? OR dst_id = ?", (entry_id, entry_id))
            self._conn.commit()
            if existing.get("mdPath"):
                try:
                    Path(existing["mdPath"]).unlink(missing_ok=True)
                except OSError:
                    pass
            self._refresh_index_md(existing["projectKey"])
            self.log_event(existing["projectKey"], "delete", entry_id=entry_id, actor=actor, harness=harness)
            return True

    def record_hits(self, entry_ids: list[str]) -> None:
        if not entry_ids:
            return
        now = _now_iso()
        with self._lock:
            for eid in entry_ids:
                self._conn.execute(
                    "UPDATE kb_entries SET hit_count = hit_count + 1, last_hit_at = ? WHERE id = ?",
                    (now, eid),
                )
            self._conn.commit()

    def rebuild_index_from_markdown(self) -> dict[str, Any]:
        with self._lock:
            self._conn.execute("DELETE FROM kb_entries")
            self._conn.execute("DELETE FROM kb_fts_code")
            self._conn.execute("DELETE FROM kb_fts_cjk")
            self._conn.commit()
            loaded = 0
            projects_seen: set[str] = set()
            scan_dirs = [self.root / GLOBAL_PROJECT]
            proj_root = self.root / "projects"
            if proj_root.exists():
                scan_dirs.extend([p for p in proj_root.iterdir() if p.is_dir()])
            for base in scan_dirs:
                if not base.exists():
                    continue
                for md in base.rglob("*.md"):
                    if md.name.upper() in ("INDEX.MD", "LOG.MD") or "snapshots" in md.parts or "wiki" in md.parts:
                        continue
                    try:
                        parsed = _parse_markdown(md.read_text(encoding="utf-8"), md)
                    except OSError:
                        continue
                    if not parsed:
                        continue
                    content_hash = hashlib.sha256(
                        json.dumps(
                            [parsed["title"], parsed["summary"], parsed["body"], parsed["status"], parsed["tags"], parsed["fileRefs"]],
                            ensure_ascii=False,
                        ).encode("utf-8")
                    ).hexdigest()[:16]
                    parsed["contentHash"] = content_hash
                    self._conn.execute(
                        """
                        INSERT OR REPLACE INTO kb_entries (
                            id, scope, project_key, category, title, summary, body,
                            tags_json, file_refs_json, evidence_json, status, pinned,
                            confidence, hit_count, useful_count, stale_count,
                            source_harness, source_actor, git_head, valid_from, valid_to,
                            superseded_by, freshness, stale_reason, verified_at,
                            content_hash, md_path, created_at, updated_at, last_hit_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            parsed["id"], parsed["scope"], parsed["projectKey"], parsed["category"],
                            parsed["title"], parsed["summary"], parsed["body"],
                            json.dumps(parsed["tags"], ensure_ascii=False),
                            json.dumps(parsed["fileRefs"], ensure_ascii=False),
                            json.dumps(parsed["evidence"], ensure_ascii=False),
                            parsed["status"], 1 if parsed["pinned"] else 0,
                            parsed["confidence"], parsed["hitCount"], parsed["usefulCount"], parsed["staleCount"],
                            parsed["sourceHarness"], parsed["sourceActor"], parsed["gitHead"],
                            parsed["validFrom"], parsed["validTo"], parsed["supersededBy"],
                            parsed["freshness"], parsed["staleReason"], parsed["verifiedAt"],
                            parsed["contentHash"], str(md), parsed["createdAt"], parsed["updatedAt"], str(parsed.get("lastHitAt") or ""),
                        ),
                    )
                    self._sync_fts(parsed)
                    projects_seen.add(parsed["projectKey"])
                    loaded += 1
            self._conn.commit()
            for pk in projects_seen:
                self._refresh_index_md(pk)
            self.log_event(GLOBAL_PROJECT, "rebuild", actor="rebuild", harness="gateway", detail={"entries": loaded, "projects": sorted(projects_seen)})
            return {"ok": True, "entries": loaded, "projects": sorted(projects_seen), "root": str(self.root)}

    def create_snapshot(self, project_key: str, run_id: str) -> str:
        with self._lock:
            snap_dir = self.project_dir(project_key) / "snapshots"
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{run_id[:8]}"
            entries = self.list_entries(project_key=project_key, limit=5000)
            payload = {
                "snapshotId": snap_id,
                "projectKey": project_key,
                "createdAt": _now_iso(),
                "entries": entries,
            }
            (snap_dir / f"{snap_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            snaps = sorted(snap_dir.glob("*.json"), key=lambda p: p.name, reverse=True)
            for old in snaps[MAX_SNAPSHOTS_PER_PROJECT:]:
                old.unlink(missing_ok=True)
            return snap_id

    def list_snapshots(self, project_key: str, limit: int = 20) -> list[dict[str, Any]]:
        snap_dir = self.project_dir(project_key) / "snapshots"
        if not snap_dir.exists():
            return []
        out: list[dict[str, Any]] = []
        for f in sorted(snap_dir.glob("*.json"), key=lambda p: p.name, reverse=True)[:limit]:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                out.append({
                    "snapshotId": data.get("snapshotId") or f.stem,
                    "createdAt": data.get("createdAt") or "",
                    "entryCount": len(data.get("entries") or []),
                })
            except Exception:
                continue
        return out

    def rollback_snapshot(self, project_key: str, snapshot_id: str, *, actor: str = "operator") -> dict[str, Any]:
        with self._lock:
            snap_file = self.project_dir(project_key) / "snapshots" / f"{snapshot_id}.json"
            if not snap_file.exists():
                raise ValueError(f"快照不存在: {snapshot_id}")
            data = json.loads(snap_file.read_text(encoding="utf-8"))
            target_entries = data.get("entries") or []
            current_entries = self.list_entries(project_key=project_key, limit=5000)
            for cur in current_entries:
                self.delete_entry(cur["id"], actor=actor, harness="rollback")
            restored = 0
            for item in target_entries:
                self.upsert_entry(
                    item,
                    actor=actor,
                    harness="rollback",
                    reason="rollback",
                    allow_pinned_override=True,
                    refresh_index=False,
                )
                restored += 1
            self._refresh_index_md(project_key)
            return {"ok": True, "projectKey": project_key, "snapshotId": snapshot_id, "restored": restored}

    def record_curate_run(self, run: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO kb_curate_runs (
                    run_id, project_key, trigger, mode, model, status,
                    stats_json, diff_summary, snapshot_id, token_usage_json,
                    error, started_at, finished_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run["runId"], run["projectKey"], run["trigger"], run["mode"],
                    run.get("model", ""), run["status"],
                    json.dumps(run.get("stats") or {}, ensure_ascii=False),
                    run.get("diffSummary", ""), run.get("snapshotId", ""),
                    json.dumps(run.get("tokenUsage") or {}, ensure_ascii=False),
                    run.get("error", ""), run["startedAt"], run.get("finishedAt", ""),
                ),
            )
            self._conn.commit()
            try:
                pdir = self.project_dir(run.get("projectKey") or GLOBAL_PROJECT)
                pdir.mkdir(parents=True, exist_ok=True)
                log_path = pdir / "LOG.md"
                ts = run.get("finishedAt") or run.get("startedAt") or _now_iso()
                line = f"- {ts} [{run.get('trigger', '')}/{run.get('mode', '')}] {run.get('diffSummary', '')}".strip()
                existing_lines: list[str] = []
                if log_path.exists():
                    existing_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                existing_lines.append(line)
                if len(existing_lines) > 500:
                    existing_lines = existing_lines[-500:]
                log_path.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
            except OSError:
                pass

    def log_query(self, project_key: str, q: str, hits: int) -> None:
        text = str(q or "").strip()[:200]
        if not text:
            return
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            self._conn.execute(
                "INSERT INTO kb_queries(project_key, q, hit_count, created_at) VALUES (?,?,?,?)",
                (proj, text, max(0, int(hits)), _now_iso()),
            )
            self._conn.execute(
                "DELETE FROM kb_queries WHERE id NOT IN (SELECT id FROM kb_queries ORDER BY id DESC LIMIT 3000)"
            )
            self._conn.commit()

    def query_gaps(self, project_key: str, *, days: int = 14, limit: int = 10) -> list[dict[str, Any]]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - max(1, int(days)) * 86400))
        with self._lock:
            q_rows = self._conn.execute(
                "SELECT q, hit_count, created_at FROM kb_queries WHERE project_key = ? AND created_at >= ?",
                (proj, cutoff),
            ).fetchall()
            res_rows = self._conn.execute(
                "SELECT q_norm, status, resolved_at FROM kb_gap_resolutions WHERE project_key = ?",
                (proj,),
            ).fetchall()
        res_map = {str(r["q_norm"]): {"status": str(r["status"]), "resolved_at": str(r["resolved_at"] or "")} for r in res_rows}
        agg: dict[str, dict[str, Any]] = {}
        for r in q_rows:
            raw_q = str(r["q"] or "").strip()
            qn = kb_quality.normalize_gap_query(raw_q)
            if not qn:
                continue
            rec = agg.setdefault(qn, {"query": raw_q, "zero_cnt": 0, "last_zero_at": "", "last_hit_at": ""})
            if len(raw_q) < len(rec["query"]):
                rec["query"] = raw_q
            ts = str(r["created_at"] or "")
            if int(r["hit_count"] or 0) == 0:
                rec["zero_cnt"] += 1
                if ts > rec["last_zero_at"]:
                    rec["last_zero_at"] = ts
            else:
                if ts > rec["last_hit_at"]:
                    rec["last_hit_at"] = ts
        out: list[dict[str, Any]] = []
        for qn, rec in agg.items():
            if rec["zero_cnt"] <= 0:
                continue
            if rec["last_hit_at"] and rec["last_zero_at"] <= rec["last_hit_at"]:
                continue
            res = res_map.get(qn)
            if res and (res["status"] == "dismissed" or rec["last_zero_at"] <= res["resolved_at"]):
                continue
            out.append({"query": rec["query"], "count": int(rec["zero_cnt"]), "lastAt": rec["last_zero_at"]})
        out.sort(key=lambda x: (x["count"], x["lastAt"]), reverse=True)
        return out[: max(1, min(50, int(limit)))]

    def resolve_gap(
        self,
        project_key: str,
        query: str,
        *,
        status: str = "dismissed",
        entry_id: str = "",
        reason: str = "",
        actor: str = "operator",
        harness: str = "cockpit",
    ) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        st = str(status or "dismissed").strip().lower()
        if st not in ("dismissed", "filled", "auto_resolved"):
            raise ValueError(f"非法缺口处置状态: {status}")
        raw = str(query or "").strip()[:200]
        q_norm = kb_quality.normalize_gap_query(raw)
        if not q_norm:
            raise ValueError("缺口查询词不能为空")
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO kb_gap_resolutions "
                "(project_key, q_norm, raw_query, status, entry_id, reason, actor, resolved_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (proj, q_norm, raw, st, str(entry_id or "").strip(), str(reason or "").strip()[:240], str(actor or "operator")[:80], now),
            )
            self._conn.commit()
        self.log_event(
            proj,
            f"gap_{st}",
            entry_id=str(entry_id or "").strip(),
            actor=actor,
            harness=harness,
            detail={"query": raw, "reason": str(reason or "").strip()[:160]},
        )
        return {"ok": True, "projectKey": proj, "query": raw, "status": st, "entryId": str(entry_id or "").strip()}

    def reopen_gap(self, project_key: str, query: str, *, actor: str = "operator") -> bool:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        raw = str(query or "").strip()[:200]
        q_norm = kb_quality.normalize_gap_query(raw)
        if not q_norm:
            return False
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM kb_gap_resolutions WHERE project_key = ? AND q_norm = ?",
                (proj, q_norm),
            )
            self._conn.commit()
            removed = int(cur.rowcount or 0) > 0
        if removed:
            self.log_event(proj, "gap_reopen", actor=actor, harness="cockpit", detail={"query": raw})
        return removed

    def list_gap_resolutions(self, project_key: str, *, limit: int = 30) -> list[dict[str, Any]]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM kb_gap_resolutions WHERE project_key = ? ORDER BY resolved_at DESC LIMIT ?",
                (proj, max(1, min(200, int(limit)))),
            ).fetchall()
            return [
                {
                    "projectKey": r["project_key"],
                    "qNorm": r["q_norm"],
                    "query": r["raw_query"],
                    "status": r["status"],
                    "entryId": r["entry_id"],
                    "reason": r["reason"],
                    "actor": r["actor"],
                    "resolvedAt": r["resolved_at"],
                }
                for r in rows
            ]

    def get_titles_by_ids(self, entry_ids: list[str]) -> dict[str, str]:
        clean = [str(x).strip() for x in (entry_ids or []) if str(x or "").strip()]
        if not clean:
            return {}
        uniq = list(dict.fromkeys(clean))[:200]
        placeholders = ",".join("?" for _ in uniq)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, title FROM kb_entries WHERE id IN ({placeholders})",
                uniq,
            ).fetchall()
            return {str(r["id"]): str(r["title"] or "") for r in rows}

    def replace_auto_links(self, project_key: str, links: list[dict[str, Any]]) -> int:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "DELETE FROM kb_links WHERE project_key = ? AND origin = 'auto' AND rel != 'possible_dup'",
                (proj,),
            )
            inserted = 0
            for lk in links:
                src = str(lk.get("srcId") or lk.get("from") or "").strip()
                dst = str(lk.get("dstId") or lk.get("to") or "").strip()
                rel = str(lk.get("rel") or "related").strip()[:40]
                if not src or not dst or src == dst:
                    continue
                self._conn.execute(
                    "INSERT INTO kb_links(project_key, src_id, dst_id, rel, weight, origin, created_at, invalid_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (proj, src, dst, rel, float(lk.get("weight", 1.0)), "auto", str(lk.get("createdAt") or now), ""),
                )
                inserted += 1
            self._conn.commit()
            return inserted

    def add_link(
        self,
        project_key: str,
        src_id: str,
        dst_id: str,
        rel: str,
        *,
        weight: float = 1.0,
        origin: str = "manual",
    ) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        now = _now_iso()
        w = float(weight)
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM kb_links WHERE project_key = ? AND src_id = ? AND dst_id = ? AND rel = ? AND (invalid_at = '' OR invalid_at IS NULL) LIMIT 1",
                (proj, src_id, dst_id, rel),
            ).fetchone()
            if existing:
                if w > float(existing["weight"] or 0.0):
                    self._conn.execute("UPDATE kb_links SET weight = ? WHERE id = ?", (w, existing["id"]))
                    self._conn.commit()
                return {
                    "id": existing["id"],
                    "projectKey": existing["project_key"],
                    "srcId": existing["src_id"],
                    "dstId": existing["dst_id"],
                    "rel": existing["rel"],
                    "weight": max(w, float(existing["weight"] or 0.0)),
                    "origin": existing["origin"],
                    "createdAt": existing["created_at"],
                    "invalidAt": "",
                }
            cur = self._conn.execute(
                "INSERT INTO kb_links(project_key, src_id, dst_id, rel, weight, origin, created_at, invalid_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (proj, src_id, dst_id, rel, w, origin, now, ""),
            )
            self._conn.commit()
            return {
                "id": cur.lastrowid,
                "projectKey": proj,
                "srcId": src_id,
                "dstId": dst_id,
                "rel": rel,
                "weight": w,
                "origin": origin,
                "createdAt": now,
                "invalidAt": "",
            }

    def list_links(self, project_key: str, *, include_invalid: bool = False, entry_id: str = "", limit: int = 500) -> list[dict[str, Any]]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        clauses = ["project_key = ?"]
        params: list[Any] = [proj]
        if not include_invalid:
            clauses.append("(invalid_at = '' OR invalid_at IS NULL)")
        if entry_id:
            clauses.append("(src_id = ? OR dst_id = ?)")
            params.extend([entry_id, entry_id])
        where = " AND ".join(clauses)
        params.append(max(1, min(1000, int(limit))))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM kb_links WHERE {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "projectKey": r["project_key"],
                    "srcId": r["src_id"],
                    "dstId": r["dst_id"],
                    "rel": r["rel"],
                    "weight": float(r["weight"]),
                    "origin": r["origin"],
                    "createdAt": r["created_at"],
                    "invalidAt": r["invalid_at"] or "",
                }
                for r in rows
            ]

    def invalidate_link(
        self,
        project_key: str,
        *,
        src_id: str,
        dst_id: str,
        rel: str = "",
    ) -> int:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        now = _now_iso()
        with self._lock:
            if rel:
                cur = self._conn.execute(
                    "UPDATE kb_links SET invalid_at = ? WHERE project_key = ? AND ((src_id = ? AND dst_id = ?) OR (src_id = ? AND dst_id = ?)) AND rel = ? AND (invalid_at = '' OR invalid_at IS NULL)",
                    (now, proj, src_id, dst_id, dst_id, src_id, rel),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE kb_links SET invalid_at = ? WHERE project_key = ? AND ((src_id = ? AND dst_id = ?) OR (src_id = ? AND dst_id = ?)) AND (invalid_at = '' OR invalid_at IS NULL)",
                    (now, proj, src_id, dst_id, dst_id, src_id),
                )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def list_events(self, project_key: str = "", *, entry_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_key:
            clauses.append("project_key = ?")
            params.append(norm_project_key(project_key) or GLOBAL_PROJECT)
        if entry_id:
            clauses.append("entry_id = ?")
            params.append(entry_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM kb_events {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "projectKey": r["project_key"],
                    "entryId": r["entry_id"],
                    "action": r["action"],
                    "actor": r["actor"],
                    "harness": r["harness"],
                    "detail": json.loads(r["detail_json"] or "{}"),
                    "createdAt": r["created_at"],
                }
                for r in rows
            ]

    def list_curate_runs(self, project_key: str = "", limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            if project_key:
                rows = self._conn.execute(
                    "SELECT * FROM kb_curate_runs WHERE project_key = ? ORDER BY started_at DESC LIMIT ?",
                    (project_key, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM kb_curate_runs ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "runId": r["run_id"],
                    "projectKey": r["project_key"],
                    "trigger": r["trigger"],
                    "mode": r["mode"],
                    "model": r["model"],
                    "status": r["status"],
                    "stats": json.loads(r["stats_json"] or "{}"),
                    "diffSummary": r["diff_summary"],
                    "snapshotId": r["snapshot_id"],
                    "tokenUsage": json.loads(r["token_usage_json"] or "{}"),
                    "error": r["error"],
                    "startedAt": r["started_at"],
                    "finishedAt": r["finished_at"],
                }
                for r in rows
            ]

    def sync_project_mirror(self, project_key: str, repo_root: str | Path) -> int:
        if not repo_root or project_key == GLOBAL_PROJECT:
            return 0
        root = Path(repo_root)
        if not root.exists():
            return 0
        legacy_kb = root / env_compat.LEGACY_CONFIG_DIR_NAME / "kb"
        primary_kb = root / env_compat.CONFIG_DIR_NAME / "kb"
        mirror_dir = legacy_kb if (legacy_kb.exists() and not primary_kb.exists()) else primary_kb
        mirror_dir.mkdir(parents=True, exist_ok=True)
        src_dir = self.project_dir(project_key)
        count = 0
        for cat in CATEGORIES:
            if cat == "episode":
                continue
            cat_src = src_dir / cat
            cat_dst = mirror_dir / cat
            if not cat_src.exists():
                if cat_dst.exists():
                    for stale_md in cat_dst.glob("*.md"):
                        stale_md.unlink(missing_ok=True)
                continue
            cat_dst.mkdir(parents=True, exist_ok=True)
            src_names: set[str] = set()
            for md in cat_src.glob("*.md"):
                src_names.add(md.name)
                shutil.copy2(md, cat_dst / md.name)
                count += 1
            for existing_md in cat_dst.glob("*.md"):
                if existing_md.name not in src_names:
                    existing_md.unlink(missing_ok=True)
        idx = src_dir / "INDEX.md"
        if idx.exists():
            shutil.copy2(idx, mirror_dir / "INDEX.md")
        return count

    def search(
        self,
        q: str = "",
        project: str = GLOBAL_PROJECT,
        *,
        category: str = "",
        include_global: bool = True,
        include_candidates: bool = False,
        limit: int = 8,
    ) -> dict[str, Any]:
        from .kb_engine import KbEngine

        res = KbEngine(self).search(
            project,
            q,
            category=category,
            include_global=include_global,
            include_candidates=include_candidates,
            limit=limit,
        )
        if str(q or "").strip():
            try:
                self.log_query(norm_project_key(project) or GLOBAL_PROJECT, q, len(res.get("items") or []))
            except Exception:
                pass
        return res


_STANDALONE_KB_LOCK = threading.Lock()
_STANDALONE_KB_STORES: dict[str, KbStore] = {}


def get_store(board_or_dir: Any = None) -> KbStore:
    """Return the shared `KbStore` for a Board instance or state directory."""
    if board_or_dir is not None and not isinstance(board_or_dir, (str, Path)):
        from . import kb_curator

        store, _engine, _cfg = kb_curator.manager(board_or_dir)._ensure_engine()
        return store
    state_dir = Path(board_or_dir).resolve() if board_or_dir else (Path.home() / ".allharness")
    cfg = load_kb_config(state_dir)
    root_key = str(Path(cfg["storageRoot"]).expanduser().resolve())
    with _STANDALONE_KB_LOCK:
        inst = _STANDALONE_KB_STORES.get(root_key)
        if inst is None:
            inst = KbStore(root_key)
            _STANDALONE_KB_STORES[root_key] = inst
        return inst
