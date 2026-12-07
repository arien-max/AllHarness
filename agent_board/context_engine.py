"""SOTA zero-dependency workspace context indexing and packing engine.

Open-source algorithmic inspirations (pure Python 3.11+ stdlib):
- Aider RepoMap: AST/regex symbol extraction + file dependency graph + Personalized PageRank (PPR).
- Sourcegraph / Zoekt: BM25F multi-field scoring + 3-gram inverted index for exact/camelCase recall.
- Cormack et al. Reciprocal Rank Fusion (RRF, k=30) combining BM25F, 3-gram, and PPR rankings.
- Lin & Bilmes Submodular Knapsack Packing: greedy marginal-gain-per-token selection under budget.
"""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any

from . import env_compat, repo_context_fts

ENGINE_VERSION = "hybrid-bm25f-fts5-ppr-knapsack-v3"
SNAPSHOT_SCHEMA = 3

_IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "dist", "build", "target", ".next",
    ".nuxt", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    "backups", "logs", "var", env_compat.CONFIG_DIR_NAME, env_compat.LEGACY_CONFIG_DIR_NAME, ".idea", ".vscode",
})
_CODE_EXTS = frozenset({
    ".py", ".js", ".ts", ".jsx", ".tsx", ".vue", ".java", ".go", ".rs",
    ".kt", ".c", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".sh", ".ps1",
})
_DOC_EXTS = frozenset({".md", ".rst", ".txt", ".adoc"})
_MAX_FILE_BYTES = 256 * 1024
_FAST_SKIP_TTL_SEC = 15.0

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|_+|-+")
_PY_IMPORT_RE = re.compile(r"^\s*(?:from\s+([.\w]+)\s+import|import\s+([\w.,\s]+))", re.MULTILINE)
_JS_IMPORT_RE = re.compile(r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)['"]([^'"]+)['"]""")
_JAVA_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.MULTILINE)
_GO_IMPORT_RE = re.compile(r'^\s*"([^"]+)"', re.MULTILINE)
_JS_SYM_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(function|class)\s+([A-Za-z_$][\w$]*)"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(",
    re.MULTILINE,
)
_JAVA_TYPE_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:static\s+|final\s+|abstract\s+)*"
    r"(class|interface|enum|record)\s+([A-Za-z_]\w*)",
    re.MULTILINE,
)
_JAVA_METH_RE = re.compile(
    r"^\s*(?:public|private|protected)\s+(?:static\s+|final\s+|synchronized\s+)*"
    r"[A-Za-z_][\w<>\[\],.?]*\s+([A-Za-z_]\w*)\s*\([^;\r\n]{0,180}\)\s*\{",
    re.MULTILINE,
)
_GO_SYM_RE = re.compile(r"^\s*(?:func\s+(?:\([^)]+\)\s+)?([A-Za-z_]\w*)|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))", re.MULTILINE)
_RUST_SYM_RE = re.compile(r"^\s*(?:pub(?:\([^)]+\))?\s+)?(?:async\s+)?(fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)", re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$", re.MULTILINE)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, (ascii_chars + 3) // 4 + non_ascii)


def tokenize_text(text: str) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        low = raw.lower()
        out.append(low)
        parts = [p.lower() for p in _CAMEL_RE.split(raw) if len(p) >= 2]
        if len(parts) > 1:
            out.extend(parts)
    return out


def trigrams(text: str) -> set[str]:
    norm = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(norm) < 3:
        return {norm} if norm else set()
    return {norm[i : i + 3] for i in range(len(norm) - 2)}


def _safe_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _git_stamp(root: Path) -> tuple[int, int, int]:
    git_dir = root / ".git"
    return (
        _safe_mtime_ns(git_dir / "index"),
        _safe_mtime_ns(git_dir / "HEAD"),
        _safe_mtime_ns(root),
    )


def _find_brace_end(lines: list[str], start_idx: int) -> int:
    depth = 0
    seen_brace = False
    max_idx = min(len(lines), start_idx + 120)
    for i in range(start_idx, max_idx):
        line = lines[i]
        for ch in line:
            if ch == "{":
                depth += 1
                seen_brace = True
            elif ch == "}":
                depth -= 1
                if seen_brace and depth <= 0:
                    return i + 1
    return min(len(lines), start_idx + 1)


def _extract_py_symbols(src: str) -> tuple[list[dict[str, Any]], list[str]]:
    symbols: list[dict[str, Any]] = []
    imports: list[str] = []
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, TypeError):
        return symbols, imports
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "func"
            end_line = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
            symbols.append({
                "kind": kind,
                "name": node.name,
                "line": int(node.lineno),
                "endLine": end_line,
            })
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
    symbols.sort(key=lambda s: (s["line"], s["name"]))
    return symbols[:120], imports[:80]


def _extract_brace_symbols(src: str, ext: str) -> tuple[list[dict[str, Any]], list[str]]:
    lines = src.splitlines()
    symbols: list[dict[str, Any]] = []
    imports: list[str] = []
    if ext in {".js", ".ts", ".jsx", ".tsx", ".vue"}:
        for m in _JS_IMPORT_RE.finditer(src):
            imports.append(m.group(1))
        for m in _JS_SYM_RE.finditer(src):
            kind = m.group(1) or "func"
            name = m.group(2) or m.group(3) or ""
            if not name:
                continue
            start = src.count("\n", 0, m.start()) + 1
            symbols.append({"kind": kind, "name": name, "line": start, "endLine": _find_brace_end(lines, start - 1)})
    elif ext in {".java", ".kt", ".cs"}:
        for m in _JAVA_IMPORT_RE.finditer(src):
            imports.append(m.group(1))
        for m in _JAVA_TYPE_RE.finditer(src):
            start = src.count("\n", 0, m.start()) + 1
            symbols.append({"kind": m.group(1), "name": m.group(2), "line": start, "endLine": _find_brace_end(lines, start - 1)})
            if len(symbols) >= 50:
                break
        if len(symbols) < 50:
            for m in _JAVA_METH_RE.finditer(src):
                name = m.group(1)
                if not name or name in {"if", "for", "while", "switch", "catch"}:
                    continue
                start = src.count("\n", 0, m.start()) + 1
                symbols.append({"kind": "method", "name": name, "line": start, "endLine": _find_brace_end(lines, start - 1)})
                if len(symbols) >= 50:
                    break
    elif ext == ".go":
        for m in _GO_IMPORT_RE.finditer(src[:4096]):
            imports.append(m.group(1))
        for m in _GO_SYM_RE.finditer(src):
            name = m.group(1) or m.group(2) or ""
            if not name:
                continue
            start = src.count("\n", 0, m.start()) + 1
            symbols.append({"kind": "func" if m.group(1) else "type", "name": name, "line": start, "endLine": _find_brace_end(lines, start - 1)})
    elif ext == ".rs":
        for m in _RUST_SYM_RE.finditer(src):
            start = src.count("\n", 0, m.start()) + 1
            symbols.append({"kind": m.group(1), "name": m.group(2), "line": start, "endLine": _find_brace_end(lines, start - 1)})
    return symbols[:120], imports[:80]


def _extract_doc_headings(src: str) -> list[dict[str, Any]]:
    lines = src.splitlines()
    headings: list[dict[str, Any]] = []
    matches = list(_MD_HEADING_RE.finditer(src))
    for idx, m in enumerate(matches[:80]):
        start = src.count("\n", 0, m.start()) + 1
        next_start = src.count("\n", 0, matches[idx + 1].start()) if idx + 1 < len(matches) else len(lines)
        headings.append({
            "kind": f"h{len(m.group(1))}",
            "name": m.group(2).strip(),
            "line": start,
            "endLine": max(start, next_start),
        })
    return headings


def _parse_file_entry(root: Path, rel_path: str, mtime_ns: int, size: int) -> dict[str, Any] | None:
    full = root / rel_path
    ext = full.suffix.lower()
    is_doc = ext in _DOC_EXTS
    if not is_doc and ext not in _CODE_EXTS:
        return None
    try:
        raw = full.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    if is_doc:
        symbols = _extract_doc_headings(raw)
        imports: list[str] = []
    elif ext == ".py":
        symbols, imports = _extract_py_symbols(raw)
    else:
        symbols, imports = _extract_brace_symbols(raw, ext)
    preview_lines = raw.splitlines()[:24]
    sym_text = " ".join(s["name"] for s in symbols)
    p_toks = tokenize_text(rel_path)
    s_toks = tokenize_text(sym_text)
    b_toks = tokenize_text(raw[:8192])
    tri_source = f"{rel_path} {sym_text} " + " ".join(preview_lines[:10])
    return {
        "path": rel_path,
        "ext": ext,
        "isDoc": is_doc,
        "mtimeNs": mtime_ns,
        "size": size,
        "lineCount": raw.count("\n") + 1,
        "symbols": symbols,
        "imports": imports,
        "pTf": dict(Counter(p_toks)),
        "sTf": dict(Counter(s_toks)),
        "bTf": dict(Counter(b_toks).most_common(160)),
        "pLen": len(p_toks),
        "sLen": len(s_toks),
        "bLen": len(b_toks),
        "trigrams": sorted(trigrams(tri_source))[:180],
        "snippet": "\n".join(preview_lines[:12])[:900],
    }


def _list_candidate_files(root: Path) -> list[tuple[str, int, int]]:
    return repo_context_fts.fast_scandir_candidates(root)


@dataclass
class WorkspaceIndex:
    root: Path
    state_dir: Path | None = None
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    df: Counter[str] = field(default_factory=Counter)
    postings: dict[str, list[tuple[str, float]]] = field(default_factory=lambda: defaultdict(list))
    tri_index: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    adj_out: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    adj_in: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    avg_len: dict[str, float] = field(default_factory=lambda: {"path": 4.0, "sym": 8.0, "body": 80.0})
    last_stamp: tuple[int, int, int] = (0, 0, 0)
    last_scan_mono: float = 0.0
    lock: threading.RLock = field(default_factory=threading.RLock)
    _bg_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _bg_refreshing: bool = field(default=False, init=False, repr=False)
    _hydrated_legacy: bool = field(default=False, init=False, repr=False)
    _fts_store: repo_context_fts.PersistentContextStore | None = field(default=None, init=False, repr=False)

    def _store(self) -> repo_context_fts.PersistentContextStore:
        if self._fts_store is None:
            self._fts_store = repo_context_fts.PersistentContextStore(self.root, state_dir=self.state_dir)
        return self._fts_store

    def _snapshot_path(self) -> Path:
        base = self.state_dir if self.state_dir else Path(tempfile.gettempdir()) / "allharness-ctx-cache"
        base.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(str(self.root).encode("utf-8", errors="ignore")).hexdigest()[:16]
        return base / f"repo_ctx_v{SNAPSHOT_SCHEMA}_{digest}.json.gz"

    def load_snapshot(self) -> bool:
        snap = self._snapshot_path()
        if not snap.exists():
            return False
        try:
            with gzip.open(snap, "rt", encoding="utf-8") as fh:
                payload = json.load(fh)
            if int(payload.get("schema") or 0) != SNAPSHOT_SCHEMA:
                return False
            files = payload.get("files") or {}
            if not isinstance(files, dict):
                return False
            self.files = files
            self._rebuild_inverted_structures()
            return True
        except Exception:
            return False

    def save_snapshot(self) -> None:
        snap = self._snapshot_path()
        tmp = snap.with_suffix(".tmp")
        try:
            payload = {"schema": SNAPSHOT_SCHEMA, "root": str(self.root), "files": self.files}
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=1) as fh:
                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, snap)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _rebuild_inverted_structures(self) -> None:
        df: Counter[str] = Counter()
        tri: dict[str, set[str]] = defaultdict(set)
        len_sums = {"path": 0, "sym": 0, "body": 0}
        stem_map: dict[str, list[str]] = defaultdict(list)
        mod_map: dict[str, str] = {}

        for rel, entry in self.files.items():
            p_tf = entry.get("pTf") or {}
            s_tf = entry.get("sTf") or {}
            b_tf = entry.get("bTf") or {}
            for tok in set(p_tf) | set(s_tf) | set(b_tf):
                df[tok] += 1
            for tg in entry.get("trigrams") or []:
                tri[tg].add(rel)
            len_sums["path"] += int(entry.get("pLen") or 0)
            len_sums["sym"] += int(entry.get("sLen") or 0)
            len_sums["body"] += int(entry.get("bLen") or 0)
            p = Path(rel)
            stem_map[p.stem.lower()].append(rel)
            mod_dotted = rel.rsplit(".", 1)[0].replace("/", ".")
            mod_map[mod_dotted.lower()] = rel

        n = max(1, len(self.files))
        self.df = df
        self.tri_index = tri
        self.avg_len = {
            "path": max(1.0, len_sums["path"] / n),
            "sym": max(1.0, len_sums["sym"] / n),
            "body": max(1.0, len_sums["body"] / n),
        }

        weights = {"path": 3.2, "sym": 2.6, "body": 1.0}
        b_params = {"path": 0.4, "sym": 0.5, "body": 0.75}
        postings: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for rel, entry in self.files.items():
            p_tf = entry.get("pTf") or {}
            s_tf = entry.get("sTf") or {}
            b_tf = entry.get("bTf") or {}
            p_norm = 1.0 - b_params["path"] + b_params["path"] * (max(1, int(entry.get("pLen") or 0)) / self.avg_len["path"])
            s_norm = 1.0 - b_params["sym"] + b_params["sym"] * (max(1, int(entry.get("sLen") or 0)) / self.avg_len["sym"])
            b_norm = 1.0 - b_params["body"] + b_params["body"] * (max(1, int(entry.get("bLen") or 0)) / self.avg_len["body"])
            for tok in set(p_tf) | set(s_tf) | set(b_tf):
                pseudo_tf = (
                    weights["path"] * (p_tf.get(tok, 0) / p_norm)
                    + weights["sym"] * (s_tf.get(tok, 0) / s_norm)
                    + weights["body"] * (b_tf.get(tok, 0) / b_norm)
                )
                if pseudo_tf > 0.0:
                    postings[tok].append((rel, pseudo_tf))
        self.postings = postings

        adj_out: dict[str, set[str]] = defaultdict(set)
        adj_in: dict[str, set[str]] = defaultdict(set)
        for rel, entry in self.files.items():
            rel_dir = Path(rel).parent
            for imp in entry.get("imports") or []:
                imp_clean = imp.lstrip("./").replace("\\", "/")
                target: str | None = None
                if imp.startswith("."):
                    cand_dir = (rel_dir / imp_clean).as_posix()
                    for ext in (".py", ".ts", ".tsx", ".js", ".jsx", ".vue"):
                        if f"{cand_dir}{ext}" in self.files:
                            target = f"{cand_dir}{ext}"
                            break
                if not target:
                    mod_key = imp_clean.replace("/", ".").lower()
                    if mod_key in mod_map:
                        target = mod_map[mod_key]
                    else:
                        last = imp_clean.replace(".", "/").rsplit("/", 1)[-1].lower()
                        cands = stem_map.get(last) or []
                        if len(cands) == 1:
                            target = cands[0]
                if target and target != rel:
                    adj_out[rel].add(target)
                    adj_in[target].add(rel)
        self.adj_out = adj_out
        self.adj_in = adj_in

    def _hydrate_if_empty(self) -> bool:
        if self.files:
            if not self.df:
                with self.lock:
                    if self.files and not self.df:
                        self._rebuild_inverted_structures()
            return True
        with self.lock:
            if self.files:
                if not self.df:
                    self._rebuild_inverted_structures()
                return True
            store = self._store()
            persisted = store.load_all_entries()
            if persisted:
                self.files = persisted
                self._rebuild_inverted_structures()
                return True
            if self.load_snapshot() and self.files:
                self._hydrated_legacy = True
                if not self.df:
                    self._rebuild_inverted_structures()
                return True
            return False

    def _trigger_bg_refresh(self) -> bool:
        with self._bg_lock:
            if self._bg_refreshing:
                return False
            self._bg_refreshing = True

        def _worker() -> None:
            try:
                self._run_incremental_scan()
            except Exception:
                pass
            finally:
                with self._bg_lock:
                    self._bg_refreshing = False

        threading.Thread(target=_worker, name="allharness-ctx-bg-scan", daemon=True).start()
        return True

    def _run_incremental_scan(self) -> tuple[int, bool]:
        stamp = _git_stamp(self.root)
        base_files = dict(self.files)
        candidates = _list_candidate_files(self.root)
        cand_map = {rel: (mtime_ns, size) for rel, mtime_ns, size in candidates}
        changed = False

        stale = [rel for rel in base_files if rel not in cand_map]
        for rel in stale:
            base_files.pop(rel, None)
            changed = True

        to_parse = [
            (rel, mtime_ns, size)
            for rel, mtime_ns, size in candidates
            if rel not in base_files
            or int(base_files[rel].get("mtimeNs") or 0) != mtime_ns
            or int(base_files[rel].get("size") or 0) != size
        ]
        upserted: list[dict[str, Any]] = []
        if to_parse:
            changed = True
            workers = min(8, max(2, (os.cpu_count() or 4)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(lambda args: _parse_file_entry(self.root, *args), to_parse))
            for entry in results:
                if entry is not None:
                    base_files[entry["path"]] = entry
                    upserted.append(entry)

        store = self._store()
        with self.lock:
            if self._hydrated_legacy and base_files:
                store.apply_delta(removed_paths=[], upserted_entries=list(base_files.values()))
                self._hydrated_legacy = False
            elif stale or upserted:
                store.apply_delta(removed_paths=stale, upserted_entries=upserted)

            need_rebuild = changed or not self.df or len(base_files) != len(self.files)
            self.files = base_files
            if need_rebuild:
                self._rebuild_inverted_structures()

            self.last_stamp = stamp
            self.last_scan_mono = time.monotonic()
            total = len(self.files)
        if changed:
            self.save_snapshot()
        return total, changed

    def refresh(self, *, force: bool = False, swr: bool = False) -> tuple[int, bool]:
        now = time.monotonic()
        stamp = _git_stamp(self.root)
        if (
            not force
            and self.files
            and self.df
            and stamp == self.last_stamp
            and (now - self.last_scan_mono) < _FAST_SKIP_TTL_SEC
        ):
            return len(self.files), False

        if not force and self._hydrate_if_empty():
            now = time.monotonic()
            if stamp == self.last_stamp and (now - self.last_scan_mono) < _FAST_SKIP_TTL_SEC:
                return len(self.files), False
            self._trigger_bg_refresh()
            return len(self.files), False

        return self._run_incremental_scan()

    def _bm25f_scores(self, q_tokens: list[str]) -> dict[str, float]:
        n_docs = max(1, len(self.files))
        k1 = 1.4
        scores: dict[str, float] = {}
        for tok in dict.fromkeys(q_tokens):
            df = self.df.get(tok, 0)
            if df <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for rel, pseudo_tf in self.postings.get(tok, ()):
                scores[rel] = scores.get(rel, 0.0) + idf * ((pseudo_tf * (k1 + 1.0)) / (pseudo_tf + k1))
        return scores

    def _trigram_scores(self, query: str) -> dict[str, float]:
        q_tris = trigrams(query)
        if not q_tris:
            return {}
        counts: Counter[str] = Counter()
        for tg in q_tris:
            for rel in self.tri_index.get(tg, ()):
                counts[rel] += 1
        denom = float(len(q_tris))
        return {rel: cnt / denom for rel, cnt in counts.items() if cnt > 0}

    def _ppr_scores(self, seeds: dict[str, float], iterations: int = 6, alpha: float = 0.82) -> dict[str, float]:
        if not seeds:
            return {}
        total_seed = sum(seeds.values())
        if total_seed <= 0:
            return {}
        personalization = {k: v / total_seed for k, v in seeds.items()}
        rank = dict(personalization)
        for _ in range(iterations):
            nxt: dict[str, float] = {k: (1.0 - alpha) * v for k, v in personalization.items()}
            for node, val in rank.items():
                neighbors = self.adj_out.get(node, set()) | self.adj_in.get(node, set())
                if not neighbors:
                    nxt[node] = nxt.get(node, 0.0) + alpha * val
                    continue
                share = alpha * val / float(len(neighbors))
                for nb in neighbors:
                    nxt[nb] = nxt.get(nb, 0.0) + share
            rank = nxt
        return rank

    def search(self, query: str, *, max_code: int = 8, max_docs: int = 5) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        q_tokens = tokenize_text(query)
        bm25 = self._bm25f_scores(q_tokens)
        tri = self._trigram_scores(query)
        fts = self._store().fts_rank(query, limit=80)

        seed_scores = dict(bm25)
        for rel, f_sc in fts.items():
            seed_scores[rel] = seed_scores.get(rel, 0.0) + f_sc * 0.5
        top_seeds = dict(sorted(seed_scores.items(), key=lambda kv: kv[1], reverse=True)[:12])
        ppr = self._ppr_scores(top_seeds)

        bm25_rank = {rel: idx + 1 for idx, (rel, _) in enumerate(sorted(bm25.items(), key=lambda kv: kv[1], reverse=True)[:80])}
        fts_rank = {rel: idx + 1 for idx, (rel, _) in enumerate(sorted(fts.items(), key=lambda kv: kv[1], reverse=True)[:80])}
        tri_rank = {rel: idx + 1 for idx, (rel, _) in enumerate(sorted(tri.items(), key=lambda kv: kv[1], reverse=True)[:80])}
        ppr_rank = {rel: idx + 1 for idx, (rel, _) in enumerate(sorted(ppr.items(), key=lambda kv: kv[1], reverse=True)[:80])}

        rrf_k = 30.0
        fused: dict[str, float] = {}
        all_cands = set(bm25_rank) | set(fts_rank) | set(tri_rank) | set(ppr_rank)
        for rel in all_cands:
            score = 0.0
            if rel in bm25_rank:
                score += 1.0 / (rrf_k + bm25_rank[rel])
            if rel in fts_rank:
                score += 0.90 / (rrf_k + fts_rank[rel])
            if rel in tri_rank:
                score += 0.75 / (rrf_k + tri_rank[rel])
            if rel in ppr_rank:
                score += 0.65 / (rrf_k + ppr_rank[rel])
            fused[rel] = score

        if not fused and self.files:
            for rel in sorted(self.files)[: max_code + max_docs]:
                fused[rel] = 0.01

        code_hits: list[dict[str, Any]] = []
        doc_hits: list[dict[str, Any]] = []
        q_set = set(q_tokens)

        for rel, score in sorted(fused.items(), key=lambda kv: kv[1], reverse=True):
            entry = self.files.get(rel)
            if not entry:
                continue
            matched_syms = []
            for sym in entry.get("symbols") or []:
                s_toks = set(tokenize_text(sym["name"]))
                sym_score = len(q_set & s_toks)
                if sym_score > 0 or not matched_syms:
                    matched_syms.append((sym_score, sym))
            matched_syms.sort(key=lambda item: (-item[0], item[1]["line"]))
            top_syms = [item[1] for item in matched_syms[:6]]
            hit = {
                "path": rel,
                "score": round(score * 100.0, 2),
                "lineCount": entry.get("lineCount", 0),
                "symbols": top_syms,
                "matchedTerms": sorted(q_set & (set(entry.get("pTf") or {}) | set(entry.get("sTf") or {})))[:8],
                "snippet": entry.get("snippet", ""),
                "imports": (entry.get("imports") or [])[:8],
            }
            if top_syms:
                hit["startLine"] = top_syms[0]["line"]
                hit["endLine"] = top_syms[0]["endLine"]
            if entry.get("isDoc"):
                if len(doc_hits) < max_docs:
                    doc_hits.append(hit)
            else:
                if len(code_hits) < max_code:
                    code_hits.append(hit)
            if len(code_hits) >= max_code and len(doc_hits) >= max_docs:
                break

        edges: list[dict[str, str]] = []
        selected_paths = {h["path"] for h in code_hits}
        for src in selected_paths:
            for dst in sorted(self.adj_out.get(src, ())):
                if dst in selected_paths or dst in fused:
                    edges.append({"from": src, "to": dst})
                if len(edges) >= 24:
                    break
        graph_summary = {
            "nodes": len(selected_paths),
            "edges": edges[:24],
        }
        return code_hits, doc_hits, graph_summary


_INDEX_REGISTRY: dict[str, WorkspaceIndex] = {}
_REGISTRY_LOCK = threading.Lock()


def get_workspace_index(root: Path, state_dir: Path | None = None) -> WorkspaceIndex:
    resolved = str(Path(root).resolve())
    with _REGISTRY_LOCK:
        idx = _INDEX_REGISTRY.get(resolved)
        if idx is None:
            idx = WorkspaceIndex(root=Path(resolved), state_dir=state_dir)
            _INDEX_REGISTRY[resolved] = idx
        elif state_dir is not None and idx.state_dir is None:
            idx.state_dir = state_dir
        return idx


def _submodular_pack(
    query: str,
    project: str,
    code_hits: list[dict[str, Any]],
    doc_hits: list[dict[str, Any]],
    notices: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    budget_tokens: int,
    files_only: bool,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Lin & Bilmes greedy submodular knapsack packing under token budget."""
    header_lines = [
        f"# Context Pack ({ENGINE_VERSION})",
        f"- Project: `{project or 'workspace'}` | Query: `{query}` | Budget: `{budget_tokens}` tokens",
    ]
    if conflicts:
        header_lines.append(f"- Scope Conflicts ({len(conflicts)}): " + ", ".join(str(c.get("taskId") or c.get("scope") or "") for c in conflicts[:4]))
    if notices:
        header_lines.append(f"- Active Notices ({len(notices)}): " + "; ".join(str(n.get("title") or n.get("message") or "")[:60] for n in notices[:3]))

    packed_lines = list(header_lines)
    used_tokens = estimate_tokens("\n".join(packed_lines))
    seen_dirs: Counter[str] = Counter()
    kept_code: list[dict[str, Any]] = []
    kept_docs: list[dict[str, Any]] = []

    candidates: list[tuple[str, dict[str, Any]]] = [("code", h) for h in code_hits] + [("doc", h) for h in doc_hits]
    remaining = list(candidates)
    while remaining:
        best_idx = -1
        best_ratio = -1.0
        best_block = ""
        best_cost = 0
        for i, (kind, hit) in enumerate(remaining):
            syms = ", ".join(f"{s['name']}:{s['line']}-{s['endLine']}" for s in (hit.get("symbols") or [])[:4])
            if files_only:
                block = f"- `{hit['path']}` ({hit['score']}) [{syms}]"
            else:
                block = f"### `{hit['path']}` (score={hit['score']}, lines={hit['lineCount']})\n"
                if syms:
                    block += f"Symbols: {syms}\n"
                if hit.get("snippet"):
                    block += f"```\n{hit['snippet'][:420]}\n```"
            cost = max(8, estimate_tokens(block))
            if used_tokens + cost > budget_tokens and (kept_code or kept_docs):
                continue
            parent_dir = str(Path(hit["path"]).parent)
            diversity_penalty = 1.0 / (1.0 + 0.45 * seen_dirs[parent_dir])
            gain = float(hit.get("score") or 1.0) * diversity_penalty * (1.15 if kind == "code" else 0.85)
            ratio = gain / float(cost)
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = i
                best_block = block
                best_cost = cost
        if best_idx < 0:
            break
        kind, hit = remaining.pop(best_idx)
        seen_dirs[str(Path(hit["path"]).parent)] += 1
        packed_lines.append(best_block)
        used_tokens += best_cost
        if kind == "code":
            kept_code.append(hit)
        else:
            kept_docs.append(hit)
        if used_tokens >= budget_tokens:
            break

    return "\n".join(packed_lines), kept_code, kept_docs


