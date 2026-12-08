"""Knowledge Base search, L0 brief rendering, secret redaction, Git hotspot & drift detection."""
from __future__ import annotations

import math
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .kb_store import CATEGORIES, GLOBAL_PROJECT, KbStore, norm_project_key

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._\-]{12,}\b", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b(sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"(?im)^((?:cookie|set-cookie|authorization|x-maintenance-key|x-project-token)\s*[:=]\s*)(.+)$"), r"\1[REDACTED]"),
    (re.compile(r'(?i)(["\']?(?:password|passwd|secret|api[_-]?key|access[_-]?token|gateway[_-]?token|private[_-]?key)["\']?\s*[:=]\s*["\']?)([^\s"\',;}{]{6,})'), r"\1[REDACTED]"),
    (re.compile(r"(?i)(jdbc:[a-z0-9:]+//|mysql://|postgres(?:ql)?://|redis://)([^:@\s]+):([^@\s]+)@"), r"\1\2:[REDACTED]@"),
)

_IGNORED_GIT_PREFIXES = (
    "var/",
    "logs/",
    "dist/",
    "node_modules/",
    "target/",
    "work/",
    "backups/",
    ".git/",
    "frontend/dist/",
    "src/main/resources/static/",
)


def redact_text(text: str) -> str:
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def sanitize_entry_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload or {})
    for key, limit in (("title", 120), ("summary", 240), ("body", 4000)):
        if key in out and out[key] is not None:
            out[key] = redact_text(str(out[key])).strip()[:limit]
    for list_key in ("tags", "fileRefs", "evidence"):
        if list_key in out and isinstance(out[list_key], list):
            out[list_key] = [redact_text(str(x)).strip()[:200] for x in out[list_key] if str(x).strip()][:20]
    return out


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = max(0, len(text) - cjk)
    return max(1, int(math.ceil(cjk * 0.72 + other * 0.28)))


def _tokenize_query(query: str) -> tuple[list[str], list[str]]:
    raw = str(query or "").strip()
    if not raw:
        return [], []
    code_tokens: list[str] = []
    cjk_runs: list[str] = []
    for tok in re.findall(r"[A-Za-z0-9_./-]+|[\u4e00-\u9fff]+", raw):
        if re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            cjk_runs.append(tok)
        else:
            cleaned = tok.strip(".-/")
            if cleaned:
                code_tokens.append(cleaned)
    return code_tokens[:8], cjk_runs[:6]


def _fts_phrase(token: str) -> str:
    escaped = token.replace('"', '""')
    return f'"{escaped}"'


def _recency_factor(updated_at: str) -> float:
    if not updated_at:
        return 0.85
    try:
        ts = time.mktime(time.strptime(updated_at[:19], "%Y-%m-%d %H:%M:%S"))
        age_days = max(0.0, (time.time() - ts) / 86400.0)
        return max(0.55, math.exp(-age_days / 90.0))
    except Exception:
        return 0.85


def _l1_item(entry: dict[str, Any], score: float = 1.0) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "scope": entry["scope"],
        "projectKey": entry["projectKey"],
        "category": entry["category"],
        "title": entry["title"],
        "summary": entry["summary"],
        "tags": entry.get("tags") or [],
        "fileRefs": entry.get("fileRefs") or [],
        "status": entry["status"],
        "pinned": bool(entry.get("pinned")),
        "confidence": round(float(entry.get("confidence", 0.75)), 3),
        "hitCount": int(entry.get("hitCount", 0)),
        "usefulCount": int(entry.get("usefulCount", 0)),
        "freshness": str(entry.get("freshness") or ("stale" if entry["status"] == "stale" else "fresh")),
        "staleReason": str(entry.get("staleReason") or ""),
        "supersededBy": str(entry.get("supersededBy") or ""),
        "verifiedAt": str(entry.get("verifiedAt") or ""),
        "updatedAt": entry.get("updatedAt") or "",
        "score": round(score, 4),
    }


