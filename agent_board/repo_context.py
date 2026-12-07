"""Universal zero-dependency repository context packer for AllHarness.

Turns "read 10 docs and grep the whole repo" into a single token-budgeted
task pack (<= 2k tokens by default) with:
  1. Active Board scope conflict overlay (warns before editing colliding files)
  2. Ranked code entrypoints (file:line + symbol/route signature)
  3. Ranked documentation sections (doc:start-end + heading, not full files)
  4. Ready-to-run next step (`allharness claim --scope ...`)

Uses `git ls-files --cached --others --exclude-standard` when available so
`.gitignore` and generated build/verify directories are skipped in milliseconds,
with an `os.walk` fallback for non-Git directories.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".idea", ".vscode", ".venv", "venv", "env",
    "node_modules", "dist", "build", "target", "out", "coverage",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".next", ".nuxt", ".vite", ".turbo", ".cache", ".agents", ".verify",
    "var", "runs", "tmp", "work", "generated-images", "tts-cache",
    "models", "data", "experiments", "reports", "research-lab",
    "wiznote-docker-src",
}

_SKIP_DIR_PREFIXES = (
    ".build-check", ".dist_prev", ".verify", ".vite", ".cache",
    ".pytest", ".mypy", ".ruff", ".agents", ".git", ".workbuddy",
    ".codebuddy", ".devin", ".claude", ".cursor", ".mimocode", ".omo",
)

_PRIORITY_PREFIXES = (
    "src/", "tools/", "ops-", "backend/", "frontend/src/",
    "lib/", "app/", "pkg/", "cmd/", "internal/", "packages/", "docs/",
)

_CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".java", ".kt", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".cs", ".rb", ".php", ".sh", ".ps1", ".sql",
}

_DOC_EXTS = {".md", ".rst", ".txt"}
_CONFIG_NAMES = {
    "pyproject.toml", "package.json", "pom.xml", "Cargo.toml",
    "go.mod", "Makefile", "Dockerfile", "docker-compose.yml",
}

_STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "about",
    "how", "what", "when", "where", "which", "your", "have", "will", "not",
    "can", "are", "was", "were", "use", "using", "fix", "add", "update",
    "怎么", "如何", "什么", "为什么", "一个", "这个", "那个", "需要", "可以",
}

_MAX_FILE_BYTES = 256 * 1024
_MAX_SCAN_FILES = 6000
_CACHE_LOCK = threading.Lock()
_FILE_CACHE: dict[tuple[str, str], tuple[int, int, dict[str, Any]]] = {}

# Symbol extractors (line-oriented, fast, zero external parser deps)
_PY_SYM = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_JS_SYM = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?"
    r"(?:(function|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>)"
)
_JAVA_SYM = re.compile(
    r"^\s*(?:public|protected|private)?\s*(?:static\s+)?(?:final\s+)?(?:abstract\s+)?"
    r"(class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_JAVA_ROUTE = re.compile(
    r"""@(?:Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?["']([^"']+)["']"""
)
_HTTP_ROUTE = re.compile(r"""["'](/(?:api|_board|_deploy)/[A-Za-z0-9_./{}-]{2,80})["']""")
_GO_SYM = re.compile(r"^\s*(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)|type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface))")
_RUST_SYM = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)")
_MD_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_CAMEL_SPLIT = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./-]{2,}|[\u4e00-\u9fff]{1,}")