def build_sota_context_pack(
    root: Path,
    query: str,
    *,
    budget_tokens: int = 1800,
    max_code: int = 8,
    max_docs: int = 5,
    files_only: bool = False,
    board: Any = None,
    project: str = "",
    state_dir: Path | None = None,
    find_conflicts_fn: Any = None,
    compact_notices_fn: Any = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    resolved_root = Path(root).resolve()
    idx = get_workspace_index(resolved_root, state_dir=state_dir or getattr(board, "dir", None))
    scanned_files, _ = idx.refresh(swr=True)
    code_hits, doc_hits, graph_summary = idx.search(query, max_code=max_code, max_docs=max_docs)

    suggested_scope = [h["path"] for h in code_hits[:4]]
    conflicts = find_conflicts_fn(board, project, suggested_scope) if callable(find_conflicts_fn) and board is not None else []
    notices = compact_notices_fn(board, project=project) if callable(compact_notices_fn) and board is not None else []

    markdown, kept_code, kept_docs = _submodular_pack(
        query, project, code_hits, doc_hits, notices, conflicts, max(200, int(budget_tokens or 1800)), files_only
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    scope_arg = " ".join(suggested_scope[:3]) or "<path>"
    return {
        "ok": True,
        "engine": ENGINE_VERSION,
        "query": query,
        "project": project,
        "root": str(resolved_root),
        "budgetTokens": int(budget_tokens or 1800),
        "estimatedTokens": estimate_tokens(markdown),
        "stats": {
            "scannedFiles": scanned_files,
            "codeHits": len(kept_code),
            "docHits": len(kept_docs),
            "activeConflicts": len(conflicts),
            "activeNotices": len(notices),
            "elapsedMs": elapsed_ms,
        },
        "activeNotices": notices,
        "scopeConflicts": conflicts,
        "codeHits": kept_code,
        "docHits": kept_docs,
        "dependencyGraph": graph_summary,
        "pyramid": {
            "L0": {
                "project": project or resolved_root.name,
                "scannedFiles": scanned_files,
                "topPaths": suggested_scope,
                "conflicts": len(conflicts),
            },
            "L1": [
                {
                    "path": h["path"],
                    "score": h["score"],
                    "symbols": [{"name": s["name"], "line": s["line"], "endLine": s["endLine"]} for s in (h.get("symbols") or [])[:4]],
                }
                for h in kept_code[:6]
            ],
            "L2": [{"path": h["path"], "snippet": h.get("snippet", "")[:320]} for h in kept_code[:4]],
            "L3": {"docHits": [h["path"] for h in kept_docs]},
        },
        "suggestedScope": suggested_scope,
        "nextCommand": f'allharness claim --title "{query[:48]}" --scope {scope_arg}',
        "markdown": markdown,
    }
