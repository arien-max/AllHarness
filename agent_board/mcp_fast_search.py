"""High-speed directory tree cache, streaming Early-Exit rg search, hybrid index & symbol cache.

Pure-stdlib module complementing `mcp_fs_io.py` and `mcp_ext.py` for AllHarness Gateway MCP.
"""
from __future__ import annotations

import ast
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any

from . import mcp_fs_cache, mcp_tool_ergonomics

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SEARCH_WORKERS = 8

_FILE_TYPE_GLOBS: dict[str, tuple[str, ...]] = {
    "py": ("*.py",),
    "python": ("*.py",),
    "js": ("*.js", "*.mjs", "*.cjs", "*.jsx"),
    "ts": ("*.ts", "*.tsx"),
    "java": ("*.java",),
    "vue": ("*.vue",),
    "md": ("*.md", "*.mdx"),
    "json": ("*.json",),
    "css": ("*.css", "*.scss", "*.less"),
    "html": ("*.html", "*.htm"),
    "go": ("*.go",),
    "rs": ("*.rs",),
    "rust": ("*.rs",),
    "yaml": ("*.yml", "*.yaml"),
    "yml": ("*.yml", "*.yaml"),
    "sh": ("*.sh", "*.bash"),
    "ps1": ("*.ps1",),
    "sql": ("*.sql",),
    "xml": ("*.xml",),
}

_EXT_CODE_LANGS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".java", ".go", ".rs"})
_JS_DEF_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\("
    r"|^\s*(?:export\s+(?:default\s+)?)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>"
)
_JAVA_DEF_RE = re.compile(
    r"^\s*(?:public|private|protected)?\s*(?:static\s+|final\s+|abstract\s+)*"
    r"(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_JAVA_METHOD_RE = re.compile(
    r"^\s*(?:public|private|protected|static|final|synchronized|abstract|default|\s)+"
    r"[A-Za-z0-9_<>\[\], ?]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_GO_DEF_RE = re.compile(
    r"^\s*func\s+(?:\([^)]+\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\("
    r"|^\s*type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b"
)
_RS_DEF_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]+\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]"
    r"|^\s*(?:pub(?:\([^)]+\))?\s+)?(?:struct|enum|trait|impl)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)


def _fs():
    from . import mcp_fs
    return mcp_fs


def _safe_mtime_ns(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0


def _normalize_glob_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(",") if s.strip()]
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    return []


def _match_any_glob(rel_l: str, name_l: str, patterns: list[str]) -> bool:
    for g in patterns:
        gl = g.lower().replace("\\", "/")
        while gl.startswith("./"):
            gl = gl[2:]
        if fnmatch.fnmatch(name_l, gl) or fnmatch.fnmatch(rel_l, gl):
            return True
    return False


# ── Directory Tree Cache ─────────────────────────────────────────────────────