def estimate_tokens(text: str) -> int:
    """Fast stdlib token estimator (ASCII ~4 chars/tok, CJK ~1.5 chars/tok)."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(math.ceil(other / 4.0 + cjk / 1.5)))


def tokenize(text: str) -> list[str]:
    """Extract normalized lowercase terms from English identifiers, paths, and CJK."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_RE.findall(text or ""):
        if "\u4e00" <= raw[0] <= "\u9fff":
            if len(raw) <= 4:
                if raw not in _STOP_WORDS and raw not in seen:
                    seen.add(raw)
                    out.append(raw)
            else:
                for i in range(len(raw) - 1):
                    bg = raw[i:i + 2]
                    if bg not in _STOP_WORDS and bg not in seen:
                        seen.add(bg)
                        out.append(bg)
                if raw not in seen:
                    seen.add(raw)
                    out.append(raw)
            continue

        low = raw.lower().strip("./-_")
        if raw.startswith("/") and len(raw) >= 4:
            r = raw.lower()
            if r not in seen:
                seen.add(r)
                out.append(r)

        for piece in re.split(r"[/._-]+", raw):
            if not piece:
                continue
            for sub in _CAMEL_SPLIT.split(piece):
                term = sub.lower()
                if len(term) >= 2 and term not in _STOP_WORDS and term not in seen:
                    seen.add(term)
                    out.append(term)
        if len(low) >= 3 and low not in _STOP_WORDS and low not in seen:
            seen.add(low)
            out.append(low)
    return out


def _is_skipped_dir(dirname: str) -> bool:
    if dirname in _SKIP_DIRS or dirname.endswith(".egg-info"):
        return True
    low = dirname.lower()
    if low.startswith(_SKIP_DIR_PREFIXES):
        return True
    if low.startswith(".") and low not in (".github",):
        return True
    return False


def _is_skipped_rel_path(rel_path: str) -> bool:
    parts = rel_path.split("/")
    for part in parts[:-1]:
        if _is_skipped_dir(part):
            return True
    return False


def _is_secret_name(name: str) -> bool:
    low = name.lower()
    if low == ".env" or low.startswith(".env."):
        return True
    if low.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".secret")):
        return True
    if "token" in low and not low.endswith((".py", ".js", ".ts", ".md", ".java", ".go", ".rs")):
        return True
    return False


def _is_supported_file(name: str) -> bool:
    if _is_secret_name(name):
        return False
    ext = os.path.splitext(name)[1].lower()
    return ext in _CODE_EXTS or ext in _DOC_EXTS or name in _CONFIG_NAMES


def _priority_rank(rel_path: str) -> tuple[int, str]:
    low = rel_path.lower()
    for idx, pref in enumerate(_PRIORITY_PREFIXES):
        if low.startswith(pref):
            return (idx, rel_path)
    return (len(_PRIORITY_PREFIXES) + 1, rel_path)


def _list_git_files(root: Path) -> list[str] | None:
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
        out: list[str] = []
        for raw in proc.stdout.split(b"\x00"):
            if not raw:
                continue
            rel = raw.decode("utf-8", errors="replace").replace("\\", "/").strip()
            if not rel or _is_skipped_rel_path(rel):
                continue
            fname = rel.rsplit("/", 1)[-1]
            if not _is_supported_file(fname):
                continue
            out.append(rel)
        return out
    except Exception:
        return None


def _list_candidate_files(root: Path, max_files: int = _MAX_SCAN_FILES) -> list[str]:
    git_files = _list_git_files(root)
    if git_files is not None:
        git_files.sort(key=_priority_rank)
        return git_files[:max_files]

    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _is_skipped_dir(d))
        for fname in sorted(filenames):
            if not _is_supported_file(fname):
                continue
            abs_p = Path(dirpath) / fname
            try:
                rel = abs_p.relative_to(root).as_posix()
            except ValueError:
                continue
            found.append(rel)
            if len(found) >= max_files * 2:
                break
        if len(found) >= max_files * 2:
            break
    found.sort(key=_priority_rank)
    return found[:max_files]


