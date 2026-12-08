"""Human-readable Project Wiki (Markdown + animated HTML architecture diagrams) & LLM synthesizer."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from . import kb_arch_viz, kb_quality, openai_api
from .kb_arch_viz import build_animated_architecture_html
from .kb_engine import redact_text
from .kb_store import GLOBAL_PROJECT, KbStore, norm_project_key

_IGNORE_DIRS = frozenset({
    ".git", "node_modules", "target", "dist", "build", "var", "logs",
    "work", "backups", "__pycache__", ".venv", "venv", ".idea", ".vscode",
})
_WIKILINK_RE = re.compile(r"\[\[([^\]|#\n]+?)(?:\|[^\]]+)?\]\]")
_SAFE_SLUG = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+")
_SAFE_NOTE_ID = re.compile(r"[^a-zA-Z0-9_-]+")
_WIKI_SCHEMA_VERSION = 2
_WIKI_NOTE_SLOTS = frozenset({
    "core-overview",
    "history-adr",
    "user-habits-profile",
    "module-hotspots",
    "design-rules",
    "verify-backtest",
    "workflow-pitfalls",
    "arch-flow-diagram",
})
_CAT_PRIORITY = {
    "architecture_rule": 5,
    "backtest_workflow": 4,
    "user_habit": 4,
    "pitfall_fix": 3,
    "hotspot": 2,
}
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

DEFAULT_FOLDERS = [
    "核心设计",
    "核心引擎与动态架构图",
    "演进历史与决策",
    "规划与调度",
    "项目设计规范",
    "验证与回测体系",
    "工作流与排障手册",
]

_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _slug(text: str) -> str:
    cleaned = _SAFE_SLUG.sub("-", str(text or "").strip()).strip("-_")
    return (cleaned[:40] or "note").lower()


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", " ", str(raw or ""), flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _validate_note_id(raw_id: Any) -> str:
    txt = str(raw_id or "").strip()
    if ".." in txt or "/" in txt or "\\" in txt:
        raise ValueError("非法笔记 ID")
    cleaned = _SAFE_NOTE_ID.sub("-", txt).strip("-_")[:64]
    if not cleaned:
        return f"note-{uuid.uuid4().hex[:8]}"
    return cleaned


def _wiki_mirror_id(project_key: str, note_id: str) -> str:
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    nid = _validate_note_id(note_id)
    if len(proj) + len(nid) + 9 <= 96:
        return f"kb-wiki-{proj}-{nid}"
    p_hash = hashlib.sha256(proj.encode("utf-8")).hexdigest()[:8]
    return f"kb-wiki-{p_hash}-{nid}"[:96]


def _select_curated_kb_entries(store: KbStore, project_key: str, *, limit: int = 60) -> list[dict[str, Any]]:
    """Select clean, deduplicated, high-signal knowledge entries (strictly excluding episodes & wiki mirrors)."""
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    raw = store.list_entries(
        project_key=proj,
        include_global=True,
        exclude_categories=("episode",),
        exclude_statuses=("archived",),
        limit=250,
    )
    filtered: list[dict[str, Any]] = []
    for e in raw:
        if e.get("status") != "active":
            continue
        if str(e.get("freshness") or "fresh") == "deprecated":
            continue
        if str(e.get("sourceHarness") or "") == "wiki" or str(e.get("id") or "").startswith("kb-wiki-"):
            continue
        is_junk, _ = kb_quality.is_junk_entry(e)
        if is_junk:
            continue
        filtered.append(e)

    filtered.sort(
        key=lambda e: (
            1 if e.get("pinned") else 0,
            _CAT_PRIORITY.get(str(e.get("category") or ""), 1),
            int(e.get("usefulCount") or 0),
            float(e.get("confidence") or 0.0),
            int(e.get("hitCount") or 0),
            str(e.get("updatedAt") or ""),
        ),
        reverse=True,
    )
    deduped: list[dict[str, Any]] = []
    seen_fp: set[str] = set()
    seen_titles: set[str] = set()
    for e in filtered:
        t_norm = kb_quality.normalize_single_line(e.get("title") or "", 120).lower()
        fp = kb_quality.content_fingerprint(e.get("title") or "", e.get("summary") or "", e.get("body") or "")
        if t_norm in seen_titles or fp in seen_fp:
            continue
        seen_titles.add(t_norm)
        seen_fp.add(fp)
        deduped.append(e)
        if len(deduped) >= limit:
            break
    return deduped


def _compute_kb_fingerprint(entries: list[dict[str, Any]]) -> str:
    parts = sorted(f"{e.get('id', '')}:{e.get('contentHash', '')}:{e.get('updatedAt', '')}" for e in entries)
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:12]


def _extract_wikilinks(content: str) -> list[str]:
    seen: list[str] = []
    for m in _WIKILINK_RE.finditer(str(content or "")):
        t = m.group(1).strip()
        if t and t not in seen:
            seen.append(t)
    return seen[:30]


class WikiStore:
    """Per-project Markdown & HTML Wiki persistence with FTS5 sync."""

    def __init__(self, kb_store: KbStore) -> None:
        self.kb_store = kb_store
        self._lock = threading.RLock()

    def _wiki_dir(self, project_key: str) -> Path:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        d = self.kb_store.project_dir(proj) / "wiki"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _meta_path(self, project_key: str) -> Path:
        return self._wiki_dir(project_key) / "_meta.json"

    def _load_meta(self, project_key: str) -> dict[str, Any]:
        p = self._meta_path(project_key)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("folders", list(DEFAULT_FOLDERS))
                    data.setdefault("notes", {})
                    return data
            except Exception:
                pass
        return {"folders": list(DEFAULT_FOLDERS), "notes": {}, "lastSynthesizedAt": "", "lastGitHead": ""}

    def _save_meta(self, project_key: str, meta: dict[str, Any]) -> None:
        p = self._meta_path(project_key)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _current_git_head(self, repo_root: str) -> str:
        if not repo_root:
            return ""
        from . import gateway_turbo
        return gateway_turbo.fast_git_head(repo_root, short=7)

    def get_tree(self, project_key: str, *, repo_root: str = "") -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        meta_path = self._meta_path(proj)
        try:
            meta_mtime = meta_path.stat().st_mtime_ns if meta_path.exists() else 0
        except OSError:
            meta_mtime = 0
        head_sha = self._current_git_head(repo_root) if repo_root else ""
        from . import gateway_turbo
        return gateway_turbo.GLOBAL_CACHE.get_or_compute(
            "kb",
            ("wiki_tree", id(self), proj, meta_mtime, head_sha),
            lambda: self._get_tree_uncached(proj, repo_root=repo_root),
            ttl=15.0,
            swr=30.0,
        )

    def _get_tree_uncached(self, proj: str, *, repo_root: str = "") -> dict[str, Any]:
        with self._lock:
            meta = self._load_meta(proj)
            notes_map: dict[str, dict[str, Any]] = meta.get("notes") or {}
            folders_order: list[str] = list(meta.get("folders") or DEFAULT_FOLDERS)
            for n in notes_map.values():
                f = str(n.get("folder") or "核心设计")
                if f not in folders_order:
                    folders_order.append(f)

            title_to_id = {str(n.get("title") or "").strip().lower(): nid for nid, n in notes_map.items()}
            backlinks: dict[str, list[dict[str, str]]] = {}
            edges: list[dict[str, str]] = []
            edge_seen: set[tuple[str, str, str]] = set()

            for nid, n in notes_map.items():
                for target_title in n.get("links") or []:
                    tid = title_to_id.get(target_title.strip().lower())
                    if tid and tid != nid:
                        backlinks.setdefault(tid, []).append({"id": nid, "title": n.get("title", "")})
                        ek = (nid, tid, "link")
                        if ek not in edge_seen:
                            edge_seen.add(ek)
                            edges.append({"from": nid, "to": tid, "kind": "link"})

            # Connect notes that share at least one fileRef
            note_items = list(notes_map.values())
            for i in range(len(note_items)):
                refs_a = set(note_items[i].get("fileRefs") or [])
                if not refs_a:
                    continue
                for j in range(i + 1, len(note_items)):
                    refs_b = set(note_items[j].get("fileRefs") or [])
                    if refs_a & refs_b:
                        a_id, b_id = note_items[i]["id"], note_items[j]["id"]
                        ek = (a_id, b_id, "file")
                        if ek not in edge_seen:
                            edge_seen.add(ek)
                            edges.append({"from": a_id, "to": b_id, "kind": "file"})

            grouped: list[dict[str, Any]] = []
            for fname in folders_order:
                items = [n for n in note_items if (n.get("folder") or "核心设计") == fname]
                items.sort(key=lambda x: (int(x.get("order", 100)), str(x.get("title") or "")))
                if items:
                    grouped.append({"folder": fname, "items": items})

            nodes = [
                {
                    "id": n["id"],
                    "title": n["title"],
                    "summary": str(n.get("summary") or "")[:140],
                    "folder": n.get("folder") or "核心设计",
                    "format": n.get("format") or "md",
                    "freshness": n.get("freshness") or "fresh",
                    "pinned": bool(n.get("pinned")),
                    "fileRefsCount": len(n.get("fileRefs") or []),
                }
                for n in note_items
            ]
            cur_head = self._current_git_head(repo_root)
            last_head = str(meta.get("lastGitHead") or "")
            health = {"fresh": 0, "aging": 0, "stale": 0, "deprecated": 0}
            for n in note_items:
                fr = str(n.get("freshness") or "fresh")
                health[fr if fr in health else "fresh"] += 1

            curated = _select_curated_kb_entries(self.kb_store, proj, limit=60)
            cur_kb_fp = _compute_kb_fingerprint(curated)
            last_kb_fp = str(meta.get("kbContentFp") or "")
            schema_ver = int(meta.get("wikiSchemaVersion") or 1)
            kb_drift = bool(notes_map) and (last_kb_fp != cur_kb_fp or schema_ver < _WIKI_SCHEMA_VERSION)

            contaminated_notes: list[str] = []
            for nid_check in ("core-overview",):
                if nid_check in notes_map:
                    try:
                        p_check = self._resolve_note_path(proj, notes_map[nid_check])
                        if p_check.exists() and kb_quality.detect_wiki_contamination(p_check.read_text(encoding="utf-8")):
                            contaminated_notes.append(nid_check)
                    except Exception:
                        pass

            arch_note = notes_map.get("arch-flow-diagram")
            arch_stale = bool(arch_note and str(arch_note.get("freshness") or "fresh") in ("stale", "deprecated"))
            drift_git = bool(cur_head and last_head and cur_head != last_head)
            needs_refresh = bool(
                drift_git or kb_drift or contaminated_notes or arch_stale or (health["stale"] + health["deprecated"] > 0)
            )
            return {
                "ok": True,
                "projectKey": proj,
                "folders": grouped,
                "totalNotes": len(note_items),
                "health": health,
                "lastSynthesizedAt": meta.get("lastSynthesizedAt") or "",
                "lastGitHead": last_head,
                "currentGitHead": cur_head,
                "drift": drift_git,
                "kbDrift": kb_drift,
                "contaminatedNotes": contaminated_notes,
                "archDiagramStale": arch_stale,
                "needsRefresh": needs_refresh,
                "backlinks": backlinks,
                "graph": {"nodes": nodes, "edges": edges[:240]},
            }

    def _resolve_note_path(self, project_key: str, note: dict[str, Any]) -> Path:
        wiki_dir = self._wiki_dir(project_key).resolve()
        rel = str(note.get("relPath") or "").strip()
        if rel:
            cand = (wiki_dir / rel).resolve()
            if cand.is_relative_to(wiki_dir) and cand.exists():
                return cand
        nid = _validate_note_id(note.get("id") or "")
        fmt = str(note.get("format") or "md").lower()
        if fmt not in ("md", "html"):
            fmt = "md"
        folder = str(note.get("folder") or "核心设计")
        fallback = (wiki_dir / _slug(folder) / f"{nid}.{fmt}").resolve()
        if not fallback.is_relative_to(wiki_dir):
            raise ValueError("笔记路径越界")
        return fallback

    def get_note(self, project_key: str, note_id: str) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            meta = self._load_meta(proj)
            note = (meta.get("notes") or {}).get(note_id)
            if not note:
                raise ValueError(f"笔记不存在: {note_id}")
            fpath = self._resolve_note_path(proj, note)
            if not fpath.exists():
                raise ValueError(f"笔记文件缺失: {fpath.name}")
            content = fpath.read_text(encoding="utf-8")
            tree = self.get_tree(proj)
            bl = (tree.get("backlinks") or {}).get(note_id, [])
            return {"ok": True, "note": {**note, "filePath": str(fpath), "content": content, "backlinks": bl}}

    def save_note(
        self,
        project_key: str,
        payload: dict[str, Any],
        *,
        actor: str = "operator",
        allow_pinned_override: bool = True,
        sync_fts: bool = True,
    ) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            meta = self._load_meta(proj)
            notes = meta.setdefault("notes", {})
            raw_nid = str(payload.get("id") or "").strip()
            nid = _validate_note_id(raw_nid) if raw_nid else f"note-{uuid.uuid4().hex[:8]}"
            existing = notes.get(nid)
            if existing and existing.get("pinned") and not allow_pinned_override:
                return {"ok": True, "skippedPinned": True, "note": existing}

            fmt = str(payload.get("format") or (existing["format"] if existing else "md")).lower()
            if fmt not in ("md", "html"):
                fmt = "md"
            folder = kb_quality.normalize_single_line(payload.get("folder") or (existing["folder"] if existing else "核心设计"), 40) or "核心设计"
            title = kb_quality.normalize_single_line(redact_text(str(payload.get("title") or (existing["title"] if existing else ""))), 120)
            if not title:
                raise ValueError("笔记标题不能为空")
            summary = kb_quality.normalize_single_line(redact_text(str(payload.get("summary") or (existing["summary"] if existing else title))), 240)
            raw_content = str(payload.get("content") if "content" in payload else "")
            content = redact_text(raw_content)
            tags = [str(x).strip() for x in (payload.get("tags") or (existing["tags"] if existing else [])) if str(x).strip()][:15]
            file_refs = [str(x).strip() for x in (payload.get("fileRefs") or (existing["fileRefs"] if existing else [])) if str(x).strip()][:20]
            links = _extract_wikilinks(content) if fmt == "md" else []
            order_val = int(payload.get("order", existing.get("order", 100) if existing else 100))

            wiki_dir = self._wiki_dir(proj).resolve()
            rel_path = f"{_slug(folder)}/{nid}.{fmt}"
            target = (wiki_dir / rel_path).resolve()
            if not target.is_relative_to(wiki_dir):
                raise ValueError("笔记保存路径越界")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex[:6]}.tmp")
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, target)
            if existing:
                old_p = self._resolve_note_path(proj, existing)
                try:
                    if old_p.exists() and old_p.resolve() != target.resolve():
                        old_p.unlink(missing_ok=True)
                except OSError:
                    pass

            now = _now_iso()
            record = {
                "id": nid,
                "projectKey": proj,
                "folder": folder,
                "title": title,
                "format": fmt,
                "summary": summary,
                "tags": tags,
                "fileRefs": file_refs,
                "links": links,
                "pinned": bool(payload["pinned"]) if "pinned" in payload else (bool(existing.get("pinned")) if existing else False),
                "order": order_val,
                "generatedBy": str(payload.get("generatedBy") or (existing.get("generatedBy") if existing else actor)),
                "gitHead": str(payload.get("gitHead") or (existing.get("gitHead") if existing else "")),
                "freshness": str(payload.get("freshness") or "fresh"),
                "staleReason": str(payload.get("staleReason") or ""),
                "supersededBy": str(payload.get("supersededBy") or ""),
                "verifiedAt": str(payload.get("verifiedAt") or now),
                "changedCommits": list(payload.get("changedCommits") or [])[:5],
                "relPath": rel_path,
                "filePath": str(target),
                "createdAt": existing.get("createdAt") if existing else now,
                "updatedAt": now,
            }
            notes[nid] = record
            if folder not in meta["folders"]:
                meta["folders"].append(folder)
            self._save_meta(proj, meta)

            if sync_fts:
                plain_body = (_strip_html(content) if fmt == "html" else content)[:4000]
                mirror_id = _wiki_mirror_id(proj, nid)
                self.kb_store.upsert_entry(
                    {
                        "id": mirror_id,
                        "scope": "global" if proj == GLOBAL_PROJECT else "project",
                        "projectKey": proj,
                        "category": "architecture_rule",
                        "title": f"[Wiki:{folder}] {title}"[:120],
                        "summary": summary[:240],
                        "body": plain_body or summary,
                        "tags": list(dict.fromkeys(["wiki", folder] + tags))[:15],
                        "fileRefs": file_refs,
                        "status": "stale" if record["freshness"] in ("stale", "deprecated") else "active",
                        "freshness": record["freshness"],
                        "staleReason": record["staleReason"],
                        "supersededBy": record["supersededBy"],
                        "verifiedAt": record["verifiedAt"],
                        "pinned": record["pinned"],
                        "confidence": 0.9,
                        "sourceHarness": "wiki",
                        "sourceActor": actor,
                    },
                    actor=actor,
                    harness="wiki",
                    reason="wiki_sync",
                    allow_pinned_override=True,
                )
                # Clean up legacy bare kb-wiki-{nid} mirror if it belongs to this project
                legacy_id = f"kb-wiki-{nid}"
                if legacy_id != mirror_id:
                    leg = self.kb_store.get_entry(legacy_id)
                    if leg and leg.get("projectKey") == proj and str(leg.get("sourceHarness") or "") == "wiki":
                        self.kb_store.delete_entry(legacy_id, actor=actor, harness="wiki")
            return {"ok": True, "note": {**record, "content": content}}

    def set_note_freshness(
        self,
        project_key: str,
        note_id: str,
        freshness: str,
        *,
        reason: str = "",
        superseded_by: str = "",
        repo_root: str = "",
        actor: str = "operator",
    ) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        fr = str(freshness or "").strip().lower()
        if fr not in ("fresh", "aging", "stale", "deprecated"):
            raise ValueError("freshness 必须是 fresh / aging / stale / deprecated")
        with self._lock:
            meta = self._load_meta(proj)
            note = (meta.get("notes") or {}).get(note_id)
            if not note:
                raise ValueError(f"笔记不存在: {note_id}")
            now = _now_iso()
            note["freshness"] = fr
            if fr == "fresh":
                note["staleReason"] = ""
                note["supersededBy"] = ""
                note["changedCommits"] = []
                note["verifiedAt"] = now
                cur_head = self._current_git_head(repo_root)
                if cur_head:
                    note["gitHead"] = cur_head
            else:
                note["staleReason"] = redact_text(reason or ("已标为过时" if fr == "stale" else "已标记废弃"))[:200]
                if fr == "deprecated" and superseded_by:
                    note["supersededBy"] = str(superseded_by).strip()[:64]
            self._save_meta(proj, meta)

            kb_entry = self.kb_store.get_entry(_wiki_mirror_id(proj, note_id)) or self.kb_store.get_entry(f"kb-wiki-{note_id}")
            if kb_entry and kb_entry.get("projectKey") == proj:
                self.kb_store.upsert_entry(
                    {
                        **kb_entry,
                        "status": "stale" if fr in ("stale", "deprecated") else "active",
                        "freshness": fr,
                        "staleReason": note.get("staleReason") or "",
                        "supersededBy": note.get("supersededBy") or "",
                        "verifiedAt": note.get("verifiedAt") or now,
                    },
                    actor=actor, harness="wiki", reason=f"wiki_freshness:{fr}", allow_pinned_override=True,
                )
            return {"ok": True, "note": note}

    def audit_wiki_freshness(self, project_key: str, repo_root: str = "") -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        root = Path(repo_root) if repo_root else None
        root_ok = bool(root and root.exists())
        has_git = bool(root_ok and (root / ".git").exists())
        summary = {"total": 0, "fresh": 0, "aging": 0, "stale": 0, "deprecated": 0}
        with self._lock:
            meta = self._load_meta(proj)
            notes = meta.get("notes") or {}
            for nid, note in notes.items():
                summary["total"] += 1
                if note.get("supersededBy") or note.get("freshness") == "deprecated":
                    note["freshness"] = "deprecated"
                    if not note.get("staleReason") and note.get("supersededBy"):
                        note["staleReason"] = f"已被 {note['supersededBy']} 取代"
                    summary["deprecated"] += 1
                    continue
                refs = [r for r in (note.get("fileRefs") or []) if not re.match(r"^[A-Za-z]:[/\\]|^/", r)]
                if root_ok and refs and not note.get("pinned"):
                    missing = [r for r in refs if not (root / r).exists()]
                    if len(missing) > len(refs) / 2.0:
                        note["freshness"] = "deprecated"
                        note["staleReason"] = f"关联文件已删除: {', '.join(missing[:3])}"
                        summary["deprecated"] += 1
                        self._sync_note_freshness_to_kb(nid, note)
                        continue
                if has_git and refs and note.get("gitHead") and not note.get("pinned"):
                    try:
                        proc = subprocess.run(
                            ["git", "-C", str(root), "log", f"{note['gitHead']}..HEAD", "--oneline", "--", *refs[:8]],
                            stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
                            creationflags=_CREATE_NO_WINDOW,
                        )
                        if proc.returncode == 0:
                            commits = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
                            if commits:
                                note["freshness"] = "stale"
                                note["changedCommits"] = commits[:5]
                                note["staleReason"] = f"关联文件在 {note['gitHead']} 后新增 {len(commits)} 次提交"
                                summary["stale"] += 1
                                self._sync_note_freshness_to_kb(nid, note)
                                continue
                    except Exception:
                        pass
                ver_ts = note.get("verifiedAt") or note.get("updatedAt") or ""
                is_aging = False
                if ver_ts and not note.get("pinned"):
                    try:
                        ts = time.mktime(time.strptime(ver_ts[:19], "%Y-%m-%d %H:%M:%S"))
                        if (time.time() - ts) > 30 * 86400:
                            is_aging = True
                    except Exception:
                        pass
                if note.get("freshness") == "stale":
                    summary["stale"] += 1
                elif is_aging:
                    note["freshness"] = "aging"
                    note["staleReason"] = "超过 30 天未复核"
                    summary["aging"] += 1
                    self._sync_note_freshness_to_kb(nid, note)
                else:
                    note["freshness"] = "fresh"
                    summary["fresh"] += 1
            self._save_meta(proj, meta)
        return summary

    def _sync_note_freshness_to_kb(self, note_id: str, note: dict[str, Any]) -> None:
        proj = norm_project_key(str(note.get("projectKey") or "")) or GLOBAL_PROJECT
        kb_entry = self.kb_store.get_entry(_wiki_mirror_id(proj, note_id)) or self.kb_store.get_entry(f"kb-wiki-{note_id}")
        if not kb_entry or kb_entry.get("projectKey") != proj:
            return
        fr = str(note.get("freshness") or "fresh")
        self.kb_store.upsert_entry(
            {
                **kb_entry,
                "status": "stale" if fr in ("stale", "deprecated") else "active",
                "freshness": fr,
                "staleReason": note.get("staleReason") or "",
                "supersededBy": note.get("supersededBy") or "",
            },
            actor="freshness-audit", harness="wiki", reason=f"wiki_audit:{fr}", allow_pinned_override=True,
        )

    def delete_note(self, project_key: str, note_id: str) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            meta = self._load_meta(proj)
            notes = meta.get("notes") or {}
            existing = notes.pop(note_id, None)
            if not existing:
                return {"ok": False, "error": "笔记不存在"}
            self._save_meta(proj, meta)
            try:
                self._resolve_note_path(proj, existing).unlink(missing_ok=True)
            except OSError:
                pass
            self.kb_store.delete_entry(_wiki_mirror_id(proj, note_id), actor="operator", harness="wiki")
            legacy_id = f"kb-wiki-{note_id}"
            leg = self.kb_store.get_entry(legacy_id)
            if leg and leg.get("projectKey") == proj and str(leg.get("sourceHarness") or "") == "wiki":
                self.kb_store.delete_entry(legacy_id, actor="operator", harness="wiki")
            return {"ok": True, "deleted": note_id}

    def mark_synthesized(self, project_key: str, git_head: str = "", *, kb_fp: str = "", schema_version: int = _WIKI_SCHEMA_VERSION) -> None:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        with self._lock:
            meta = self._load_meta(proj)
            meta["lastSynthesizedAt"] = _now_iso()
            if git_head:
                meta["lastGitHead"] = git_head
            if kb_fp:
                meta["kbContentFp"] = kb_fp
            meta["wikiSchemaVersion"] = int(schema_version)
            self._save_meta(proj, meta)


def scan_project_architecture(repo_root: str | Path, project_key: str) -> dict[str, Any]:
    """Scan multi-stack repo layout, entry docs, and 30-day git hotspots (pure stdlib)."""
    root = Path(repo_root) if repo_root else None
    info: dict[str, Any] = {
        "projectKey": project_key,
        "repoRoot": str(root) if root else "",
        "exists": bool(root and root.exists()),
        "stacks": [],
        "modules": [],
        "topDirs": [],
        "entryDocs": {},
        "gitHead": "",
        "gitBranch": "",
        "hotModules": [],
        "hotFiles": [],
        "adrDocs": [],
        "recentCommits": [],
        "scripts": [],
    }
    if not root or not root.exists():
        return info

    # 1. Top-level directory summary
    for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_dir() or item.name in _IGNORE_DIRS or item.name.startswith("."):
            continue
        cnt = 0
        for _r, dirs, files in os.walk(item):
            dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS and not d.startswith(".")]
            cnt += len(files)
            if cnt > 600:
                break
        info["topDirs"].append({"name": item.name, "files": cnt})

    # 2. Tech stack detection
    pom = root / "pom.xml"
    if pom.exists():
        info["stacks"].append("Java / Maven")
        try:
            tree = ET.fromstring(pom.read_text(encoding="utf-8", errors="ignore"))
            for mod in tree.findall(".//{*}module"):
                if mod.text and mod.text.strip():
                    info["modules"].append(mod.text.strip())
        except Exception:
            pass
    for pkg_path in (root / "package.json", root / "frontend" / "package.json"):
        if pkg_path.exists():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="ignore"))
                deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
                if "vue" in deps:
                    info["stacks"].append("Vue 3")
                elif "react" in deps:
                    info["stacks"].append("React")
                else:
                    info["stacks"].append("Node.js")
                if "vite" in deps:
                    info["stacks"].append("Vite")
            except Exception:
                info["stacks"].append("Frontend")
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists() or (root / "tools").exists():
        info["stacks"].append("Python")
    if (root / "go.mod").exists():
        info["stacks"].append("Go")
    if (root / "Cargo.toml").exists():
        info["stacks"].append("Rust")
    info["stacks"] = list(dict.fromkeys(info["stacks"]))

    # 3. Entry docs snippets
    for doc_name in ("AGENTS.md", "README.md", "CLAUDE.md", "docs/ARCHITECTURE-SPEC.md"):
        dp = root / doc_name
        if dp.exists() and dp.is_file():
            try:
                info["entryDocs"][doc_name] = dp.read_text(encoding="utf-8", errors="ignore")[:1800]
            except OSError:
                pass

    # 4. Git HEAD + 30-day hotspots
    if (root / ".git").exists():
        try:
            h = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if h.returncode == 0:
                info["gitHead"] = h.stdout.strip()
            b = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if b.returncode == 0:
                info["gitBranch"] = b.stdout.strip()
            lg = subprocess.run(
                ["git", "-C", str(root), "log", "--since=30.days", "--name-only", "--pretty=format:"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                creationflags=_CREATE_NO_WINDOW,
            )
            if lg.returncode == 0:
                fc: Counter[str] = Counter()
                dc: Counter[str] = Counter()
                for ln in lg.stdout.splitlines():
                    ln = ln.strip().replace("\\", "/")
                    if not ln or any(ln.startswith(ig + "/") for ig in _IGNORE_DIRS):
                        continue
                    fc[ln] += 1
                    parts = ln.split("/")
                    dc["/".join(parts[:2]) if len(parts) >= 2 else parts[0]] += 1
                info["hotModules"] = dc.most_common(8)
                info["hotFiles"] = fc.most_common(12)
            rc = subprocess.run(
                ["git", "-C", str(root), "log", "-n", "18", "--date=short", "--pretty=format:%ad %h %s"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
                creationflags=_CREATE_NO_WINDOW,
            )
            if rc.returncode == 0:
                info["recentCommits"] = [ln.strip() for ln in rc.stdout.splitlines() if ln.strip()][:18]
        except Exception:
            pass

    # 5. ADR decisions & runnable tool scripts
    adr_dir = root / "docs" / "adr"
    if adr_dir.exists() and adr_dir.is_dir():
        for p in sorted(adr_dir.glob("*.md"), reverse=True)[:8]:
            try:
                lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
                title = lines[0].lstrip("# ").strip() if lines else p.stem
                info["adrDocs"].append({"file": f"docs/adr/{p.name}", "title": title[:100]})
            except OSError:
                pass
    for sc in ("Makefile", "justfile", "manage.py", "scripts/build.sh", "scripts/deploy.sh"):
        if (root / sc).exists():
            info["scripts"].append(sc)
    return info


_default_arch_spec = kb_arch_viz.build_default_arch_spec


def _structural_notes(
    scan: dict[str, Any],
    kb_entries: list[dict[str, Any]],
    *,
    habits: list[dict[str, Any]] | None = None,
    stale_items: list[dict[str, Any]] | None = None,
    episode_count: int = 0,
) -> list[dict[str, Any]]:
    proj = scan["projectKey"]
    stacks = ", ".join(scan.get("stacks") or ["General"])
    mods = scan.get("modules") or [d["name"] for d in (scan.get("topDirs") or [])]
    hot_mods = "\n".join(f"- `{m}` — 近 30 天修改 **{c}** 次" for m, c in (scan.get("hotModules") or [])[:8]) or "- （暂无近期 Git 提交统计）"
    hot_files = "\n".join(f"- `{f}` ({c} 次)" for f, c in (scan.get("hotFiles") or [])[:10]) or "- （暂无）"
    mod_list = "\n".join(f"- `{m}`" for m in mods[:12]) or "- （单模块仓库）"
    kb_bullets = "\n".join(
        f"- **{kb_quality.escape_md_inline(e['title'], 100)}** (`{e['category']}`): {kb_quality.escape_md_inline(e['summary'], 160)}"
        for e in kb_entries[:12]
    ) or "- （暂无已审核核心知识卡）"
    if episode_count > 0:
        kb_bullets += f"\n\n> 协作流水与群聊压缩原文已隔离存放于对话归档层（共 {episode_count} 条），可通过「知识卡 -> 显示对话归档」或 `kb search --category episode` 检索。"
    agents_doc = (scan.get("entryDocs") or {}).get("AGENTS.md") or (scan.get("entryDocs") or {}).get("README.md") or ""
    rules_excerpt = agents_doc[:1400] if agents_doc else "遵循分层架构，改代码前先通过 `task_claim` 认领 scope，收工执行验证与 `task_close`。"

    commits_md = "\n".join(f"- `{c}`" for c in (scan.get("recentCommits") or [])[:15]) or "- （暂无近期提交记录）"
    adr_md = "\n".join(f"- **{a['title']}** (`{a['file']}`)" for a in (scan.get("adrDocs") or [])) or "- （仓库暂未配置 `docs/adr/` 决策文件）"
    habit_list = habits if habits is not None else [e for e in kb_entries if e.get("category") == "user_habit"]
    habits_md = "\n".join(
        f"- **{'[全局] ' if h.get('projectKey') == '_global' else ''}{kb_quality.escape_md_inline(h['title'], 100)}**: {kb_quality.escape_md_inline(h['summary'], 160)}\n  > {kb_quality.escape_md_inline(h.get('body', '').splitlines()[0] if h.get('body') else '', 180)}"
        for h in habit_list[:10]
    ) or "- （暂未记录用户习惯，可通过知识库面板或 `/_board/api/kb` 添加）"
    scripts_md = "\n".join(f"- `{s}`" for s in (scan.get("scripts") or [])) or "- （未检测到标准运维脚本）"
    stale_list = stale_items if stale_items is not None else [e for e in kb_entries if e.get("freshness") in ("stale", "deprecated") or e.get("status") == "stale"]
    stale_md = "\n".join(
        f"- ⚠ **{kb_quality.escape_md_inline(e['title'], 100)}**: {kb_quality.escape_md_inline(e.get('staleReason') or '疑似过时', 140)}"
        for e in stale_list[:8]
    ) or "- 当前无已标记过时的知识卡。"

    return [
        {
            "id": "core-overview",
            "folder": "核心设计",
            "order": 10,
            "title": "核心架构与设计总览",
            "summary": f"{proj} 技术栈 ({stacks}) 与核心分层总览，含架构图跳转。",
            "fileRefs": [f for f, _ in (scan.get("hotFiles") or [])[:5]],
            "content": (
                f"# {proj} 核心架构与设计总览\n\n"
                f"- **技术栈**：{stacks}\n"
                f"- **当前分支 / HEAD**：`{scan.get('gitBranch') or '--'}` @ `{scan.get('gitHead') or '--'}`\n"
                f"- **交互式架构图**：查看 [[系统核心引擎动态架构流程图]]\n\n"
                f"## 核心模块划分\n{mod_list}\n\n"
                f"## 关键知识沉淀\n{kb_bullets}\n\n"
                f"## 相关专题\n- [[演进历史与关键架构决策]]\n- [[用户习惯与协作红线画像]]\n- [[模块地图与高频热点追踪]]\n- [[工程规范、分层约束与安全红线]]\n"
            ),
        },
        {
            "id": "history-adr",
            "folder": "演进历史与决策",
            "order": 18,
            "title": "演进历史与关键架构决策",
            "summary": "当前有效版本主线、最近提交脉络、ADR 架构决策与过时警示。",
            "fileRefs": [a["file"] for a in (scan.get("adrDocs") or [])[:5]] + [f for f, _ in (scan.get("hotFiles") or [])[:3]],
            "content": (
                f"# {proj} 演进历史与关键架构决策\n\n"
                f"- **当前基线**：分支 `{scan.get('gitBranch') or '--'}` · 提交 `{scan.get('gitHead') or '--'}`\n\n"
                f"## 近期代码演进主线\n{commits_md}\n\n"
                f"## 架构决策记录 (ADR)\n{adr_md}\n\n"
                f"## 过时与待核验条目警示\n{stale_md}\n"
            ),
        },
        {
            "id": "user-habits-profile",
            "folder": "工作流与排障手册",
            "order": 22,
            "title": "用户习惯与协作红线画像",
            "summary": "汇总用户日常使用 Harness 习惯、评审要求与红线禁区，让所有 Agent 快速懂你。",
            "fileRefs": [],
            "content": (
                f"# 用户习惯与协作红线画像\n\n"
                f"> 所有注册到网关的 Harness 与多 Agent 群聊会自动读取此处沉淀的习惯。\n\n"
                f"## 核心偏好与协作红线\n{habits_md}\n"
            ),
        },
        {
            "id": "module-hotspots",
            "folder": "规划与调度",
            "order": 25,
            "title": "模块地图与高频热点追踪",
            "summary": "近 30 天 Git 高频修改模块与核心文件清单，辅助变更影响评估。",
            "fileRefs": [f for f, _ in (scan.get("hotFiles") or [])[:8]],
            "content": f"# 模块地图与高频热点追踪\n\n## 近 30 天高频变更模块\n{hot_mods}\n\n## 高频文件 Top 10\n{hot_files}\n\n> 回到 [[核心架构与设计总览]]\n",
        },
        {
            "id": "design-rules",
            "folder": "项目设计规范",
            "order": 30,
            "title": "工程规范、分层约束与安全红线",
            "summary": "从入口规范提取的协作、分层、缓存、行数上限与数据安全红线。",
            "fileRefs": [k for k in ("AGENTS.md", "CLAUDE.md") if k in (scan.get("entryDocs") or {})],
            "content": f"# 工程规范、分层约束与安全红线\n\n{rules_excerpt}\n\n## 协作与知识库纪律\n- 改代码前先认领 scope；收工释放。\n- 高价值坑点与习惯及时沉淀到项目知识库 (`/_board/api/kb`)。\n",
        },
        {
            "id": "verify-backtest",
            "folder": "验证与回测体系",
            "order": 40,
            "title": "测试、回测与发布验证全流程",
            "summary": "实扫仓库可得的验证脚本、防过拟合回测标准与安全发布排队流程。",
            "fileRefs": list(scan.get("scripts") or [])[:6],
            "content": (
                "# 测试、回测与发布验证全流程\n\n"
                f"## 仓库实测可用工具脚本\n{scripts_md}\n\n"
                "## 标准验证纪律\n"
                "1. **代码质量闸门**：`project_check(action=\"audit_gate\")` 或项目测试套件\n"
                "2. **多专家/防过拟合审查**：涉及核心算法或量化回测时，关注样本外与成本后净期望。\n"
                "3. **发布排队**：统一走托管发布流水线 (`managed_deploy_trigger`) 或预检门禁。\n"
            ),
        },
        {
            "id": "workflow-pitfalls",
            "folder": "工作流与排障手册",
            "order": 50,
            "title": "日常开发流与高频踩坑速查",
            "summary": "跨 Harness 协作、低 Token 检索与过时信息标注指南。",
            "fileRefs": [k for k in ("AGENTS.md", "README.md") if k in (scan.get("entryDocs") or {})],
            "content": (
                "# 日常开发流与高频踩坑速查\n\n"
                "- **L0 极简名片**：`GET /_board/api/kb/brief`\n"
                "- **L1 混合检索**：`GET /_board/api/kb/search?q=关键词`\n"
                "- **标疑过时条目**：`POST /_board/api/kb/feedback` (`vote=stale`)\n"
                "- **查看架构图**：[[系统核心引擎动态架构流程图]] · [[演进历史与关键架构决策]]\n"
            ),
        },
    ]


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        obj = json.loads(text[s : e + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def synthesize_project_sync(
    kb_manager: Any,
    project_key: str,
    *,
    provider_id: str = "",
    mode: str = "auto",
    include_html: bool = True,
    incremental: bool = True,
    actor: str = "operator",
    progress_cb: Any = None,
) -> dict[str, Any]:
    def step(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    store, _eng, cfg = kb_manager._ensure_engine()
    wiki = WikiStore(store)
    proj = norm_project_key(project_key) or GLOBAL_PROJECT
    repo_root = kb_manager._resolve_project_root(proj)

    step(15, "正在扫描项目目录结构、技术栈与 Git 热点…")
    scan = scan_project_architecture(repo_root, proj)
    curated_entries = _select_curated_kb_entries(store, proj, limit=60)
    kb_fp = _compute_kb_fingerprint(curated_entries)
    habits = [
        h for h in store.list_entries(project_key=proj, category="user_habit", include_global=True, exclude_statuses=("archived",), limit=40)
        if h.get("status") == "active" and str(h.get("freshness") or "fresh") != "deprecated"
    ]
    stale_cards = [
        e for e in store.list_entries(project_key=proj, exclude_categories=("episode",), exclude_statuses=("archived",), limit=100)
        if not str(e.get("id") or "").startswith("kb-wiki-")
        and (e.get("freshness") in ("stale", "deprecated") or e.get("status") == "stale")
    ]
    episode_count = sum(
        1 for e in store.list_entries(project_key=proj, category="episode", status="active", limit=500)
    )

    provider = None
    if mode != "structural":
        openai_store = getattr(getattr(kb_manager.board, "runner", None), "openai_store", None)
        if openai_store is not None:
            try:
                if provider_id:
                    provider = openai_store.get_provider(provider_id, include_secret=True)
                else:
                    provider = kb_manager._resolve_llm_provider(cfg)
            except Exception:
                provider = None

    arch_spec = _default_arch_spec(scan)
    notes_spec = _structural_notes(scan, curated_entries, habits=habits, stale_items=stale_cards, episode_count=episode_count)
    used_model = "structural-scanner"
    degraded = False
    degraded_reason = ""

    if provider and provider.get("baseUrl") and provider.get("model"):
        step(40, f"正在调用全局模型 {provider.get('model')} 总结架构与设计规范…")
        compact_ctx = json.dumps({
            "projectKey": proj,
            "stacks": scan["stacks"],
            "modules": scan["modules"] or [d["name"] for d in scan["topDirs"][:10]],
            "hotModules": scan["hotModules"],
            "hotFiles": scan["hotFiles"][:10],
            "entryDocs": {k: v[:900] for k, v in scan["entryDocs"].items()},
            "kbHighlights": [
                {
                    "title": kb_quality.normalize_single_line(e["title"], 100),
                    "category": e["category"],
                    "summary": kb_quality.normalize_single_line(e["summary"], 180),
                }
                for e in curated_entries[:20]
            ],
        }, ensure_ascii=False)
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a Principal Software Architect writing a human-friendly Project Wiki. "
                    "Output STRICT JSON ONLY:\n"
                    '{"archSpec":{"title":"...","layers":[{"id":"entry|gateway|core|data","label":"...","desc":"..."}],'
                    '"nodes":[{"id":"n1","layer":"entry|gateway|core|data","title":"...","subtitle":"...","badge":"...","files":["..."],"desc":"..."}],'
                    '"flows":[{"from":"n1","to":"n2","label":"...","kind":"request|data|event"}]},'
                    '"notes":[{"id":"core-overview","folder":"核心设计","order":10,"title":"...","summary":"...","fileRefs":["..."],"content":"Rich Markdown using [[笔记标题]] links"}]}\n'
                    "Rules: Write 4-6 concise Chinese Markdown notes using standard slot ids "
                    "(core-overview, module-hotspots, design-rules, verify-backtest, workflow-pitfalls). "
                    "Only summarize verified architecture/rules/habits provided in kbHighlights; never fabricate episodes or logs."
                ),
            },
            {"role": "user", "content": compact_ctx[:24000]},
        ]
        try:
            res = openai_api.stream_chat_completion(provider, messages, temperature=0.2, max_tokens=2800, stream=False, timeout_sec=60)
            parsed = _extract_json_block(str(res.get("content") or ""))
            if parsed:
                cand_arch = parsed.get("archSpec")
                if isinstance(cand_arch, dict) and isinstance(cand_arch.get("nodes"), list) and cand_arch["nodes"]:
                    node_ids = {str(nd.get("id") or "") for nd in cand_arch["nodes"] if isinstance(nd, dict) and nd.get("id")}
                    valid_flows = [
                        fl for fl in (cand_arch.get("flows") or [])
                        if isinstance(fl, dict) and fl.get("from") in node_ids and fl.get("to") in node_ids
                    ]
                    if node_ids:
                        cand_arch["flows"] = valid_flows
                        arch_spec = cand_arch
                if isinstance(parsed.get("notes"), list) and parsed["notes"]:
                    notes_spec = [n for n in parsed["notes"] if isinstance(n, dict)][:8]
                used_model = str(provider.get("model") or provider.get("name") or "llm")
            else:
                used_model = "structural-fallback"
                degraded = True
                degraded_reason = "模型返回非合法 JSON，已降级为本地结构扫描"
        except Exception as exc:
            used_model = "structural-fallback"
            degraded = True
            degraded_reason = f"模型调用失败（{str(exc)[:80]}），已降级为本地结构扫描"

    step(75, "正在生成 Markdown 笔记与交互式动态 HTML 架构图…")
    saved_ids: list[str] = []
    for idx, n in enumerate(notes_spec[:8]):
        if not isinstance(n, dict) or not n.get("title") or not n.get("content"):
            continue
        raw_nid = str(n.get("id") or f"wiki-{idx+1}").strip()
        nid = _validate_note_id(raw_nid)
        if used_model not in ("structural-scanner", "structural-fallback") and nid not in _WIKI_NOTE_SLOTS:
            # Map non-standard LLM note ids to bounded slot names to prevent infinite note sprawl
            nid = f"wiki-{idx+1}"
        res = wiki.save_note(
            proj,
            {
                "id": nid,
                "folder": n.get("folder") or "核心设计",
                "order": n.get("order", (idx + 1) * 10),
                "title": n["title"],
                "format": "md",
                "summary": n.get("summary") or n["title"],
                "fileRefs": n.get("fileRefs") or [],
                "content": n["content"],
                "generatedBy": used_model,
                "gitHead": scan.get("gitHead") or "",
                "freshness": "fresh",
                "staleReason": "",
            },
            actor=actor,
            allow_pinned_override=not incremental,
            sync_fts=True,
        )
        if res.get("note"):
            saved_ids.append(res["note"]["id"])

    if include_html:
        html_doc = build_animated_architecture_html(proj, arch_spec)
        res_html = wiki.save_note(
            proj,
            {
                "id": "arch-flow-diagram",
                "folder": "核心引擎与动态架构图",
                "order": 15,
                "title": "系统核心引擎动态架构流程图",
                "format": "html",
                "summary": f"{proj} 分层交互式动态架构图（支持流向过滤与节点下钻）",
                "fileRefs": [f for f, _ in (scan.get("hotFiles") or [])[:5]],
                "content": html_doc,
                "generatedBy": used_model,
                "gitHead": scan.get("gitHead") or "",
                "freshness": "fresh",
                "staleReason": "",
            },
            actor=actor,
            allow_pinned_override=not incremental,
            sync_fts=True,
        )
        if res_html.get("note"):
            saved_ids.append(res_html["note"]["id"])

    if saved_ids:
        wiki.mark_synthesized(proj, scan.get("gitHead") or "", kb_fp=kb_fp, schema_version=_WIKI_SCHEMA_VERSION)
    step(100, f"项目知识库生成完成（共 {len(saved_ids)} 篇，模型：{used_model}）")
    return {
        "ok": True,
        "projectKey": proj,
        "model": used_model,
        "degraded": degraded,
        "degradedReason": degraded_reason,
        "notesCount": len(saved_ids),
        "noteIds": saved_ids,
    }


def start_synthesize_job(
    kb_manager: Any,
    project_key: str,
    *,
    provider_id: str = "",
    mode: str = "auto",
    include_html: bool = True,
    incremental: bool = True,
    actor: str = "operator",
) -> dict[str, Any]:
    job_id = f"wjob-{uuid.uuid4().hex[:10]}"
    job = {
        "jobId": job_id,
        "projectKey": norm_project_key(project_key) or GLOBAL_PROJECT,
        "status": "running",
        "progress": 5,
        "message": "任务已启动…",
        "model": "",
        "notesCount": 0,
        "error": "",
        "startedAt": _now_iso(),
        "finishedAt": "",
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        if len(_JOBS) > 40:
            oldest = list(_JOBS.keys())[:-40]
            for k in oldest:
                _JOBS.pop(k, None)

    def _update(pct: int, msg: str) -> None:
        with _JOBS_LOCK:
            if job_id in _JOBS:
                _JOBS[job_id]["progress"] = pct
                _JOBS[job_id]["message"] = msg

    def _runner() -> None:
        try:
            res = synthesize_project_sync(
                kb_manager,
                project_key,
                provider_id=provider_id,
                mode=mode,
                include_html=include_html,
                incremental=incremental,
                actor=actor,
                progress_cb=_update,
            )
            with _JOBS_LOCK:
                _JOBS[job_id].update(
                    status="completed",
                    progress=100,
                    model=res.get("model", ""),
                    notesCount=res.get("notesCount", 0),
                    finishedAt=_now_iso(),
                )
        except Exception as exc:
            with _JOBS_LOCK:
                _JOBS[job_id].update(status="failed", error=str(exc)[:240], finishedAt=_now_iso())

    t = threading.Thread(target=_runner, name=f"kb-wiki-synth-{job_id}", daemon=True)
    t.start()
    return dict(job)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        j = _JOBS.get(str(job_id or "").strip())
        return dict(j) if j else None