class DirTreeCache:
    """Short-TTL + write-epoch-guarded directory & file list cache per repository root."""

    def __init__(self, ttl_sec: float = 1.5, max_roots: int = 16) -> None:
        self._ttl = ttl_sec
        self._max_roots = max_roots
        self._lock = threading.Lock()
        self._scan_locks: dict[str, threading.Lock] = {}
        self._write_epoch: dict[str, int] = {}
        self._entries: OrderedDict[str, tuple[float, int, tuple[int, int, int, int], tuple[str, ...], tuple[str, ...]]] = OrderedDict()

    @staticmethod
    def _root_sig(root: Path) -> tuple[int, int, int, int]:
        # Sample immediate non-skipped top-level subdir mtimes (<0.3ms) so nested additions invalidate faster
        sub_sig = 0
        try:
            fs = _fs()
            with os.scandir(root) as it:
                for ent in it:
                    if ent.is_dir(follow_symlinks=False) and ent.name.lower() not in fs._SCAN_SKIP_DIR_NAMES:
                        try:
                            sub_sig ^= (hash(ent.name) ^ ent.stat(follow_symlinks=False).st_mtime_ns)
                        except OSError:
                            pass
        except OSError:
            pass
        return (
            _safe_mtime_ns(root),
            _safe_mtime_ns(root / ".git" / "index"),
            _safe_mtime_ns(root / ".git" / "HEAD"),
            sub_sig,
        )

    @staticmethod
    def _scan_tree(root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
        fs = _fs()
        files: list[str] = []
        dirs_set: set[str] = set()
        rg_bin = shutil.which("rg")
        if rg_bin:
            cmd = [rg_bin, "--files", "--color", "never"]
            for d in fs._SCAN_SKIP_DIR_NAMES:
                cmd.extend(["--glob", f"!{d}/**"])
            for extra_d in (".agents", "var", "logs", "backups", "node_modules", "target", "dist", "__pycache__"):
                cmd.extend(["--glob", f"!{extra_d}/**"])
            for p in fs.DENY_PATH_PREFIXES:
                cmd.extend(["--glob", f"!{p}/**"])
            cmd.append(".")
            try:
                proc = subprocess.run(
                    cmd, cwd=str(root), capture_output=True, text=True, timeout=10,
                    encoding="utf-8", errors="replace", creationflags=_CREATE_NO_WINDOW,
                )
                if proc.returncode in (0, 1):
                    for raw_ln in proc.stdout.splitlines():
                        rel = raw_ln.strip().replace("\\", "/")
                        while rel.startswith("./"):
                            rel = rel[2:]
                        if not rel or rel.startswith("../") or rel == "..":
                            continue
                        if fs._is_denied_rel(rel):
                            continue
                        files.append(rel)
                        if "/" in rel:
                            parts = rel.split("/")
                            for idx in range(1, len(parts)):
                                dirs_set.add("/".join(parts[:idx]))
                    # Include explicitly allowlisted files (e.g. .allharness/gateway-rules.md)
                    for allow_rel in getattr(fs, "ALLOW_PATHS", ()):
                        if (root / allow_rel).is_file() and allow_rel not in files:
                            files.append(allow_rel)
                            if "/" in allow_rel:
                                dirs_set.add(allow_rel.rsplit("/", 1)[0])
                    # Include immediate non-skipped directories that might be empty
                    try:
                        with os.scandir(root) as it:
                            for ent in it:
                                if ent.is_dir(follow_symlinks=False):
                                    dname = ent.name
                                    if dname.lower() not in fs._SCAN_SKIP_DIR_NAMES and not fs._is_denied_rel(dname):
                                        dirs_set.add(dname)
                    except OSError:
                        pass
                    files.sort()
                    return tuple(files), tuple(sorted(dirs_set))
            except Exception:
                files = []
                dirs_set = set()

        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
            if rel_dir == ".":
                rel_dir = ""
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d.lower() in fs._SCAN_SKIP_DIR_NAMES:
                    continue
                d_rel = f"{rel_dir}/{d}" if rel_dir else d
                if any(d_rel == p or d_rel.startswith(p + "/") for p in fs.DENY_PATH_PREFIXES):
                    continue
                kept_dirs.append(d)
                if not fs._is_denied_rel(d_rel):
                    dirs_set.add(d_rel)
            dirnames[:] = kept_dirs
            for fname in sorted(filenames):
                rel = f"{rel_dir}/{fname}" if rel_dir else fname
                if not fs._is_denied_rel(rel):
                    files.append(rel)
        return tuple(sorted(files)), tuple(sorted(dirs_set))

    def notify_write(self, root: str | Path | None) -> None:
        """Synchronously bump write epoch & invalidate cache so write-then-find is immediately consistent."""
        if root is None:
            return
        try:
            key = os.path.normcase(str(Path(root).resolve()))
        except OSError:
            key = os.path.normcase(str(root))
        with self._lock:
            self._write_epoch[key] = int(self._write_epoch.get(key, 0)) + 1
            self._entries.pop(key, None)

    def get_tree(self, root: Path, *, fresh: bool = False) -> tuple[tuple[str, ...], tuple[str, ...]]:
        resolved = root.resolve()
        key = os.path.normcase(str(resolved))
        sig = self._root_sig(resolved)
        now = time.monotonic()
        with self._lock:
            cur_epoch = int(self._write_epoch.get(key, 0))
            if not fresh:
                cached = self._entries.get(key)
                if cached is not None:
                    ts, c_epoch, old_sig, files, dirs = cached
                    if c_epoch == cur_epoch and (now - ts) <= self._ttl and old_sig == sig:
                        self._entries.move_to_end(key)
                        return files, dirs
            scan_lock = self._scan_locks.setdefault(key, threading.Lock())

        with scan_lock:
            with self._lock:
                cur_epoch = int(self._write_epoch.get(key, 0))
                if not fresh:
                    cached = self._entries.get(key)
                    if cached is not None:
                        ts, c_epoch, old_sig, files, dirs = cached
                        if c_epoch == cur_epoch and (time.monotonic() - ts) <= self._ttl and old_sig == sig:
                            self._entries.move_to_end(key)
                            return files, dirs
            files, dirs = self._scan_tree(resolved)
            with self._lock:
                self._entries[key] = (time.monotonic(), cur_epoch, sig, files, dirs)
                self._entries.move_to_end(key)
                while len(self._entries) > self._max_roots:
                    self._entries.popitem(last=False)
            return files, dirs

    def invalidate(self, root: str | Path | None = None) -> None:
        with self._lock:
            if root is None:
                self._entries.clear()
                return
            try:
                key = os.path.normcase(str(Path(root).resolve()))
            except OSError:
                key = os.path.normcase(str(root))
            self._write_epoch[key] = int(self._write_epoch.get(key, 0)) + 1
            self._entries.pop(key, None)


DIR_TREE_CACHE = DirTreeCache()


def _fuzzy_subseq_score(query_l: str, rel_l: str) -> float:
    """Fast subsequence match score favoring basename hits and contiguous runs."""
    if not query_l:
        return 0.0
    name_l = rel_l.rsplit("/", 1)[-1]
    for target, bonus in ((name_l, 2.0), (rel_l, 1.0)):
        qi = 0
        qlen = len(query_l)
        streak = 0
        score = 0.0
        for ch in target:
            if qi < qlen and ch == query_l[qi]:
                streak += 1
                score += 1.0 + streak * 0.5
                qi += 1
            else:
                streak = 0
        if qi == qlen:
            return (score * bonus) / (len(target) + 1.0)
    return 0.0


def fast_fs_find_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Cached, fuzzy-capable file and directory discovery inside an authorized project."""
    fs = _fs()
    raw_path, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or "."), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_find",
        rel_path=raw_path,
        workspace_mode=str(args.get("workspace") or "auto"),
        task_id=int(args.get("taskId") or 0),
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], raw_path)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"目录不存在: {rel_posix or '.'}"}

    raw_pattern = str(args.get("pattern") or "*").strip() or "*"
    has_wildcard = any(ch in raw_pattern for ch in ("*", "?", "["))
    pat_lower = raw_pattern.lower()
    kind_filter = str(args.get("type") or "file").strip().lower()
    if kind_filter not in ("file", "dir", "all"):
        kind_filter = "file"
    limit = max(1, min(int(args.get("limit") or 120), 500))
    exclude_globs = _normalize_glob_list(args.get("excludeGlob"))
    sort_by = str(args.get("sortBy") or "name").strip().lower()
    if sort_by not in ("name", "relevance", "mtime", "size"):
        sort_by = "name"
    fuzzy_opt = args.get("fuzzy")

    root = Path(proj["root"]).resolve()
    fresh = bool(args.get("fresh", False))
    cached_files, cached_dirs = DIR_TREE_CACHE.get_tree(root, fresh=fresh)
    prefix = (rel_posix.rstrip("/") + "/") if rel_posix else ""

    pool: list[tuple[str, str]] = []
    if kind_filter in ("dir", "all"):
        for d in cached_dirs:
            if not prefix or d.startswith(prefix):
                pool.append((d, "dir"))
    if kind_filter in ("file", "all"):
        for f in cached_files:
            if not prefix or f.startswith(prefix):
                pool.append((f, "file"))

    def _not_excluded(rel_l: str, name_l: str) -> bool:
        return not (exclude_globs and _match_any_glob(rel_l, name_l, exclude_globs))

    matched: list[tuple[float, str, str]] = []
    if fuzzy_opt is not True:
        for rel, kind in pool:
            rel_l = rel.lower()
            name_l = rel_l.rsplit("/", 1)[-1]
            if not _not_excluded(rel_l, name_l):
                continue
            hit = (
                (fnmatch.fnmatch(name_l, pat_lower) or fnmatch.fnmatch(rel_l, pat_lower))
                if has_wildcard
                else (pat_lower in rel_l)
            )
            if hit:
                rel_score = 2.0 if pat_lower in name_l else 1.0
                if name_l == pat_lower:
                    rel_score = 4.0
                matched.append((rel_score, rel, kind))

    # Fuzzy fallback when explicitly enabled or non-wildcard substring found 0 hits
    if not matched and not has_wildcard and fuzzy_opt is not False and raw_pattern != "*":
        for rel, kind in pool:
            rel_l = rel.lower()
            name_l = rel_l.rsplit("/", 1)[-1]
            if not _not_excluded(rel_l, name_l):
                continue
            sc = _fuzzy_subseq_score(pat_lower, rel_l)
            if sc > 0.0:
                matched.append((sc, rel, kind))
        if matched:
            sort_by = "relevance"

    if sort_by == "relevance":
        matched.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    elif sort_by in ("mtime", "size"):
        with_stat: list[tuple[float, str, str, int]] = []
        for _, rel, kind in matched:
            try:
                st = (root / rel).stat()
                key_v = float(st.st_mtime_ns if sort_by == "mtime" else st.st_size)
                sz = int(st.st_size) if kind == "file" else 0
            except OSError:
                key_v = 0.0
                sz = 0
            with_stat.append((key_v, rel, kind, sz))
        with_stat.sort(key=lambda x: (-x[0], x[1]))
        truncated = len(with_stat) > limit
        entries = [
            {"path": rel, "type": kind, **({"size": sz} if kind == "file" else {})}
            for _, rel, kind, sz in with_stat[:limit]
        ]
        fs._step(ctx, "fs_scan", "按模式查找文件 (缓存)", target=rel_posix or ".", detail=f"pattern={raw_pattern[:40]} hits={len(entries)}")
        fs._audit(ctx, "fs_find", proj["key"], rel_posix or ".", "read", True, raw_pattern[:60])
        return {
            "ok": True,
            "project": proj["key"],
            "resolvedWorkspace": proj.get("isolationMode", "direct"),
            "path": rel_posix or ".",
            "pattern": raw_pattern,
            "count": len(entries),
            "truncated": truncated,
            "entries": entries,
        }
    else:
        matched.sort(key=lambda x: (x[1], x[2]))

    truncated = len(matched) > limit
    entries = []
    for _, rel, kind in matched[:limit]:
        item: dict[str, Any] = {"path": rel, "type": kind}
        if kind == "file":
            try:
                item["size"] = (root / rel).stat().st_size
            except OSError:
                pass
        entries.append(item)

    fs._step(ctx, "fs_scan", "按模式查找文件 (缓存)", target=rel_posix or ".", detail=f"pattern={raw_pattern[:40]} hits={len(entries)}")
    fs._audit(ctx, "fs_find", proj["key"], rel_posix or ".", "read", True, raw_pattern[:60])
    return {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": proj.get("isolationMode", "direct"),
        "path": rel_posix or ".",
        "pattern": raw_pattern,
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


# ── Cached Symbol Outlines & Fast References ─────────────────────────────────


_OUTLINE_LOCK = threading.Lock()
_OUTLINE_CACHE: OrderedDict[tuple[str, int, int], tuple[dict[str, Any], ...]] = OrderedDict()
_OUTLINE_MAX = 512


def _extract_python_outline(text: str, rel_posix: str) -> list[dict[str, Any]]:
    tree = ast.parse(text, filename=rel_posix)
    out: list[dict[str, Any]] = []

    def _visit(node: ast.AST, cls_prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                qname = f"{cls_prefix}.{child.name}" if cls_prefix else child.name
                out.append({
                    "name": child.name,
                    "qualifiedName": qname,
                    "kind": "class",
                    "line": int(child.lineno),
                    "endLine": int(getattr(child, "end_lineno", child.lineno) or child.lineno),
                    "signature": f"class {child.name}",
                    "path": rel_posix,
                })
                _visit(child, qname)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{cls_prefix}.{child.name}" if cls_prefix else child.name
                kind = "method" if cls_prefix else "function"
                args_n = [a.arg for a in child.args.args[:6]]
                if len(child.args.args) > 6:
                    args_n.append("...")
                prefix = "async def " if isinstance(child, ast.AsyncFunctionDef) else "def "
                out.append({
                    "name": child.name,
                    "qualifiedName": qname,
                    "kind": kind,
                    "line": int(child.lineno),
                    "endLine": int(getattr(child, "end_lineno", child.lineno) or child.lineno),
                    "signature": f"{prefix}{child.name}({', '.join(args_n)})",
                    "path": rel_posix,
                })

    _visit(tree)
    out.sort(key=lambda s: int(s["line"]))
    return out


def cached_outline_file(file_path: Path, rel_posix: str) -> list[dict[str, Any]]:
    """Return cached symbol outline with line, endLine, kind, qualifiedName, and signature."""
    try:
        st = file_path.stat()
    except OSError:
        return []
    key = (os.path.normcase(str(file_path.resolve())), st.st_mtime_ns, st.st_size)
    with _OUTLINE_LOCK:
        hit = _OUTLINE_CACHE.get(key)
        if hit is not None:
            _OUTLINE_CACHE.move_to_end(key)
            return [dict(item) for item in hit]

    try:
        if st.st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
            cf = mcp_fs_cache.FILE_CACHE.get_or_load(file_path)
            if cf.is_binary:
                return []
            text = cf.text
            lines = list(cf.lines)
        else:
            text = file_path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
    except OSError:
        return []

    ext = file_path.suffix.lower()
    symbols: list[dict[str, Any]] = []
    if ext == ".py":
        try:
            symbols = _extract_python_outline(text, rel_posix)
        except SyntaxError:
            symbols = []

    if not symbols and ext in _EXT_CODE_LANGS:
        from . import context_engine

        total_ln = len(lines)
        for idx, line in enumerate(lines, 1):
            name = ""
            kind = "function"
            if ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue"):
                m = _JS_DEF_RE.match(line)
                if m:
                    name = m.group(1) or m.group(2) or m.group(3) or ""
                    kind = "class" if m.group(2) else "function"
            elif ext == ".java":
                mc = _JAVA_DEF_RE.match(line)
                if mc:
                    name = mc.group(1)
                    kind = "type"
                else:
                    mm = _JAVA_METHOD_RE.match(line)
                    if mm and mm.group(1) not in (
                        "if", "for", "while", "switch", "catch", "new", "return",
                        "throw", "do", "else", "try", "finally", "yield", "await",
                        "case", "assert", "synchronized",
                    ):
                        first_tok = line.lstrip().split(None, 1)[0] if line.strip() else ""
                        if first_tok not in ("return", "new", "throw", "case", "else"):
                            name = mm.group(1)
                            kind = "method"
            elif ext == ".go":
                mg = _GO_DEF_RE.match(line)
                if mg:
                    name = mg.group(1) or mg.group(2) or ""
                    kind = "type" if mg.group(2) else "function"
            elif ext == ".rs":
                mr = _RS_DEF_RE.match(line)
                if mr:
                    name = mr.group(1) or mr.group(2) or ""
                    kind = "type" if mr.group(2) else "function"

            if name:
                end_ln = context_engine._find_brace_end(lines, idx - 1) if "{" in line or ext in (".java", ".go", ".rs") else min(total_ln, idx + 40)
                symbols.append({
                    "name": name,
                    "qualifiedName": name,
                    "kind": kind,
                    "line": idx,
                    "endLine": max(idx, end_ln),
                    "signature": line.strip()[:120],
                    "path": rel_posix,
                })

    frozen = tuple(dict(s) for s in symbols)
    with _OUTLINE_LOCK:
        _OUTLINE_CACHE[key] = frozen
        _OUTLINE_CACHE.move_to_end(key)
        while len(_OUTLINE_CACHE) > _OUTLINE_MAX:
            _OUTLINE_CACHE.popitem(last=False)
    return [dict(item) for item in frozen]


def resolve_symbol_span(file_path: Path, rel_posix: str, symbol_name: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Find a symbol's line span inside `file_path` (supports `Class.method` and `name`)."""
    syms = cached_outline_file(file_path, rel_posix)
    q = str(symbol_name or "").strip()
    if not q or not syms:
        return None, syms
    for s in syms:
        if s.get("qualifiedName") == q:
            return s, syms
    exact_name = [s for s in syms if s.get("name") == q]
    if exact_name:
        return exact_name[0], syms
    ql = q.lower()
    ci_hits = [s for s in syms if str(s.get("qualifiedName") or "").lower() == ql or str(s.get("name") or "").lower() == ql]
    if len(ci_hits) == 1:
        return ci_hits[0], syms
    return None, syms


def _enclosing_symbol(file_path: Path, rel_posix: str, line_no: int) -> dict[str, Any] | None:
    syms = cached_outline_file(file_path, rel_posix)
    best: dict[str, Any] | None = None
    best_span = 10**9
    for s in syms:
        s0 = int(s.get("line") or 0)
        s1 = int(s.get("endLine") or s0)
        if s0 <= line_no <= s1:
            span = s1 - s0
            if span < best_span:
                best_span = span
                best = {"name": s.get("qualifiedName") or s.get("name"), "kind": s.get("kind"), "line": s0, "endLine": s1}
    return best


# ── Streaming Early-Exit Search & Hybrid Smart Mode ──────────────────────────


def _rg_text(node: Any) -> str:
    if isinstance(node, dict):
        if "text" in node:
            return str(node["text"])
        if "bytes" in node:
            try:
                return base64.b64decode(node["bytes"]).decode("utf-8", errors="replace")
            except Exception:
                return ""
    return ""


def _norm_rg_rel(raw_p: str, root: Path) -> str:
    cleaned = raw_p.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    try:
        cand = Path(raw_p.strip())
        resolved = cand.resolve() if cand.is_absolute() else (root / cleaned).resolve()
        return resolved.relative_to(root).as_posix()
    except Exception:
        return cleaned.lstrip("/")


def _run_rg_streaming(
    cmd: list[str],
    *,
    root: Path,
    target: Path,
    rel_posix: str,
    mode: str,
    offset: int,
    max_results: int,
    max_per_file: int,
    context_lines: int,
    cancel_evt: Any,
    ctx: Any,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Run rg with streaming stdout + Early-Exit once enough matches are collected."""
    fs = _fs()
    proc: subprocess.Popen[str] | None = None
    timed_out = False
    timer: threading.Timer | None = None
    stderr_chunks: list[str] = []
    stderr_thread: threading.Thread | None = None

    def _kill_proc() -> None:
        nonlocal timed_out
        timed_out = True
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _drain_stderr(stream: Any) -> None:
        acc = 0
        try:
            for chunk in iter(lambda: stream.read(4096), ""):
                if acc < 8192:
                    stderr_chunks.append(chunk[: 8192 - acc])
                    acc += len(chunk)
        except Exception:
            pass

    try:
        proc = subprocess.Popen(
            cmd, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=_CREATE_NO_WINDOW,
        )
        if proc.stderr is not None:
            stderr_thread = threading.Thread(target=_drain_stderr, args=(proc.stderr,), daemon=True)
            stderr_thread.start()
        reg = getattr(ctx, "register_canceller", None)
        if callable(reg):
            reg(lambda: proc.kill() if proc and proc.poll() is None else None)
        timer = threading.Timer(12.0, _kill_proc)
        timer.daemon = True
        timer.start()

        matches: list[dict[str, Any]] = []
        limit_total = offset + max_results
        early_stopped = False

        if mode == "content":
            raw_hits: list[tuple[str, int, str]] = []
            ctx_by_file: dict[str, dict[int, str]] = {}
            per_file_cnt: dict[str, int] = {}
            denied_cache: dict[str, bool] = {}

            assert proc.stdout is not None
            for raw_ln in proc.stdout:
                if cancel_evt is not None and cancel_evt.is_set():
                    _kill_proc()
                    return False, [], "搜索已取消"
                raw_ln = raw_ln.strip()
                if not raw_ln:
                    continue
                try:
                    evt = json.loads(raw_ln)
                except Exception:
                    continue
                etype = evt.get("type")
                if etype not in ("match", "context"):
                    if etype == "end" and len(raw_hits) >= limit_total:
                        end_rel = _norm_rg_rel(_rg_text((evt.get("data") or {}).get("path")), root)
                        if end_rel == raw_hits[-1][0]:
                            early_stopped = True
                            break
                    continue
                data = evt.get("data") or {}
                raw_p = _rg_text(data.get("path"))
                if not raw_p:
                    continue
                rel = _norm_rg_rel(raw_p, root)
                is_den = denied_cache.get(rel)
                if is_den is None:
                    is_den = bool(fs._is_denied_rel(rel))
                    denied_cache[rel] = is_den
                if is_den:
                    continue
                ln_no = int(data.get("line_number") or 0)
                txt = _rg_text(data.get("lines")).rstrip("\r\n")
                if context_lines > 0 and ln_no > 0:
                    ctx_by_file.setdefault(rel, {})[ln_no] = txt
                if len(raw_hits) >= limit_total:
                    last_rel, last_ln, _ = raw_hits[-1]
                    if context_lines == 0 or (rel == last_rel and ln_no >= last_ln + context_lines) or rel != last_rel:
                        early_stopped = True
                        break
                    continue
                if etype == "match":
                    cnt = per_file_cnt.get(rel, 0)
                    if cnt >= max_per_file:
                        continue
                    per_file_cnt[rel] = cnt + 1
                    raw_hits.append((rel, ln_no, txt))

            for rel, ln_no, txt in raw_hits[offset:limit_total]:
                entry: dict[str, Any] = {"path": rel, "line": ln_no, "text": txt[:240]}
                if context_lines > 0:
                    fctx = ctx_by_file.get(rel) or {}
                    entry["before"] = [fctx[i][:200] for i in range(max(1, ln_no - context_lines), ln_no) if i in fctx]
                    entry["after"] = [fctx[i][:200] for i in range(ln_no + 1, ln_no + context_lines + 1) if i in fctx]
                matches.append(entry)
        else:
            seen_idx = 0
            assert proc.stdout is not None
            for raw_ln in proc.stdout:
                if cancel_evt is not None and cancel_evt.is_set():
                    _kill_proc()
                    return False, [], "搜索已取消"
                raw_ln = raw_ln.strip()
                if not raw_ln:
                    continue
                if mode == "files":
                    rel = _norm_rg_rel(raw_ln, root)
                    if fs._is_denied_rel(rel):
                        continue
                    if seen_idx >= offset:
                        matches.append({"path": rel})
                    seen_idx += 1
                else:
                    parts = raw_ln.rsplit(":", 1)
                    if len(parts) == 2:
                        rel = _norm_rg_rel(parts[0], root)
                        cnt_str = parts[1].strip()
                    elif target.is_file() and raw_ln.isdigit():
                        rel = rel_posix
                        cnt_str = raw_ln
                    else:
                        continue
                    if fs._is_denied_rel(rel):
                        continue
                    if seen_idx >= offset:
                        matches.append({"path": rel, "count": int(cnt_str) if cnt_str.isdigit() else 0})
                    seen_idx += 1
                if len(matches) >= max_results:
                    early_stopped = True
                    break

        if early_stopped and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if proc.stdout:
            proc.stdout.close()
        if stderr_thread is not None:
            stderr_thread.join(timeout=0.5)
        stderr_txt = "".join(stderr_chunks)
        if proc.stderr:
            try:
                proc.stderr.close()
            except Exception:
                pass
        try:
            rc = proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = proc.wait(timeout=1.0)
        if timed_out and not matches:
            return False, [], "搜索超时"
        if rc == 2 and not matches and not early_stopped and stderr_txt:
            return False, [], f"搜索参数错误: {stderr_txt.strip()[:200]}"
        if rc in (0, 1) or early_stopped or matches:
            return True, matches, ""
        return False, [], ""
    except Exception:
        return False, [], ""
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except Exception:
                pass


def _compile_search_pattern(
    query_list: list[str],
    *,
    is_regex: bool,
    case_sensitive: bool,
    word_boundary: bool,
    multiline: bool,
) -> tuple[re.Pattern[str] | None, str]:
    flags = 0 if case_sensitive else re.IGNORECASE
    if multiline:
        flags |= re.DOTALL
    try:
        parts = [q if is_regex else re.escape(q) for q in query_list[:10]]
        raw_pat = "|".join(f"(?:{p})" for p in parts) if len(parts) > 1 else parts[0]
        if word_boundary:
            raw_pat = rf"\b(?:{raw_pat})\b"
        return re.compile(raw_pat, flags), ""
    except re.error as exc:
        return None, f"无效正则表达式: {exc}"


def _inprocess_search_files(
    cand_files: list[tuple[str, Path]],
    *,
    pattern: re.Pattern[str],
    search_mode: str,
    offset: int,
    max_results: int,
    max_per_file: int,
    context_lines: int,
    cancel_evt: Any,
) -> list[dict[str, Any]]:
    """Zero-subprocess in-process search backed by FILE_CACHE."""
    fs = _fs()

    def _scan_one(item: tuple[str, Path]) -> list[dict[str, Any]]:
        rel, fpath = item
        if cancel_evt is not None and cancel_evt.is_set():
            return []
        try:
            st = fpath.stat()
            if st.st_size > fs.MAX_SEARCH_FILE_BYTES:
                return []
            if st.st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                cf = mcp_fs_cache.FILE_CACHE.get_or_load(fpath)
                if cf.is_binary:
                    return []
                lines = cf.lines
            else:
                raw = fpath.read_bytes()
                if b"\x00" in raw[:4096]:
                    return []
                lines = tuple(raw.decode("utf-8", errors="replace").splitlines())
        except OSError:
            return []
        local_hits: list[dict[str, Any]] = []
        hit_count = 0
        total_ln = len(lines)
        for idx, ln in enumerate(lines, start=1):
            if pattern.search(ln):
                hit_count += 1
                if search_mode == "files":
                    return [{"path": rel}]
                if search_mode == "content":
                    entry: dict[str, Any] = {"path": rel, "line": idx, "text": ln[:240]}
                    if context_lines > 0:
                        b0 = max(0, idx - 1 - context_lines)
                        a1 = min(total_ln, idx + context_lines)
                        entry["before"] = [lines[i][:200] for i in range(b0, idx - 1)]
                        entry["after"] = [lines[i][:200] for i in range(idx, a1)]
                    local_hits.append(entry)
                    if len(local_hits) >= max_per_file:
                        break
        if search_mode == "count" and hit_count > 0:
            return [{"path": rel, "count": hit_count}]
        return local_hits

    all_hits: list[dict[str, Any]] = []
    if len(cand_files) <= 4:
        for cf_item in cand_files:
            all_hits.extend(_scan_one(cf_item))
            if len(all_hits) >= offset + max_results:
                break
    else:
        with ThreadPoolExecutor(max_workers=min(_SEARCH_WORKERS, len(cand_files))) as pool:
            for chunk in pool.map(_scan_one, cand_files):
                if chunk:
                    all_hits.extend(chunk)
                    if len(all_hits) >= offset + max_results:
                        break
    return all_hits[offset : offset + max_results]


def fast_fs_search_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Streaming Early-Exit rg search + zero-subprocess short-circuit + multi-project 1-RTT fan-out."""
    raw_projs = args.get("projects")
    if isinstance(raw_projs, list) and raw_projs:
        from concurrent.futures import ThreadPoolExecutor
        proj_list = [str(p or "").strip() for p in raw_projs[:8] if str(p or "").strip()]
        if proj_list:
            def _run_proj(pk: str) -> tuple[str, dict[str, Any]]:
                sub_args = {k: v for k, v in args.items() if k != "projects"}
                sub_args["project"] = pk
                return pk, fast_fs_search_v2(sub_args, ctx)

            results_by_proj: dict[str, Any] = {}
            failed_projs: list[dict[str, str]] = []
            with ThreadPoolExecutor(max_workers=min(4, len(proj_list))) as pool:
                for pk, r in pool.map(_run_proj, proj_list):
                    if r.get("ok"):
                        results_by_proj[pk] = r
                    else:
                        failed_projs.append({"project": pk, "error": str(r.get("error") or "failed")})
            return {
                "ok": bool(results_by_proj),
                "multiProject": True,
                "resultsByProject": results_by_proj,
                "failedProjects": failed_projs,
                "partial": bool(failed_projs and results_by_proj),
            }

    fs = _fs()
    raw_queries = args.get("queries")
    query_list = [str(q).strip() for q in raw_queries if str(q).strip()] if isinstance(raw_queries, list) else []
    single_q = str(args.get("query") or "")
    if single_q and not query_list:
        query_list = [single_q]
    elif single_q and single_q not in query_list:
        query_list.insert(0, single_q)
    if not query_list:
        return {"ok": False, "error": "query 或 queries 不能为空"}
    primary_q = query_list[0]

    raw_path, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or "."), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_search",
        rel_path=raw_path,
        workspace_mode=str(args.get("workspace") or "auto"),
        task_id=int(args.get("taskId") or 0),
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], raw_path)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists():
        return {"ok": False, "error": f"路径不存在: {rel_posix or '.'}"}

    max_results = max(1, min(int(args.get("maxResults") or 50), 200))
    offset = max(0, int(args.get("offset") or 0))
    glob_pat = str(args.get("glob") or "").strip()
    exclude_globs = _normalize_glob_list(args.get("excludeGlob"))
    file_type = str(args.get("fileType") or "").strip().lower()
    word_boundary = bool(args.get("wordBoundary", False))
    multiline = bool(args.get("multiline", False))
    include_symbol = bool(args.get("includeSymbol", False))
    include_sha256 = bool(args.get("includeSha256", False))
    is_regex = bool(args.get("isRegex", False))
    case_sensitive = bool(args.get("caseSensitive", True))
    context_lines = max(0, min(int(args.get("contextLines") or 0), 5))
    mode = str(args.get("mode") or "content").strip().lower()
    if mode not in ("content", "files", "count", "smart"):
        mode = "content"
    max_per_file = max(1, min(int(args.get("maxPerFile") or 10), 50))

    root = Path(proj["root"]).resolve()
    resolved_ws = proj.get("isolationMode", "direct")
    cancel_evt = getattr(ctx, "cancel_event", None)

    ranked_files: list[dict[str, Any]] = []
    search_mode = "content" if mode == "smart" else mode
    if mode == "smart":
        include_symbol = True
        try:
            from . import context_engine
            state_dir = Path(ctx.board.dir) if getattr(getattr(ctx, "board", None), "dir", None) else None
            w_idx = context_engine.get_workspace_index(root, state_dir=state_dir)
            if not w_idx.files:
                if w_idx._hydrate_if_empty():
                    w_idx._trigger_bg_refresh()
                else:
                    c_files, _ = DIR_TREE_CACHE.get_tree(root)
                    if len(c_files) <= 200:
                        w_idx.refresh(force=False)
                    else:
                        w_idx._trigger_bg_refresh()
            code_hits, doc_hits, _ = w_idx.search(" ".join(query_list), max_code=10, max_docs=4)
            for item in code_hits + doc_hits:
                r_p = str(item.get("path") or "")
                if r_p and not fs._is_denied_rel(r_p):
                    ranked_files.append({
                        "path": r_p,
                        "score": item.get("score", 0),
                        "startLine": item.get("startLine"),
                        "endLine": item.get("endLine"),
                        "symbols": [s.get("name") for s in (item.get("symbols") or [])[:4]],
                    })
        except Exception:
            ranked_files = []

    rg_bin = shutil.which("rg")
    matches: list[dict[str, Any]] = []
    used_rg = False
    used_inprocess = False
    engine_label = ""

    def _filter_tree_candidates(files_iter: list[str] | tuple[str, ...]) -> list[tuple[str, Path]]:
        prefix = (rel_posix.rstrip("/") + "/") if rel_posix else ""
        ft_globs = list(_FILE_TYPE_GLOBS.get(file_type, ()))
        out_cands: list[tuple[str, Path]] = []
        for rel in files_iter:
            if prefix and not rel.startswith(prefix):
                continue
            rel_l = rel.lower()
            name_l = rel_l.rsplit("/", 1)[-1]
            if glob_pat and not _match_any_glob(rel_l, name_l, [glob_pat]):
                continue
            if ft_globs and not _match_any_glob(rel_l, name_l, ft_globs):
                continue
            if exclude_globs and _match_any_glob(rel_l, name_l, exclude_globs):
                continue
            fp = root / rel
            if fp.is_file():
                out_cands.append((rel, fp))
        return out_cands

    # P1 Speedup A & B: Zero-subprocess in-process search for single file, small scope, or smart Top-K pruning
    if not multiline:
        pat_fast, pat_err = _compile_search_pattern(
            query_list, is_regex=is_regex, case_sensitive=case_sensitive,
            word_boundary=word_boundary, multiline=False,
        )
        if pat_err:
            return {"ok": False, "error": pat_err}
        assert pat_fast is not None

        if mode == "smart" and ranked_files and offset == 0:
            ranked_rels = [str(rf.get("path") or "") for rf in ranked_files[:25] if rf.get("path")]
            smart_cands = _filter_tree_candidates(ranked_rels)
            if smart_cands:
                smart_hits = _inprocess_search_files(
                    smart_cands, pattern=pat_fast, search_mode="content",
                    offset=0, max_results=max_results, max_per_file=max_per_file,
                    context_lines=context_lines, cancel_evt=cancel_evt,
                )
                if len(smart_hits) >= min(max_results, 5) or (len(smart_hits) > 0 and len(ranked_files) <= 10):
                    matches = smart_hits
                    used_inprocess = True
                    engine_label = "hybrid_index_fast"

        if not used_inprocess and target.is_file():
            try:
                if target.stat().st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                    matches = _inprocess_search_files(
                        [(rel_posix, target)], pattern=pat_fast, search_mode=search_mode,
                        offset=offset, max_results=max_results, max_per_file=max_per_file,
                        context_lines=context_lines, cancel_evt=cancel_evt,
                    )
                    used_inprocess = True
                    engine_label = "inprocess_cache"
            except OSError:
                pass

        if not used_inprocess and mode != "smart" and rel_posix:
            cached_files, _ = DIR_TREE_CACHE.get_tree(root)
            small_cands = _filter_tree_candidates(cached_files)
            if 0 < len(small_cands) <= 60:
                matches = _inprocess_search_files(
                    small_cands, pattern=pat_fast, search_mode=search_mode,
                    offset=offset, max_results=max_results, max_per_file=max_per_file,
                    context_lines=context_lines, cancel_evt=cancel_evt,
                )
                used_inprocess = True
                engine_label = "inprocess_cache"

    if not used_inprocess and rg_bin:
        rel_target = "." if target.resolve() == root else target.resolve().relative_to(root).as_posix()
        cmd = [rg_bin]
        if search_mode == "files":
            cmd.extend(["--color", "never", "--files-with-matches"])
        elif search_mode == "count":
            cmd.extend(["--color", "never", "--count", "--with-filename"])
        else:
            cmd.extend(["--json", "--max-count", str(max_per_file)])
            if context_lines > 0:
                cmd.extend(["-C", str(context_lines)])
        if word_boundary:
            cmd.append("-w")
        if multiline:
            cmd.extend(["-U", "--multiline-dotall"])
        if len(query_list) == 1 and not is_regex:
            cmd.append("--fixed-strings")
        if not case_sensitive:
            cmd.append("-i")
        if glob_pat:
            cmd.extend(["--glob", glob_pat])
        if file_type and file_type in _FILE_TYPE_GLOBS:
            for ft_g in _FILE_TYPE_GLOBS[file_type]:
                cmd.extend(["--glob", ft_g])
        for eg in exclude_globs:
            cmd.extend(["--glob", f"!{eg}"])
        for d in fs._SCAN_SKIP_DIR_NAMES:
            cmd.extend(["--glob", f"!{d}/**"])
        for p in fs.DENY_PATH_PREFIXES:
            cmd.extend(["--glob", f"!{p}/**"])
        if len(query_list) > 1:
            for q_item in query_list[:10]:
                cmd.extend(["-e", q_item if is_regex else re.escape(q_item)])
            cmd.append(rel_target)
        else:
            cmd.extend(["--", primary_q, rel_target])

        ok_rg, rg_matches, rg_err = _run_rg_streaming(
            cmd, root=root, target=target, rel_posix=rel_posix, mode=search_mode,
            offset=offset, max_results=max_results, max_per_file=max_per_file,
            context_lines=context_lines, cancel_evt=cancel_evt, ctx=ctx,
        )
        if rg_err:
            return {"ok": False, "error": rg_err, **({"cancelled": True} if "取消" in rg_err else {})}
        if ok_rg:
            used_rg = True
            matches = rg_matches

    if not used_inprocess and not used_rg:
        # Parallel Python fallback using FILE_CACHE + DIR_TREE_CACHE
        flags = 0 if case_sensitive else re.IGNORECASE
        if multiline:
            flags |= re.DOTALL
        try:
            parts = [q if is_regex else re.escape(q) for q in query_list[:10]]
            raw_pat = "|".join(f"(?:{p})" for p in parts) if len(parts) > 1 else parts[0]
            if word_boundary:
                raw_pat = rf"\b(?:{raw_pat})\b"
            pattern = re.compile(raw_pat, flags)
        except re.error as exc:
            return {"ok": False, "error": f"无效正则表达式: {exc}"}

        cand_files: list[tuple[str, Path]] = []
        if target.is_file():
            cand_files.append((rel_posix, target))
        else:
            cached_files, _ = DIR_TREE_CACHE.get_tree(root)
            prefix = (rel_posix.rstrip("/") + "/") if rel_posix else ""
            ft_globs = list(_FILE_TYPE_GLOBS.get(file_type, ()))
            for rel in cached_files:
                if prefix and not rel.startswith(prefix):
                    continue
                rel_l = rel.lower()
                name_l = rel_l.rsplit("/", 1)[-1]
                if glob_pat and not _match_any_glob(rel_l, name_l, [glob_pat]):
                    continue
                if ft_globs and not _match_any_glob(rel_l, name_l, ft_globs):
                    continue
                if exclude_globs and _match_any_glob(rel_l, name_l, exclude_globs):
                    continue
                cand_files.append((rel, root / rel))

        def _scan_one(item: tuple[str, Path]) -> list[dict[str, Any]]:
            rel, fpath = item
            if cancel_evt is not None and cancel_evt.is_set():
                return []
            try:
                st = fpath.stat()
                if st.st_size > fs.MAX_SEARCH_FILE_BYTES:
                    return []
                if st.st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                    cf = mcp_fs_cache.FILE_CACHE.get_or_load(fpath)
                    if cf.is_binary:
                        return []
                    lines = cf.lines
                else:
                    raw = fpath.read_bytes()
                    if b"\x00" in raw[:4096]:
                        return []
                    lines = tuple(raw.decode("utf-8", errors="replace").splitlines())
            except OSError:
                return []
            local_hits: list[dict[str, Any]] = []
            hit_count = 0
            total_ln = len(lines)
            for idx, ln in enumerate(lines, start=1):
                if pattern.search(ln):
                    hit_count += 1
                    if search_mode == "files":
                        return [{"path": rel}]
                    if search_mode == "content":
                        entry: dict[str, Any] = {"path": rel, "line": idx, "text": ln[:240]}
                        if context_lines > 0:
                            b0 = max(0, idx - 1 - context_lines)
                            a1 = min(total_ln, idx + context_lines)
                            entry["before"] = [lines[i][:200] for i in range(b0, idx - 1)]
                            entry["after"] = [lines[i][:200] for i in range(idx, a1)]
                        local_hits.append(entry)
                        if len(local_hits) >= max_per_file:
                            break
            if search_mode == "count" and hit_count > 0:
                return [{"path": rel, "count": hit_count}]
            return local_hits

        all_hits: list[dict[str, Any]] = []
        if len(cand_files) <= 4:
            for cf_item in cand_files:
                all_hits.extend(_scan_one(cf_item))
                if len(all_hits) >= offset + max_results:
                    break
        else:
            with ThreadPoolExecutor(max_workers=min(_SEARCH_WORKERS, len(cand_files))) as pool:
                for chunk in pool.map(_scan_one, cand_files):
                    if chunk:
                        all_hits.extend(chunk)
                        if len(all_hits) >= offset + max_results:
                            break
        matches = all_hits[offset : offset + max_results]

    if include_symbol and search_mode == "content" and matches:
        for m in matches[:40]:
            rel_m = str(m.get("path") or "")
            ln_m = int(m.get("line") or 0)
            if rel_m and ln_m > 0:
                sym = _enclosing_symbol(root / rel_m, rel_m, ln_m)
                if sym:
                    m["symbol"] = sym

    file_sha_map: dict[str, str] = {}
    if include_sha256 and matches:
        seen_paths: list[str] = []
        for m in matches:
            rp = str(m.get("path") or "")
            if rp and rp not in file_sha_map and len(seen_paths) < 20:
                seen_paths.append(rp)
                try:
                    fp = root / rp
                    if fp.is_file() and fp.stat().st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                        file_sha_map[rp] = mcp_fs_cache.FILE_CACHE.get_or_load(fp).sha256
                except OSError:
                    pass

    fs._step(ctx, "fs_scan", f"代码搜索 ({'rg' if used_rg else '并行'})", target=rel_posix or ".", detail=f"mode={mode} hits={len(matches)}")
    fs._audit(ctx, "fs_search", proj["key"], rel_posix or ".", "read", True, primary_q[:60])
    out: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": resolved_ws,
        "query": primary_q,
        "mode": mode,
        "count": len(matches),
        "matches": matches,
    }
    if len(query_list) > 1:
        out["queries"] = query_list
    if ranked_files:
        out["rankedFiles"] = ranked_files
    if engine_label:
        out["engine"] = engine_label
    elif mode == "smart":
        out["engine"] = "hybrid_index_rg"
    if file_sha_map:
        out["fileSha256"] = file_sha_map
    return out