def _parse_file(abs_path: Path, rel_path: str) -> dict[str, Any]:
    ext = abs_path.suffix.lower()
    is_doc = ext in _DOC_EXTS
    try:
        raw = abs_path.read_bytes()
    except OSError:
        return {"path": rel_path, "kind": "doc" if is_doc else "code", "symbols": [], "sections": [], "terms": set()}
    if b"\x00" in raw[:4096]:
        return {"path": rel_path, "kind": "binary", "symbols": [], "sections": [], "terms": set()}
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()

    symbols: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []

    if is_doc:
        headings: list[tuple[int, int, str]] = []
        for idx, line in enumerate(lines, 1):
            m = _MD_HEADING.match(line)
            if m:
                headings.append((idx, len(m.group(1)), m.group(2).strip()))
        for i, (start, level, title) in enumerate(headings):
            end = (headings[i + 1][0] - 1) if i + 1 < len(headings) else len(lines)
            preview = ""
            for ln in lines[start:min(end, start + 6)]:
                s = ln.strip()
                if s and not s.startswith("#"):
                    preview = s[:120]
                    break
            sections.append({
                "title": title[:100],
                "level": level,
                "startLine": start,
                "endLine": max(start, end),
                "preview": preview,
                "terms": set(tokenize(title + " " + preview)),
            })
    else:
        for idx, line in enumerate(lines, 1):
            if len(symbols) >= 80:
                break
            if ext == ".py":
                m = _PY_SYM.match(line)
                if m:
                    symbols.append({"kind": m.group(1), "name": m.group(2)[:80], "line": idx, "sig": line.strip()[:100]})
            elif ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue"):
                m = _JS_SYM.match(line)
                if m:
                    name = m.group(2) or m.group(3)
                    kind = m.group(1) or "fn"
                    if name:
                        symbols.append({"kind": kind, "name": name[:80], "line": idx, "sig": line.strip()[:100]})
            elif ext in (".java", ".kt"):
                m = _JAVA_SYM.match(line)
                if m:
                    symbols.append({"kind": m.group(1), "name": m.group(2)[:80], "line": idx, "sig": line.strip()[:100]})
                rm = _JAVA_ROUTE.search(line)
                if rm:
                    routes.append({"route": rm.group(1), "line": idx, "sig": line.strip()[:100]})
            elif ext == ".go":
                m = _GO_SYM.match(line)
                if m:
                    name = m.group(1) or m.group(2)
                    if name:
                        symbols.append({"kind": "func" if m.group(1) else "type", "name": name[:80], "line": idx, "sig": line.strip()[:100]})
            elif ext == ".rs":
                m = _RUST_SYM.match(line)
                if m:
                    symbols.append({"kind": m.group(1), "name": m.group(2)[:80], "line": idx, "sig": line.strip()[:100]})

            if len(routes) < 30:
                hm = _HTTP_ROUTE.search(line)
                if hm:
                    routes.append({"route": hm.group(1), "line": idx, "sig": line.strip()[:100]})

    term_parts = [rel_path]
    term_parts.extend(s["name"] for s in symbols[:40])
    term_parts.extend(r["route"] for r in routes[:20])
    term_parts.extend(sec["title"] for sec in sections[:30])
    term_parts.append("\n".join(lines[:160]))
    terms = set(tokenize(" ".join(term_parts)))

    return {
        "path": rel_path,
        "kind": "doc" if is_doc else "code",
        "lines": len(lines),
        "symbols": symbols,
        "routes": routes,
        "sections": sections,
        "terms": terms,
        "pathTerms": set(tokenize(rel_path)),
    }


