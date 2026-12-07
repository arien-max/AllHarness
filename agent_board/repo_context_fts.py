"""Persistent SQLite WAL + FTS5 incremental repository index & fast os.scandir scanner.

Eliminates 15s+ cold/periodic workspace scans on large monorepos by:
1. Using `os.scandir` DirEntry cached stat metadata (zero per-file `stat()` syscalls on Windows NTFS).
2. Storing parsed symbols, imports, snippets, and full-text tokens in SQLite WAL + FTS5 (`context_fts.db`),
   updating ONLY delta files (`O(changed_files)` instead of `O(repo_size)`).
3. Supporting Stale-While-Revalidate (SWR) non-blocking background refresh once warm.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable

from . import env_compat

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_FTS_SCHEMA_VERSION = 1

_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".idea", ".vscode", ".venv", "venv", "env",
    "node_modules", "dist", "build", "target", "out", "coverage",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".next", ".nuxt", ".vite", ".turbo", ".cache", ".agents", ".verify",
    "var", "runs", "tmp", "work", "generated-images", "tts-cache",
    "models", "data", "experiments", "reports", "research-lab",
    "playwright-report", "test-results",
    "backups", "logs", env_compat.LEGACY_CONFIG_DIR_NAME, env_compat.CONFIG_DIR_NAME,
})

_SKIP_PREFIXES = (
    ".build-check", ".dist_prev", "_dist", "_bak", "_backup", "dist_", "build_",
    ".verify", ".vite", ".cache",
    ".pytest", ".mypy", ".ruff", ".agents", ".git", ".workbuddy",
    ".codebuddy", ".devin", ".claude", ".cursor", ".mimocode", ".omo",
)

_PRIORITY_PREFIXES = (
    "src/", "tools/", "backend/", "frontend/src/",
    "lib/", "app/", "pkg/", "cmd/", "internal/", "packages/", "docs/",
)

_SUPPORTED_EXTS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".java", ".kt", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".cs", ".rb", ".php", ".sh", ".ps1", ".sql",
    ".md", ".rst", ".txt", ".adoc",
})

_CONFIG_NAMES = frozenset({
    "pyproject.toml", "package.json", "pom.xml", "Cargo.toml",
    "go.mod", "Makefile", "Dockerfile", "docker-compose.yml",
})

_MAX_FILE_BYTES = 256 * 1024
_MAX_SCAN_FILES = 6000
_SAFE_FTS_TOK = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]+")


def _is_skipped_dir(name: str) -> bool:
    if name in _SKIP_DIRS or name.endswith(".egg-info"):
        return True
    low = name.lower()
    if low.startswith(_SKIP_PREFIXES):
        return True
    if low.startswith(".") and low not in (".github",):
        return True
    return False


def _is_secret_file(name: str) -> bool:
    low = name.lower()
    if low == ".env" or low.startswith(".env."):
        return True
    if low.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".secret")):
        return True
    if "token" in low and not low.endswith((".py", ".js", ".ts", ".md", ".java", ".go", ".rs")):
        return True
    return False


def _priority_key(item: tuple[str, int, int]) -> tuple[int, str]:
    rel = item[0]
    low = rel.lower()
    for idx, pref in enumerate(_PRIORITY_PREFIXES):
        if low.startswith(pref):
            return (idx, rel)
    return (len(_PRIORITY_PREFIXES) + 1, rel)


def _priority_str(rel: str) -> tuple[int, str]:
    low = rel.lower()
    for idx, pref in enumerate(_PRIORITY_PREFIXES):
        if low.startswith(pref):
            return (idx, rel)
    return (len(_PRIORITY_PREFIXES) + 1, rel)


def _git_tracked_scandir(root: Path, max_files: int) -> list[tuple[str, int, int]] | None:
    """Use `git ls-files -z` (.gitignore-aware) + per-parent-dir `os.scandir` cached stat."""
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "--no-optional-locks", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None

    rels: list[str] = []
    for raw in proc.stdout.split(b"\x00"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="replace").replace("\\", "/").strip()
        if not rel:
            continue
        parts = rel.split("/")
        if any(_is_skipped_dir(p) for p in parts[:-1]):
            continue
        fname = parts[-1]
        if _is_secret_file(fname):
            continue
        ext = os.path.splitext(fname)[1].lower()
        if ext not in _SUPPORTED_EXTS and fname not in _CONFIG_NAMES:
            continue
        rels.append(rel)

    rels.sort(key=_priority_str)
    rels = rels[:max_files]
    by_parent: dict[str, dict[str, str]] = {}
    for rel in rels:
        parent, _, fname = rel.rpartition("/")
        by_parent.setdefault(parent, {})[fname] = rel

    root_str = str(root)
    out: list[tuple[str, int, int]] = []
    for parent_rel, want_names in by_parent.items():
        abs_dir = os.path.join(root_str, parent_rel.replace("/", os.sep)) if parent_rel else root_str
        try:
            with os.scandir(abs_dir) as it:
                for entry in it:
                    rel_match = want_names.get(entry.name)
                    if rel_match is None:
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        sz = int(st.st_size)
                        if 0 < sz <= _MAX_FILE_BYTES:
                            out.append((rel_match, int(st.st_mtime_ns), sz))
                    except OSError:
                        continue
        except OSError:
            continue

    out.sort(key=_priority_key)
    return out


def fast_scandir_candidates(root: Path, *, max_files: int = _MAX_SCAN_FILES) -> list[tuple[str, int, int]]:
    """Scan workspace using `.gitignore`-aware parent scandir or fallback recursive `os.scandir`."""
    resolved = root.resolve()
    git_cands = _git_tracked_scandir(resolved, max_files)
    if git_cands is not None:
        return git_cands
    root_str = str(resolved)
    prefix_len = len(root_str.rstrip("\\/")) + 1
    found: list[tuple[str, int, int]] = []
    cap = max_files * 2

    stack: list[str] = [root_str]
    while stack and len(found) < cap:
        cur_dir = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                subdirs: list[str] = []
                for entry in it:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not _is_skipped_dir(name):
                                subdirs.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        if _is_secret_file(name):
                            continue
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in _SUPPORTED_EXTS and name not in _CONFIG_NAMES:
                            continue
                        st = entry.stat(follow_symlinks=False)
                        sz = int(st.st_size)
                        if sz <= 0 or sz > _MAX_FILE_BYTES:
                            continue
                        rel = entry.path[prefix_len:].replace("\\", "/")
                        found.append((rel, int(st.st_mtime_ns), sz))
                    except OSError:
                        continue
                # Push in reverse sorted order so pop() visits alphabetically
                for sd in sorted(subdirs, reverse=True):
                    stack.append(sd)
        except OSError:
            continue

    found.sort(key=_priority_key)
    return found[:max_files]


class PersistentContextStore:
    """SQLite WAL + FTS5 backing store for instant cold-boot & O(delta) incremental indexing."""

    def __init__(self, root: Path, state_dir: Path | None = None) -> None:
        self.root = Path(root).resolve()
        base = Path(state_dir) if state_dir else (Path(tempfile.gettempdir()) / "allharness-ctx-cache")
        base.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(str(self.root).encode("utf-8", errors="ignore")).hexdigest()[:16]
        self.db_path = base / f"context_fts_v{_FTS_SCHEMA_VERSION}_{digest}.db"
        self._lock = threading.RLock()
        self._bg_refreshing = False
        self._fts_enabled = False
        self._conn: sqlite3.Connection | None = None
        self._open()

    def _open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            for pragma in (
                "PRAGMA journal_mode=WAL;",
                "PRAGMA synchronous=NORMAL;",
                "PRAGMA temp_store=MEMORY;",
                "PRAGMA cache_size=-16000;",
                "PRAGMA busy_timeout=5000;",
            ):
                try:
                    conn.execute(pragma)
                except sqlite3.Error:
                    pass
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ctx_files (
                        path TEXT PRIMARY KEY,
                        ext TEXT NOT NULL DEFAULT '',
                        is_doc INTEGER NOT NULL DEFAULT 0,
                        mtime_ns INTEGER NOT NULL DEFAULT 0,
                        size INTEGER NOT NULL DEFAULT 0,
                        line_count INTEGER NOT NULL DEFAULT 0,
                        entry_json TEXT NOT NULL
                    )
                    """
                )
                try:
                    conn.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS ctx_fts USING fts5(path, sym_text, body_text, tokenize='unicode61')"
                    )
                    self._fts_enabled = True
                except sqlite3.OperationalError:
                    self._fts_enabled = False
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def load_all_entries(self) -> dict[str, dict[str, Any]]:
        """Hydrate cached file entries from SQLite WAL in milliseconds without re-parsing source files."""
        with self._lock:
            if self._conn is None:
                self._open()
            assert self._conn is not None
            rows = self._conn.execute("SELECT path, entry_json FROM ctx_files").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                out[str(r[0])] = json.loads(r[1])
            except Exception:
                continue
        return out

    def apply_delta(
        self,
        *,
        removed_paths: list[str],
        upserted_entries: list[dict[str, Any]],
    ) -> None:
        """Persist ONLY changed/removed files in a single SQLite WAL transaction."""
        if not removed_paths and not upserted_entries:
            return
        with self._lock:
            if self._conn is None:
                self._open()
            assert self._conn is not None
            with self._conn:
                if removed_paths:
                    for i in range(0, len(removed_paths), 400):
                        chunk = removed_paths[i : i + 400]
                        ph = ",".join("?" for _ in chunk)
                        self._conn.execute(f"DELETE FROM ctx_files WHERE path IN ({ph})", chunk)
                        if self._fts_enabled:
                            self._conn.execute(f"DELETE FROM ctx_fts WHERE path IN ({ph})", chunk)

                if upserted_entries:
                    file_rows = []
                    fts_paths = [str(e["path"]) for e in upserted_entries]
                    fts_rows = []
                    for e in upserted_entries:
                        rel = str(e["path"])
                        file_rows.append((
                            rel,
                            str(e.get("ext") or ""),
                            1 if e.get("isDoc") else 0,
                            int(e.get("mtimeNs") or 0),
                            int(e.get("size") or 0),
                            int(e.get("lineCount") or 0),
                            json.dumps(e, ensure_ascii=False, separators=(",", ":")),
                        ))
                        if self._fts_enabled:
                            sym_txt = " ".join(str(s.get("name") or "") for s in (e.get("symbols") or []))
                            body_txt = " ".join((e.get("bTf") or {}).keys()) + " " + str(e.get("snippet") or "")
                            fts_rows.append((rel, sym_txt, body_txt))

                    self._conn.executemany(
                        """
                        INSERT INTO ctx_files(path, ext, is_doc, mtime_ns, size, line_count, entry_json)
                        VALUES(?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(path) DO UPDATE SET
                            ext=excluded.ext,
                            is_doc=excluded.is_doc,
                            mtime_ns=excluded.mtime_ns,
                            size=excluded.size,
                            line_count=excluded.line_count,
                            entry_json=excluded.entry_json
                        """,
                        file_rows,
                    )
                    if self._fts_enabled and fts_rows:
                        for i in range(0, len(fts_paths), 400):
                            chunk = fts_paths[i : i + 400]
                            ph = ",".join("?" for _ in chunk)
                            self._conn.execute(f"DELETE FROM ctx_fts WHERE path IN ({ph})", chunk)
                        self._conn.executemany(
                            "INSERT INTO ctx_fts(path, sym_text, body_text) VALUES(?, ?, ?)",
                            fts_rows,
                        )

    def fts_rank(self, query: str, limit: int = 80) -> dict[str, float]:
        """Run sub-millisecond SQLite FTS5 BM25 pre-ranking when available."""
        if not self._fts_enabled:
            return {}
        tokens = [t for t in dict.fromkeys(_SAFE_FTS_TOK.findall(query or "")) if len(t) >= 2][:16]
        if not tokens:
            return {}
        fts_expr = " OR ".join(f'"{t}"*' if t.isascii() and len(t) >= 3 else f'"{t}"' for t in tokens)
        with self._lock:
            if self._conn is None:
                return {}
            try:
                rows = self._conn.execute(
                    "SELECT path, bm25(ctx_fts, 4.0, 3.0, 1.0) AS rk FROM ctx_fts WHERE ctx_fts MATCH ? ORDER BY rk ASC LIMIT ?",
                    (fts_expr, int(limit)),
                ).fetchall()
                return {str(r[0]): max(0.01, -float(r[1] or 0.0)) for r in rows}
            except sqlite3.Error:
                return {}

    def trigger_swr_refresh(self, refresh_fn: Callable[[], Any]) -> bool:
        """Spawn a deduplicated background refresh thread for Stale-While-Revalidate."""
        with self._lock:
            if self._bg_refreshing:
                return False
            self._bg_refreshing = True

        def _worker() -> None:
            try:
                refresh_fn()
            except Exception:
                pass
            finally:
                with self._lock:
                    self._bg_refreshing = False

        threading.Thread(target=_worker, name="allharness-ctx-swr", daemon=True).start()
        return True