class KbEngine:
    """Hybrid search (unicode61 + trigram + LIKE RRF), L0 brief, Git hotspots, and drift check."""

    def __init__(self, store: KbStore) -> None:
        self.store = store

    def search(
        self,
        project_key: str,
        query: str = "",
        *,
        category: str = "",
        include_global: bool = True,
        include_candidates: bool = False,
        include_episodes: bool = False,
        expand_graph: bool = True,
        limit: int = 6,
    ) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        limit = max(1, min(30, int(limit or 6)))
        allowed_projects = [proj, GLOBAL_PROJECT] if (include_global and proj != GLOBAL_PROJECT) else [proj]
        allowed_statuses = ("active", "candidate", "stale") if include_candidates else ("active", "stale")
        allow_episode = (category == "episode") or bool(include_episodes)
        excl_cats = () if allow_episode else ("episode",)

        code_tokens, cjk_runs = _tokenize_query(query)
        all_tokens = code_tokens + cjk_runs

        if not all_tokens:
            rows = self.store.list_entries(
                project_key=proj,
                category=category if category in CATEGORIES else "",
                include_global=include_global,
                exclude_categories=excl_cats,
                exclude_statuses=("archived",),
                limit=max(limit * 3, 24),
            )
            filtered = [r for r in rows if r["status"] in allowed_statuses]
            items = [_l1_item(r, 1.0 if r["pinned"] else 0.8) for r in filtered[:limit]]
            return {
                "ok": True,
                "projectKey": proj,
                "query": query,
                "items": items,
                "total": len(filtered),
                "estimatedTokens": estimate_tokens(str(items)),
            }

        rrf_scores: dict[str, float] = {}
        k_rrf = 30.0
        placeholders = ",".join("?" for _ in allowed_projects)

        with self.store._lock:
            conn = self.store._conn
            if code_tokens:
                match_expr = " OR ".join(_fts_phrase(t) for t in code_tokens)
                try:
                    rows = conn.execute(
                        f"SELECT entry_id, bm25(kb_fts_code) AS r FROM kb_fts_code "
                        f"WHERE project_key IN ({placeholders}) AND kb_fts_code MATCH ? "
                        f"ORDER BY r LIMIT 80",
                        (*allowed_projects, match_expr),
                    ).fetchall()
                    for idx, row in enumerate(rows):
                        eid = row["entry_id"]
                        rrf_scores[eid] = rrf_scores.get(eid, 0.0) + 1.0 / (k_rrf + idx + 1)
                except Exception:
                    pass

            trigram_tokens = [t for t in (cjk_runs + code_tokens) if len(t) >= 3]
            if trigram_tokens:
                match_expr = " OR ".join(_fts_phrase(t) for t in trigram_tokens)
                try:
                    rows = conn.execute(
                        f"SELECT entry_id, bm25(kb_fts_cjk) AS r FROM kb_fts_cjk "
                        f"WHERE project_key IN ({placeholders}) AND kb_fts_cjk MATCH ? "
                        f"ORDER BY r LIMIT 80",
                        (*allowed_projects, match_expr),
                    ).fetchall()
                    for idx, row in enumerate(rows):
                        eid = row["entry_id"]
                        rrf_scores[eid] = rrf_scores.get(eid, 0.0) + 1.0 / (k_rrf + idx + 1)
                except Exception:
                    pass

            # Short CJK words (1-2 chars) or fallback substring matching
            like_needed = any(len(t) < 3 for t in cjk_runs) or len(rrf_scores) < limit
            if like_needed:
                candidates = self.store.list_entries(
                    project_key=proj,
                    category=category if category in CATEGORIES else "",
                    include_global=include_global,
                    exclude_categories=excl_cats,
                    exclude_statuses=("archived",),
                    limit=600,
                )
                low_tokens = [t.lower() for t in all_tokens]
                scored_like: list[tuple[str, float]] = []
                for entry in candidates:
                    if entry["status"] not in allowed_statuses:
                        continue
                    t_low = entry["title"].lower()
                    s_low = entry["summary"].lower()
                    b_low = entry["body"].lower()
                    tag_low = " ".join(entry.get("tags") or []).lower()
                    ref_low = " ".join(entry.get("fileRefs") or []).lower()
                    pts = 0.0
                    for tok in low_tokens:
                        if tok in t_low:
                            pts += 4.0
                        if tok in tag_low or tok in ref_low:
                            pts += 3.0
                        if tok in s_low:
                            pts += 2.0
                        if tok in b_low:
                            pts += 1.0
                    if pts > 0:
                        scored_like.append((entry["id"], pts))
                scored_like.sort(key=lambda x: x[1], reverse=True)
                for idx, (eid, _pts) in enumerate(scored_like[:30]):
                    rrf_scores[eid] = rrf_scores.get(eid, 0.0) + 0.85 / (k_rrf + idx + 1)

        if expand_graph and rrf_scores:
            top_seeds = sorted(rrf_scores.items(), key=lambda kv: kv[1], reverse=True)[:5]
            seed_ids = [sid for sid, _ in top_seeds]
            seed_scores = dict(top_seeds)
            allowed_rels = {"supersedes", "fixes", "depends_on", "shares_file", "related"}
            for pk in allowed_projects:
                for sid in seed_ids:
                    for lk in self.store.list_links(pk, entry_id=sid, include_invalid=False, limit=30):
                        if lk.get("rel") not in allowed_rels:
                            continue
                        nid = lk["dstId"] if lk["srcId"] == sid else lk["srcId"]
                        if not nid or nid == sid:
                            continue
                        boost = 0.22 * seed_scores[sid] * min(1.5, float(lk.get("weight") or 1.0))
                        if nid not in rrf_scores:
                            rrf_scores[nid] = boost
                        else:
                            rrf_scores[nid] = max(rrf_scores[nid], rrf_scores[nid] + boost * 0.25)

        entry_map = self.store.get_entries_by_ids(list(rrf_scores.keys()))
        # Supersedes redirect: ensure replacement cards surface above deprecated originals
        sup_ids = [
            str(e.get("supersededBy") or "").strip()
            for e in entry_map.values()
            if str(e.get("supersededBy") or "").strip() and str(e.get("supersededBy") or "").strip() not in entry_map
        ]
        if sup_ids:
            entry_map.update(self.store.get_entries_by_ids(sup_ids))
        for eid, e in list(entry_map.items()):
            sup_id = str(e.get("supersededBy") or "").strip()
            if sup_id and sup_id in entry_map:
                base_sc = rrf_scores.get(eid, 0.0)
                if base_sc > 0:
                    rrf_scores[sup_id] = max(rrf_scores.get(sup_id, 0.0), base_sc * 1.15)

        ranked: list[tuple[float, dict[str, Any]]] = []
        for eid, base_rrf in rrf_scores.items():
            entry = entry_map.get(eid)
            if not entry:
                continue
            if entry["projectKey"] not in allowed_projects:
                continue
            if entry["status"] not in allowed_statuses:
                continue
            if not allow_episode and entry.get("category") == "episode":
                continue
            if category in CATEGORIES and entry["category"] != category:
                continue
            pin_boost = 1.28 if entry["pinned"] else 1.0
            status_factor = {"active": 1.0, "candidate": 0.68, "stale": 0.42}.get(entry["status"], 0.3)
            fresh_factor = 0.25 if entry.get("freshness") == "deprecated" else 1.0
            conf_factor = 0.6 + 0.4 * float(entry.get("confidence", 0.75))
            useful_cnt = int(entry.get("usefulCount", 0))
            stale_cnt = int(entry.get("staleCount", 0))
            useful_boost = 1.0 + min(0.35, 0.06 * useful_cnt)
            stale_penalty = 0.72 if stale_cnt > useful_cnt else 1.0
            decay = _recency_factor(entry.get("updatedAt") or "")
            proj_boost = 1.12 if entry["projectKey"] == proj else 1.0
            cat_factor = 0.55 if entry.get("category") == "episode" else 1.0
            final_score = base_rrf * pin_boost * status_factor * fresh_factor * conf_factor * useful_boost * stale_penalty * decay * proj_boost * cat_factor
            ranked.append((final_score, entry))

        ranked.sort(key=lambda pair: pair[0], reverse=True)
        items = [_l1_item(e, sc) for sc, e in ranked[:limit]]
        return {
            "ok": True,
            "projectKey": proj,
            "query": query,
            "items": items,
            "total": len(ranked),
            "estimatedTokens": estimate_tokens(str(items)),
        }

    def get_entries(self, project_key: str, ids: list[str]) -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        allowed = {proj, GLOBAL_PROJECT}
        clean_ids = [str(x).strip() for x in ids if str(x).strip()][:10]
        items: list[dict[str, Any]] = []
        hit_ids: list[str] = []
        for eid in clean_ids:
            entry = self.store.get_entry(eid)
            if not entry or entry["projectKey"] not in allowed:
                continue
            items.append(entry)
            hit_ids.append(eid)
        if hit_ids:
            self.store.record_hits(hit_ids)
        return {
            "ok": True,
            "projectKey": proj,
            "items": items,
            "estimatedTokens": estimate_tokens("\n".join(f"{i['title']}\n{i['body']}" for i in items)),
        }

    def get_brief(self, project_key: str, *, max_tokens: int = 300, storage_root: str = "") -> dict[str, Any]:
        proj = norm_project_key(project_key) or GLOBAL_PROJECT
        max_tokens = max(120, min(600, int(max_tokens or 300)))
        all_rows = self.store.list_entries(
            project_key=proj,
            include_global=True,
            exclude_categories=("episode",),
            exclude_statuses=("archived",),
            limit=400,
        )

        def pick(pk: str, cats: tuple[str, ...], n: int) -> list[dict[str, Any]]:
            matched = [
                r for r in all_rows
                if r["projectKey"] == pk
                and r["category"] in cats
                and r["status"] == "active"
                and str(r.get("sourceHarness") or "") != "wiki"
                and not str(r.get("id") or "").startswith("kb-wiki-")
            ]
            matched.sort(key=lambda r: (1 if r["pinned"] else 0, r["usefulCount"], r["confidence"], r["updatedAt"]), reverse=True)
            return matched[:n]

        g_habits = pick(GLOBAL_PROJECT, ("user_habit",), 5)
        p_habits = [] if proj == GLOBAL_PROJECT else pick(proj, ("user_habit",), 3)
        hotspots = [] if proj == GLOBAL_PROJECT else pick(proj, ("hotspot",), 5)
        backtests = [] if proj == GLOBAL_PROJECT else pick(proj, ("backtest_workflow",), 3)
        rules = pick(proj, ("architecture_rule", "pitfall_fix"), 4)
        if proj != GLOBAL_PROJECT and len(rules) < 2:
            seen_rule_ids = {r["id"] for r in rules}
            g_rules = [r for r in pick(GLOBAL_PROJECT, ("architecture_rule", "pitfall_fix"), 4) if r["id"] not in seen_rule_ids]
            rules.extend(g_rules[: 2 - len(rules)])

        counts = self.store.count_entries_by_status(proj)
        runs = self.store.list_curate_runs(project_key="" if proj == GLOBAL_PROJECT else proj, limit=1)
        last_curated = runs[0].get("finishedAt") or runs[0].get("startedAt") if runs else ""

        sections = [
            ("全局习惯", g_habits),
            ("项目习惯", p_habits),
            ("高频热点", hotspots),
            ("回测/验证", backtests),
            ("关键约定", rules),
        ]

        def render_md(cap_per_sec: int) -> str:
            lines = [f"### KB Brief · `{proj}` (active:{counts['active']} cand:{counts['candidate']} stale:{counts['stale']})"]
            for label, items in sections:
                if not items:
                    continue
                compact = "; ".join(
                    f"{'[⛔已废弃]' if it.get('freshness') == 'deprecated' else ('[⚠疑似过时]' if it.get('freshness') == 'stale' else '')}[{it['id']}] {it['title']}: {it['summary'][:48]}"
                    for it in items[:cap_per_sec]
                )
                lines.append(f"- **{label}**: {compact}")
            if counts.get("stale", 0) > 0:
                lines.append(f"- **⚠ 时效提醒**: 有 {counts['stale']} 条知识疑过时，使用前请核验或用 `kb search` 查看替代项。")
            lines.append("- *Use `kb search <query>` for L1 index, `kb get <ids>` for L2 details.*")
            return "\n".join(lines)

        md = render_md(5)
        for cap in (4, 3, 2, 1):
            if estimate_tokens(md) <= max_tokens:
                break
            md = render_md(cap)
        if estimate_tokens(md) > max_tokens:
            while len(md) > 80 and estimate_tokens(md) > max_tokens:
                md = md[: int(len(md) * 0.88)]
            md = md.rstrip() + "…"

        return {
            "ok": True,
            "projectKey": proj,
            "storageRoot": storage_root or str(self.store.root),
            "globalHabits": [_l1_item(x) for x in g_habits],
            "projectHabits": [_l1_item(x) for x in p_habits],
            "hotspots": [_l1_item(x) for x in hotspots],
            "backtestWorkflows": [_l1_item(x) for x in backtests],
            "keyRules": [_l1_item(x) for x in rules],
            "stats": {**counts, "lastCuratedAt": last_curated},
            "markdown": md,
            "estimatedTokens": estimate_tokens(md),
        }

    def refresh_git_hotspots(self, project_key: str, repo_root: str | Path, *, days: int = 30, top_n: int = 5) -> dict[str, Any]:
        proj = norm_project_key(project_key)
        if not proj or proj == GLOBAL_PROJECT or not repo_root:
            return {"ok": True, "skipped": True, "reason": "no_repo"}
        root = Path(repo_root)
        if not (root / ".git").exists():
            return {"ok": True, "skipped": True, "reason": "not_git_repo"}
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "log", f"--since={days}.days", "--name-only", "--pretty=format:__COMMIT__%h|%s"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                creationflags=_CREATE_NO_WINDOW,
            )
            head_proc = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if proc.returncode != 0:
            return {"ok": True, "skipped": True, "reason": "git_log_failed"}

        git_head = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
        file_counts: Counter[str] = Counter()
        dir_counts: Counter[str] = Counter()
        for line in proc.stdout.splitlines():
            line = line.strip().replace("\\", "/")
            if not line or line.startswith("__COMMIT__"):
                continue
            if any(line.startswith(pref) for pref in _IGNORED_GIT_PREFIXES):
                continue
            file_counts[line] += 1
            parts = line.split("/")
            mod = "/".join(parts[:2]) if len(parts) >= 2 else parts[0]
            dir_counts[mod] += 1

        if not file_counts:
            return {"ok": True, "updated": 0, "modules": []}

        top_modules = dir_counts.most_common(top_n)
        top_files = file_counts.most_common(8)
        entry_id = f"kb-hotspot-{proj[:24]}"
        existing = self.store.get_entry(entry_id)
        if existing and existing["pinned"]:
            return {"ok": True, "updated": 0, "skippedPinned": True, "modules": top_modules}

        mod_lines = "\n".join(f"- `{mod}` ({cnt} 次文件变更)" for mod, cnt in top_modules)
        file_lines = "\n".join(f"- `{fn}` ({cnt} 次)" for fn, cnt in top_files)
        body = (
            f"近 {days} 天 Git 提交热点自动统计（0-Token 采集，HEAD `{git_head}`）：\n\n"
            f"### 高频模块\n{mod_lines}\n\n"
            f"### 高频文件 Top 8\n{file_lines}"
        )
        summary = "近30天高频修改模块: " + ", ".join(f"{m}({c})" for m, c in top_modules[:4])
        self.store.upsert_entry(
            {
                "id": entry_id,
                "scope": "project",
                "projectKey": proj,
                "category": "hotspot",
                "title": f"{proj} 近{days}天高频修改热点模块",
                "summary": summary[:240],
                "body": body[:1600],
                "tags": ["git-hotspot", "auto"] + [m for m, _ in top_modules[:4]],
                "fileRefs": [fn for fn, _ in top_files[:6]],
                "evidence": [f"git:{git_head}"] if git_head else [],
                "status": "active",
                "confidence": 0.9,
                "sourceHarness": "gateway",
                "sourceActor": "git-hotspot",
                "gitHead": git_head,
            },
            actor="git-hotspot",
            harness="gateway",
            reason="git_hotspot",
        )
        return {"ok": True, "updated": 1, "gitHead": git_head, "modules": top_modules, "files": top_files}

    def check_file_drift(self, project_key: str, repo_root: str | Path) -> dict[str, Any]:
        return self.audit_freshness(project_key, repo_root)

    def audit_freshness(self, project_key: str, repo_root: str | Path) -> dict[str, Any]:
        proj = norm_project_key(project_key)
        if not proj or proj == GLOBAL_PROJECT or not repo_root:
            return {"checked": 0, "fresh": 0, "aging": 0, "stale": 0, "deprecated": 0, "markedStale": 0}
        root = Path(repo_root)
        if not root.exists():
            return {"checked": 0, "fresh": 0, "aging": 0, "stale": 0, "deprecated": 0, "markedStale": 0}
        has_git = (root / ".git").exists()
        entries = self.store.list_entries(project_key=proj, exclude_statuses=("archived",), limit=1000)
        summary = {"checked": 0, "fresh": 0, "aging": 0, "stale": 0, "deprecated": 0, "markedStale": 0}
        git_file_commits: dict[str, dict[str, list[str]]] = {}
        if has_git:
            head_to_refs: dict[str, set[str]] = {}
            for entry in entries:
                if entry["status"] != "active" or entry["pinned"] or not entry.get("gitHead"):
                    continue
                refs = [r for r in (entry.get("fileRefs") or []) if not re.match(r"^[A-Za-z]:[/\\]|^/", r)]
                if refs:
                    head_to_refs.setdefault(str(entry["gitHead"]), set()).update(refs[:8])
            for ghead, ref_set in head_to_refs.items():
                file_map: dict[str, list[str]] = {}
                try:
                    proc = subprocess.run(
                        ["git", "-C", str(root), "log", f"{ghead}..HEAD", "--name-only", "--pretty=format:__C__%h %s", "--", *sorted(ref_set)[:60]],
                        stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                    if proc.returncode == 0:
                        cur_commit = ""
                        for ln in proc.stdout.splitlines():
                            s = ln.strip()
                            if not s:
                                continue
                            if s.startswith("__C__"):
                                cur_commit = s[5:]
                            elif cur_commit:
                                norm_f = s.replace("\\", "/")
                                file_map.setdefault(norm_f, []).append(cur_commit)
                except Exception:
                    pass
                git_file_commits[ghead] = file_map

        for entry in entries:
            if entry["status"] == "archived":
                continue
            summary["checked"] += 1
            if entry.get("supersededBy"):
                summary["deprecated"] += 1
                if entry.get("freshness") != "deprecated":
                    self.store.upsert_entry(
                        {**entry, "status": "stale", "freshness": "deprecated", "staleReason": f"已被 {entry['supersededBy']} 取代"},
                        actor="freshness-audit", harness="gateway", reason="audit_deprecated", allow_pinned_override=True,
                    )
                continue

            refs = [r for r in (entry.get("fileRefs") or []) if not re.match(r"^[A-Za-z]:[/\\]|^/", r)]
            if refs and not entry["pinned"]:
                missing = [r for r in refs if not (root / r).exists()]
                if len(missing) > len(refs) / 2.0:
                    summary["deprecated"] += 1
                    summary["markedStale"] += 1
                    self.store.upsert_entry(
                        {
                            **entry,
                            "status": "stale",
                            "freshness": "deprecated",
                            "staleReason": f"引用文件已删除: {', '.join(missing[:3])}",
                            "confidence": max(0.25, float(entry.get("confidence", 0.7)) * 0.6),
                            "evidence": (entry.get("evidence") or []) + [f"drift_missing:{','.join(missing[:3])}"],
                        },
                        actor="drift-check", harness="gateway", reason="drift_stale",
                    )
                    continue

            if has_git and refs and entry.get("gitHead") and not entry["pinned"] and entry["status"] == "active":
                fmap = git_file_commits.get(str(entry["gitHead"])) or {}
                seen_commits: list[str] = []
                for rf in refs[:8]:
                    for cm in fmap.get(rf.replace("\\", "/")) or []:
                        if cm not in seen_commits:
                            seen_commits.append(cm)
                if len(seen_commits) >= 3:
                    changed_lines = 0
                    try:
                        dproc = subprocess.run(
                            ["git", "-C", str(root), "diff", "--numstat", str(entry["gitHead"]), "HEAD", "--", *refs[:8]],
                            stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
                            creationflags=_CREATE_NO_WINDOW,
                        )
                        if dproc.returncode == 0:
                            for dln in dproc.stdout.splitlines():
                                parts_d = dln.split("\t")
                                if len(parts_d) >= 2:
                                    if parts_d[0].isdigit():
                                        changed_lines += int(parts_d[0])
                                    if parts_d[1].isdigit():
                                        changed_lines += int(parts_d[1])
                    except Exception:
                        pass
                    from .kb_evolve import drift_level
                    level = drift_level(len(seen_commits), changed_lines)
                    if level == "stale":
                        summary["stale"] += 1
                        summary["markedStale"] += 1
                        self.store.upsert_entry(
                            {
                                **entry,
                                "status": "stale",
                                "freshness": "stale",
                                "staleReason": f"自 {entry['gitHead']} 后关联文件发生 {len(seen_commits)} 次变更（{changed_lines} 行）: {seen_commits[0][:50]}",
                            },
                            actor="freshness-audit", harness="gateway", reason="audit_git_drift",
                        )
                        continue
                    if level == "aging":
                        summary["aging"] += 1
                        if entry.get("freshness") != "aging":
                            self.store.upsert_entry(
                                {
                                    **entry,
                                    "freshness": "aging",
                                    "staleReason": f"自 {entry['gitHead']} 后关联文件发生 {len(seen_commits)} 次轻量变更（{changed_lines} 行）",
                                },
                                actor="freshness-audit", harness="gateway", reason="audit_git_aging",
                            )
                        continue

            ver_ts = entry.get("verifiedAt") or entry.get("updatedAt") or ""
            is_aging = False
            if ver_ts and not entry["pinned"]:
                try:
                    ts = time.mktime(time.strptime(ver_ts[:19], "%Y-%m-%d %H:%M:%S"))
                    if (time.time() - ts) > 35 * 86400:
                        is_aging = True
                except Exception:
                    pass
            if entry["status"] == "stale":
                summary["stale"] += 1
            elif is_aging:
                summary["aging"] += 1
                if entry.get("freshness") != "aging":
                    self.store.upsert_entry(
                        {**entry, "freshness": "aging", "staleReason": "超过 35 天未复核"},
                        actor="freshness-audit", harness="gateway", reason="audit_aging",
                    )
            else:
                summary["fresh"] += 1
        return summary