def _scan_workspace(root: Path, max_files: int = _MAX_SCAN_FILES) -> list[dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor
    from . import repo_context_fts

    root_resolved = root.resolve()
    root_key = str(root_resolved)
    cand_tuples = repo_context_fts.fast_scandir_candidates(root_resolved, max_files=max_files)
    entries: list[dict[str, Any]] = []
    misses: list[tuple[str, int, int]] = []

    with _CACHE_LOCK:
        for rel, mtime_ns, size in cand_tuples:
            cached = _FILE_CACHE.get((root_key, rel))
            if cached and cached[0] == mtime_ns and cached[1] == size:
                if cached[2].get("kind") != "binary":
                    entries.append(cached[2])
            else:
                misses.append((rel, mtime_ns, size))

    if misses:
        def _parse_one(item: tuple[str, int, int]) -> tuple[str, int, int, dict[str, Any]]:
            rel_p, mt, sz = item
            return rel_p, mt, sz, _parse_file(root_resolved / rel_p, rel_p)

        if len(misses) <= 4:
            parsed_list = [_parse_one(m) for m in misses]
        else:
            workers = min(8, max(2, os.cpu_count() or 4))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                parsed_list = list(pool.map(_parse_one, misses))

        with _CACHE_LOCK:
            if len(_FILE_CACHE) > 12000:
                _FILE_CACHE.clear()
            for rel_p, mt, sz, entry in parsed_list:
                _FILE_CACHE[(root_key, rel_p)] = (mt, sz, entry)
                if entry.get("kind") != "binary":
                    entries.append(entry)

    entries.sort(key=lambda e: _priority_rank(e["path"]))
    return entries


def _norm_scope_path(p: str) -> str:
    return str(p or "").replace("\\", "/").strip().strip("./")


def _paths_overlap(a: str, b: str) -> bool:
    na, nb = _norm_scope_path(a), _norm_scope_path(b)
    if not na or not nb:
        return False
    return na == nb or na.startswith(nb + "/") or nb.startswith(na + "/")


def _find_scope_conflicts(board, project: str, candidate_paths: list[str]) -> list[dict[str, Any]]:
    if board is None or not candidate_paths:
        return []
    try:
        if hasattr(board, "query_tasks"):
            res = board.query_tasks(status="active", project=project or "", page=1, page_size=100, include_closed=False)
        else:
            res = board.summary()
        tasks = res.get("items") or res.get("tasks") or []
    except Exception:
        return []
    conflicts: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        scope = task.get("fullScope") or task.get("scope") or []
        overlaps: list[str] = []
        for cp in candidate_paths:
            if any(_paths_overlap(cp, sp) for sp in scope):
                overlaps.append(cp)
        if overlaps:
            conflicts.append({
                "taskId": task.get("id"),
                "agent": task.get("agent") or "",
                "title": task.get("title") or "",
                "mode": task.get("mode") or "advisory",
                "intent": task.get("intent") or "edit",
                "overlappingFiles": overlaps[:8],
            })
    return conflicts


def resolve_project_root(board, project: str = "") -> tuple[Path | None, str]:
    """Resolve workspace root for a project key or the default board repo_root."""
    proj_key = str(project or "").strip()
    if board is not None and proj_key:
        try:
            proj = board.storage.get_project(proj_key)
            if isinstance(proj, dict) and proj.get("rootPath"):
                p = Path(str(proj["rootPath"])).resolve()
                if p.is_dir():
                    return p, proj_key
        except Exception:
            pass
    if board is not None:
        raw = getattr(board, "repo_root", None) or getattr(getattr(board, "runner", None), "repo_root", None)
        if raw:
            p = Path(str(raw)).resolve()
            if p.is_dir():
                return p, proj_key or "default"
    return None, proj_key or "default"


def _render_markdown(
    q_text: str,
    scanned_count: int,
    budget: int,
    elapsed_ms: int,
    scope_conflicts: list[dict[str, Any]],
    code_hits: list[dict[str, Any]],
    doc_hits: list[dict[str, Any]],
    next_cmd: str,
    files_only: bool,
    active_notices: list[dict[str, Any]] | None = None,
) -> str:
    md_lines = [
        f"# Context Pack: {q_text}",
        f"- Scanned: {scanned_count} files | Budget: <= {budget} tokens | Elapsed: {elapsed_ms} ms",
    ]
    if active_notices:
        md_lines.append("")
        md_lines.append("## Active Gateway Notices (MUST READ)")
        for n in active_notices:
            md_lines.append(
                f"- #{n.get('id', '?')} [{str(n.get('level') or 'warn').upper()}][{n.get('scope') or 'global'}] "
                f"(剩 {n.get('remainingMin', 0)}m, 截止 {n.get('expiresAtIso', '')}): {n.get('content', '')}"
            )
    if scope_conflicts:
        md_lines.append("")
        md_lines.append("## Active Board Scope Conflicts")
        for c in scope_conflicts:
            md_lines.append(
                f"- Task #{c['taskId']} ({c['agent']}, {c['mode']}): {c['title']} "
                f"-> overlaps {', '.join(c['overlappingFiles'])}"
            )
    if code_hits:
        md_lines.append("")
        md_lines.append("## Code Entrypoints")
        for h in code_hits:
            md_lines.append(f"- `{h['path']}` (score={h['score']}, {h['lines']}L)")
            for s in h["symbols"]:
                md_lines.append(f"  - L{s['line']} [{s['kind']}] `{s['name']}` — {s['sig']}")
    if doc_hits:
        md_lines.append("")
        md_lines.append("## Relevant Doc Sections")
        for h in doc_hits:
            md_lines.append(f"- `{h['path']}` (score={h['score']})")
            for s in h["sections"]:
                md_lines.append(f"  - L{s['startLine']}-{s['endLine']}: {s['title']}")
    if next_cmd and not files_only:
        md_lines.append("")
        md_lines.append("## Next Step")
        md_lines.append(f"```sh\n{next_cmd}\n```")
    return "\n".join(md_lines)


def _enforce_markdown_budget(
    q_text: str,
    scanned_count: int,
    budget: int,
    elapsed_ms: int,
    scope_conflicts: list[dict[str, Any]],
    code_hits: list[dict[str, Any]],
    doc_hits: list[dict[str, Any]],
    next_cmd: str,
    files_only: bool,
    active_notices: list[dict[str, Any]] | None = None,
) -> tuple[str, int]:
    """Guarantee estimate_tokens(markdown) <= budget by iteratively trimming tail items."""
    def _build() -> str:
        return _render_markdown(
            q_text, scanned_count, budget, elapsed_ms,
            scope_conflicts, code_hits, doc_hits, next_cmd, files_only,
            active_notices=active_notices,
        )

    md = _build()
    if estimate_tokens(md) <= budget:
        return md, estimate_tokens(md)

    # 1. Trim symbol details from bottom code hits first.
    for h in reversed(code_hits):
        while h.get("symbols") and estimate_tokens(md) > budget:
            h["symbols"].pop()
            md = _build()
        if estimate_tokens(md) <= budget:
            return md, estimate_tokens(md)

    # 2. Trim doc sections, then drop lowest-ranked doc hits.
    for h in reversed(doc_hits):
        while h.get("sections") and estimate_tokens(md) > budget:
            h["sections"].pop()
            md = _build()
    while doc_hits and estimate_tokens(md) > budget:
        doc_hits.pop()
        md = _build()
    if estimate_tokens(md) <= budget:
        return md, estimate_tokens(md)

    # 3. Drop lowest-ranked code hits (keep top 1 if possible).
    while len(code_hits) > 1 and estimate_tokens(md) > budget:
        code_hits.pop()
        md = _build()
    if estimate_tokens(md) <= budget:
        return md, estimate_tokens(md)

    # 4. Final hard line-level cap for tiny budgets.
    lines = md.splitlines()
    while len(lines) > 2 and estimate_tokens("\n".join(lines)) > budget:
        lines.pop()
    md = "\n".join(lines)
    return md, estimate_tokens(md)


def build_context_pack(
    root: Path,
    query: str,
    *,
    budget_tokens: int = 1800,
    max_code: int = 8,
    max_docs: int = 5,
    files_only: bool = False,
    board=None,
    project: str = "",
) -> dict[str, Any]:
    """Build a strictly token-budgeted context pack for any repository + active Board overlay."""
    t0 = time.monotonic()
    q_text = str(query or "").strip()
    if not q_text:
        return {"ok": False, "error": "query is required"}
    if not root or not Path(root).is_dir():
        return {"ok": False, "error": f"workspace root not found: {root}"}

    budget = max(300, min(8000, int(budget_tokens or 1800)))
    try:
        from . import context_cochange, context_engine, notices_store

        res = context_engine.build_sota_context_pack(
            Path(root),
            q_text,
            budget_tokens=budget,
            max_code=max_code,
            max_docs=max_docs,
            files_only=files_only,
            board=board,
            project=project,
            state_dir=getattr(board, "dir", None),
            find_conflicts_fn=_find_scope_conflicts,
            compact_notices_fn=lambda b, project="": notices_store.compact_notices(b, project=project),
        )
        return context_cochange.enrich_with_cochange_and_blast_radius(
            Path(root),
            res,
            board=board,
            project=project,
            budget_tokens=budget,
            files_only=files_only,
            find_conflicts_fn=_find_scope_conflicts,
        )
    except Exception:
        pass
    q_terms = tokenize(q_text)
    if not q_terms:
        q_terms = [q_text.lower()]

    entries = _scan_workspace(Path(root))
    n_docs = max(1, len(entries))

    df: dict[str, int] = {t: 0 for t in q_terms}
    for e in entries:
        eterms = e["terms"]
        for t in q_terms:
            if t in eterms:
                df[t] += 1
    idf = {t: math.log((n_docs + 1.0) / (df[t] + 1.0)) + 1.0 for t in q_terms}

    scored_code: list[tuple[float, dict[str, Any], list[dict[str, Any]]]] = []
    scored_docs: list[tuple[float, dict[str, Any], list[dict[str, Any]]]] = []

    q_lower = q_text.lower()
    for e in entries:
        eterms = e["terms"]
        matched = [t for t in q_terms if t in eterms]
        if not matched:
            continue
        score = sum(idf[t] for t in matched)
        score *= 1.0 + 0.5 * (len(matched) / max(1, len(q_terms)))
        p_hits = sum(1 for t in q_terms if t in e["pathTerms"])
        score += p_hits * 1.8
        is_test = "/test" in ("/" + e["path"].lower()) or e["path"].lower().startswith("test")
        if is_test and "test" not in q_terms and "测试" not in q_terms:
            score *= 0.72

        if e["kind"] == "code":
            sym_hits: list[tuple[float, dict[str, Any]]] = []
            for r in e.get("routes") or []:
                r_low = r["route"].lower()
                if r_low in q_lower or any(t in r_low for t in q_terms):
                    sym_hits.append((6.0, {"kind": "route", "name": r["route"], "line": r["line"], "sig": r["sig"]}))
                    score += 3.5
            for s in e.get("symbols") or []:
                s_terms = set(tokenize(s["name"]))
                s_match = [t for t in q_terms if t in s_terms or t in s["name"].lower()]
                if s_match:
                    s_score = sum(idf[t] for t in s_match)
                    sym_hits.append((s_score, s))
                    score += 0.8 * s_score
            sym_hits.sort(key=lambda item: (-item[0], item[1]["line"]))
            top_syms = [item[1] for item in sym_hits[:4]]
            if not top_syms and e.get("symbols"):
                top_syms = e["symbols"][:2]
            scored_code.append((score, e, top_syms))
        else:
            sec_hits: list[tuple[float, dict[str, Any]]] = []
            for sec in e.get("sections") or []:
                sec_match = [t for t in q_terms if t in sec["terms"]]
                if sec_match:
                    sec_hits.append((sum(idf[t] for t in sec_match), sec))
            sec_hits.sort(key=lambda item: (-item[0], item[1]["startLine"]))
            top_secs = [
                {
                    "title": s["title"],
                    "startLine": s["startLine"],
                    "endLine": s["endLine"],
                    "preview": s["preview"],
                }
                for _, s in sec_hits[:3]
            ]
            if not top_secs and e.get("sections"):
                s0 = e["sections"][0]
                top_secs = [{"title": s0["title"], "startLine": s0["startLine"], "endLine": s0["endLine"], "preview": s0["preview"]}]
            scored_docs.append((score, e, top_secs))

    scored_code.sort(key=lambda item: (-item[0], item[1]["path"]))
    scored_docs.sort(key=lambda item: (-item[0], item[1]["path"]))

    code_hits: list[dict[str, Any]] = [
        {
            "path": e["path"],
            "score": round(score, 2),
            "lines": e.get("lines", 0),
            "symbols": [] if files_only else [
                {"kind": s["kind"], "name": s["name"], "line": s["line"], "sig": s["sig"]}
                for s in syms
            ],
        }
        for score, e, syms in scored_code[:max_code]
    ]

    doc_hits: list[dict[str, Any]] = [
        {
            "path": e["path"],
            "score": round(score, 2),
            "sections": [] if files_only else secs,
        }
        for score, e, secs in scored_docs[:max_docs]
    ]

    suggested_scope = [h["path"] for h in code_hits[:4]] or [h["path"] for h in doc_hits[:3]]
    scope_conflicts = _find_scope_conflicts(board, project, suggested_scope)
    active_notices: list[dict[str, Any]] = []
    try:
        from . import notices_store
        if board is not None and getattr(board, "storage", None) is not None:
            active_notices = notices_store.compact_notices(
                notices_store.list_active_notices(board.storage, project=project)
            )
    except Exception:
        active_notices = []
    next_cmd = (
        f'allharness claim --title "{q_text[:60]}" --scope ' + " ".join(suggested_scope)
        if suggested_scope else ""
    )

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    markdown, est_tokens = _enforce_markdown_budget(
        q_text, len(entries), budget, elapsed_ms,
        scope_conflicts, code_hits, doc_hits, next_cmd, files_only,
        active_notices=active_notices,
    )
    suggested_scope = [h["path"] for h in code_hits[:4]] or [h["path"] for h in doc_hits[:3]]

    out_pack = {
        "ok": True,
        "query": q_text,
        "project": project or "default",
        "root": str(Path(root).resolve()),
        "budgetTokens": budget,
        "estimatedTokens": est_tokens,
        "stats": {
            "scannedFiles": len(entries),
            "codeHits": len(code_hits),
            "docHits": len(doc_hits),
            "activeConflicts": len(scope_conflicts),
            "activeNotices": len(active_notices),
            "elapsedMs": elapsed_ms,
        },
        "activeNotices": active_notices,
        "scopeConflicts": scope_conflicts,
        "codeHits": code_hits,
        "docHits": doc_hits,
        "suggestedScope": suggested_scope,
        "nextCommand": next_cmd,
        "markdown": markdown,
    }
    try:
        from . import context_cochange
        return context_cochange.enrich_with_cochange_and_blast_radius(
            Path(root),
            out_pack,
            board=board,
            project=project,
            budget_tokens=budget,
            files_only=files_only,
            find_conflicts_fn=_find_scope_conflicts,
        )
    except Exception:
        return out_pack


def handle_context_pack_request(board, auth: dict[str, Any], query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
    """HTTP adapter for `/_board/api/context/pack` and `/_board/api/v1/context/pack`."""
    q_text = str(query.get("q", [""])[0] or query.get("query", [""])[0] or "").strip()
    if not q_text:
        return 400, {"ok": False, "error": "缺少查询词 q"}
    proj = str(auth.get("project") or "") if auth.get("role") == "project" else str(query.get("project", [""])[0] or "").strip()
    root_dir, resolved_proj = resolve_project_root(board, proj)
    if not root_dir:
        return 404, {"ok": False, "error": "未找到可用项目工作区路径"}
    try:
        budget = int(query.get("budgetTokens", ["1800"])[0] or 1800)
    except ValueError:
        budget = 1800
    files_only = str(query.get("filesOnly", ["0"])[0]).lower() in ("1", "true")
    res = build_context_pack(
        root_dir, q_text, budget_tokens=budget, files_only=files_only,
        board=board, project=resolved_proj,
    )
    return (200 if res.get("ok") else 400), res