def fast_code_references(
    target: Path,
    root: Path,
    rel_posix: str,
    sym_name: str,
    max_results: int,
    *,
    skip_dirs: frozenset[str],
    code_exts: frozenset[str],
) -> tuple[list[dict[str, Any]], bool]:
    """Streaming rg -w reference search with FILE_CACHE Python fallback."""
    fs = _fs()
    rx = re.compile(rf"\b{re.escape(sym_name)}\b")
    rg_bin = shutil.which("rg")
    if rg_bin:
        rel_target = "." if target.resolve() == root else target.resolve().relative_to(root).as_posix()
        cmd = [rg_bin, "--json", "-w", "--fixed-strings", "--no-messages", "--no-ignore-parent"]
        for d in sorted(skip_dirs):
            cmd.extend(["--glob", f"!{d}/**"])
        for p in fs.DENY_PATH_PREFIXES:
            cmd.extend(["--glob", f"!{p}/**"])
        for ext in sorted(code_exts):
            cmd.extend(["--glob", f"*{ext}"])
        cmd.extend(["--", sym_name, rel_target])
        proc: subprocess.Popen[str] | None = None
        refs: list[dict[str, Any]] = []
        hit_cap = False
        timed_out = False
        timer: threading.Timer | None = None
        stderr_thread: threading.Thread | None = None

        def _kill_ref_proc() -> None:
            nonlocal timed_out
            timed_out = True
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        def _drain_ref_stderr(stream: Any) -> None:
            try:
                while stream.read(4096):
                    pass
            except Exception:
                pass

        try:
            proc = subprocess.Popen(
                cmd, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=_CREATE_NO_WINDOW,
            )
            if proc.stderr is not None:
                stderr_thread = threading.Thread(target=_drain_ref_stderr, args=(proc.stderr,), daemon=True)
                stderr_thread.start()
            timer = threading.Timer(12.0, _kill_ref_proc)
            timer.daemon = True
            timer.start()
            assert proc.stdout is not None
            for raw_ln in proc.stdout:
                raw_ln = raw_ln.strip()
                if not raw_ln:
                    continue
                try:
                    evt = json.loads(raw_ln)
                except Exception:
                    continue
                if evt.get("type") != "match":
                    continue
                data = evt.get("data") or {}
                rel = _norm_rg_rel(_rg_text(data.get("path")), root)
                if Path(rel).suffix.lower() not in code_exts or fs._is_denied_rel(rel):
                    continue
                ln_no = int(data.get("line_number") or 0)
                txt = _rg_text(data.get("lines")).rstrip("\r\n")
                for sub in data.get("submatches") or []:
                    col = int(sub.get("start") or 0) + 1
                    if len(refs) >= max_results:
                        hit_cap = True
                        break
                    refs.append({"path": rel, "line": ln_no, "column": col, "preview": txt.strip()[:160]})
                if hit_cap:
                    break
            if hit_cap and proc.poll() is None:
                proc.terminate()
            proc.stdout.close()
            if stderr_thread is not None:
                stderr_thread.join(timeout=0.5)
            if proc.stderr:
                try:
                    proc.stderr.close()
                except Exception:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
            if timed_out and not refs:
                return [], True
            return refs, bool(hit_cap or timed_out)
        except Exception:
            if refs:
                return refs, True
        finally:
            if timer is not None:
                timer.cancel()
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass

    # Fallback: FILE_CACHE-backed scan
    refs = []
    hit_cap = False
    files_to_scan: list[tuple[Path, str]] = []
    if target.is_file():
        if target.suffix.lower() in code_exts and not fs._is_denied_rel(rel_posix):
            files_to_scan.append((target, rel_posix))
    else:
        for cur, dirs, files in os.walk(target):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            for fn in files:
                fp = Path(cur) / fn
                if fp.suffix.lower() not in code_exts:
                    continue
                rpos = fp.relative_to(root).as_posix()
                if not fs._is_denied_rel(rpos):
                    files_to_scan.append((fp, rpos))
    for fp, rpos in sorted(files_to_scan, key=lambda x: x[1]):
        try:
            cf = mcp_fs_cache.FILE_CACHE.get_or_load(fp)
            if cf.is_binary:
                continue
            lines = cf.lines
        except OSError:
            continue
        for idx, line in enumerate(lines, 1):
            for m in rx.finditer(line):
                if len(refs) >= max_results:
                    return refs, True
                refs.append({"path": rpos, "line": idx, "column": m.start() + 1, "preview": line.strip()[:160]})
    return refs, hit_cap
