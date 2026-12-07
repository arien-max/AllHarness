"""High-performance zero-stale file cache, version snapshot ring, board cache & fine-grained locks.

Pure stdlib module supporting AllHarness Gateway MCP Engine v2:
1. FileContentCache: (resolved_path, mtime_ns, size)-validated LRU cache (256 files / 64 MiB cap).
2. VersionSnapshotRing: Per-file recent LF text snapshots keyed by sha256 (16/file, 32 MiB cap)
   for conflict diff context and non-overlapping 3-way auto-rebase.
3. BoardSnapshotCache: Revision-keyed micro-cache for active tasks, registered projects, and notices.
4. Fine-grained 1024-stripe path locks and per-task worktree provision locks.
5. Single-read compare-and-swap helper (`read_and_verify_cas`).
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable

MAX_CACHE_FILES = 256
MAX_CACHE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_CACHE_SINGLE_FILE_BYTES = 2 * 1024 * 1024

MAX_SNAPSHOTS_PER_FILE = 16
MAX_SNAPSHOT_TOTAL_BYTES = 32 * 1024 * 1024

_FILE_LOCK_STRIPES = 1024
_FILE_LOCKS = tuple(threading.RLock() for _ in range(_FILE_LOCK_STRIPES))

_TASK_LOCKS_GUARD = threading.Lock()
_TASK_PROVISION_LOCKS: dict[int, threading.Lock] = {}


def _norm_path_key(path: Path | str) -> str:
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(os.path.abspath(str(path)))


def _stripe_index(path: Path | str) -> int:
    return hash(_norm_path_key(path)) % _FILE_LOCK_STRIPES


def file_lock(path: Path | str) -> threading.RLock:
    """Return the striped RLock for a canonical file path."""
    return _FILE_LOCKS[_stripe_index(path)]


@contextmanager
def serialize_file_mutation(*paths: Path | str):
    """Acquire striped file locks in deterministic index order to avoid deadlocks."""
    indices = sorted({_stripe_index(p) for p in paths})
    acquired: list[threading.RLock] = []
    try:
        for idx in indices:
            lk = _FILE_LOCKS[idx]
            lk.acquire()
            acquired.append(lk)
        yield
    finally:
        for lk in reversed(acquired):
            lk.release()


def task_provision_lock(task_id: int) -> threading.Lock:
    """Return a per-task lock for parallel worktree provisioning across distinct tasks."""
    tid = int(task_id or 0)
    with _TASK_LOCKS_GUARD:
        if len(_TASK_PROVISION_LOCKS) > 2048:
            idle = [k for k, lk in _TASK_PROVISION_LOCKS.items() if not lk.locked()]
            for k in idle[:1024]:
                _TASK_PROVISION_LOCKS.pop(k, None)
        lk = _TASK_PROVISION_LOCKS.get(tid)
        if lk is None:
            lk = threading.Lock()
            _TASK_PROVISION_LOCKS[tid] = lk
        return lk


@dataclass(frozen=True, slots=True)
class CachedFile:
    raw_bytes: bytes
    sha256: str
    size: int
    mtime_ns: int
    is_binary: bool
    line_ending: str
    text: str
    lines: tuple[str, ...]


class FileContentCache:
    """Stat-validated LRU cache for file contents and pre-split lines."""

    def __init__(
        self,
        *,
        max_files: int = MAX_CACHE_FILES,
        max_total_bytes: int = MAX_CACHE_TOTAL_BYTES,
        max_single_bytes: int = MAX_CACHE_SINGLE_FILE_BYTES,
    ) -> None:
        self._max_files = max(8, int(max_files))
        self._max_total_bytes = max(1024 * 1024, int(max_total_bytes))
        self._max_single_bytes = max(64 * 1024, int(max_single_bytes))
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[str, int, int], CachedFile] = OrderedDict()
        self._by_path: dict[str, set[tuple[str, int, int]]] = {}
        self._total_bytes = 0
        self.hits = 0
        self.misses = 0

    @staticmethod
    def _build_entry(raw_bytes: bytes, st_mtime_ns: int, st_size: int) -> CachedFile:
        sha = hashlib.sha256(raw_bytes).hexdigest()
        is_bin = b"\x00" in raw_bytes[:8192]
        if is_bin:
            return CachedFile(
                raw_bytes=raw_bytes,
                sha256=sha,
                size=st_size,
                mtime_ns=st_mtime_ns,
                is_binary=True,
                line_ending="BIN",
                text="",
                lines=(),
            )
        line_ending = "CRLF" if b"\r\n" in raw_bytes[:16384] else "LF"
        text = raw_bytes.decode("utf-8", errors="replace")
        lines = tuple(text.splitlines())
        return CachedFile(
            raw_bytes=raw_bytes,
            sha256=sha,
            size=st_size,
            mtime_ns=st_mtime_ns,
            is_binary=False,
            line_ending=line_ending,
            text=text,
            lines=lines,
        )

    def _evict_locked(self) -> None:
        while self._items and (
            len(self._items) > self._max_files or self._total_bytes > self._max_total_bytes
        ):
            old_key, old_val = self._items.popitem(last=False)
            self._total_bytes = max(0, self._total_bytes - len(old_val.raw_bytes))
            pkey = old_key[0]
            pset = self._by_path.get(pkey)
            if pset is not None:
                pset.discard(old_key)
                if not pset:
                    self._by_path.pop(pkey, None)

    def get_or_load(self, target: Path) -> CachedFile:
        """Load file from cache if (resolved_path, mtime_ns, size) matches, else read once."""
        st = target.stat()
        pkey = _norm_path_key(target)
        key = (pkey, int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            cached = self._items.get(key)
            if cached is not None:
                self._items.move_to_end(key)
                self.hits += 1
                return cached
            self.misses += 1

        raw_bytes = target.read_bytes()
        entry = self._build_entry(raw_bytes, int(st.st_mtime_ns), len(raw_bytes))
        if len(raw_bytes) <= self._max_single_bytes:
            with self._lock:
                # Drop any stale keys for the same path
                stale_keys = list(self._by_path.get(pkey) or ())
                for sk in stale_keys:
                    if sk != key:
                        old_v = self._items.pop(sk, None)
                        if old_v is not None:
                            self._total_bytes = max(0, self._total_bytes - len(old_v.raw_bytes))
                        if pkey in self._by_path:
                            self._by_path[pkey].discard(sk)
                if key not in self._items:
                    self._items[key] = entry
                    self._total_bytes += len(raw_bytes)
                    self._by_path.setdefault(pkey, set()).add(key)
                    self._evict_locked()
        return entry

    def invalidate(self, path: Path | str) -> None:
        pkey = _norm_path_key(path)
        with self._lock:
            keys = self._by_path.pop(pkey, None)
            if not keys:
                return
            for k in keys:
                old_v = self._items.pop(k, None)
                if old_v is not None:
                    self._total_bytes = max(0, self._total_bytes - len(old_v.raw_bytes))

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._by_path.clear()
            self._total_bytes = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "files": len(self._items),
                "totalBytes": self._total_bytes,
                "hits": self.hits,
                "misses": self.misses,
            }


class VersionSnapshotRing:
    """Bounded in-memory ring of recent LF-normalized file snapshots keyed by (path, sha256)."""

    def __init__(
        self,
        *,
        max_per_file: int = MAX_SNAPSHOTS_PER_FILE,
        max_total_bytes: int = MAX_SNAPSHOT_TOTAL_BYTES,
    ) -> None:
        self._max_per_file = max(2, int(max_per_file))
        self._max_total_bytes = max(1024 * 1024, int(max_total_bytes))
        self._lock = threading.Lock()
        self._global_lru: OrderedDict[tuple[str, str], tuple[str, int]] = OrderedDict()
        self._per_file: dict[str, OrderedDict[str, None]] = {}
        self._total_bytes = 0

    def record(self, path: Path | str, sha256: str, lf_text: str) -> None:
        if not sha256 or len(lf_text) > MAX_CACHE_SINGLE_FILE_BYTES:
            return
        pkey = _norm_path_key(path)
        gkey = (pkey, sha256.lower())
        size_b = len(lf_text.encode("utf-8", errors="replace"))
        with self._lock:
            if gkey in self._global_lru:
                self._global_lru.move_to_end(gkey)
                return
            self._global_lru[gkey] = (lf_text, size_b)
            self._total_bytes += size_b
            ring = self._per_file.setdefault(pkey, OrderedDict())
            ring[sha256.lower()] = None
            while len(ring) > self._max_per_file:
                old_sha, _ = ring.popitem(last=False)
                ev = self._global_lru.pop((pkey, old_sha), None)
                if ev is not None:
                    self._total_bytes = max(0, self._total_bytes - ev[1])
            while self._global_lru and self._total_bytes > self._max_total_bytes:
                (ev_p, ev_s), ev_val = self._global_lru.popitem(last=False)
                self._total_bytes = max(0, self._total_bytes - ev_val[1])
                r = self._per_file.get(ev_p)
                if r is not None:
                    r.pop(ev_s, None)
                    if not r:
                        self._per_file.pop(ev_p, None)

    def get(self, path: Path | str, sha256: str) -> str | None:
        if not sha256:
            return None
        gkey = (_norm_path_key(path), sha256.lower())
        with self._lock:
            item = self._global_lru.get(gkey)
            if item is None:
                return None
            self._global_lru.move_to_end(gkey)
            return item[0]

    def clear(self) -> None:
        with self._lock:
            self._global_lru.clear()
            self._per_file.clear()
            self._total_bytes = 0


class BoardSnapshotCache:
    """Revision-validated micro-cache for Board active tasks, projects, and notices."""

    def __init__(self, max_entries: int = 128) -> None:
        self._max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._tasks: OrderedDict[tuple[str, int, str], list[dict[str, Any]]] = OrderedDict()
        self._projects: OrderedDict[tuple[str, int], tuple[float, list[dict[str, str]]]] = OrderedDict()
        self._notices: OrderedDict[tuple[str, int, str], tuple[float, list[dict[str, Any]]]] = OrderedDict()

    @staticmethod
    def _board_key(board: Any) -> tuple[str, int]:
        bdir = str(getattr(board, "dir", "") or "")
        rev = int(getattr(board, "revision", 0) or 0)
        return bdir, rev

    def get_active_tasks(
        self,
        board: Any,
        project_key: str,
        loader: Callable[[], list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        if board is None:
            return loader()
        bdir, rev = self._board_key(board)
        key = (bdir, rev, str(project_key or ""))
        with self._lock:
            cached = self._tasks.get(key)
            if cached is not None:
                self._tasks.move_to_end(key)
                return cached
        rows = loader()
        with self._lock:
            self._tasks[key] = rows
            self._tasks.move_to_end(key)
            while len(self._tasks) > self._max_entries:
                self._tasks.popitem(last=False)
        return rows

    def get_projects(
        self,
        board: Any,
        loader: Callable[[], list[dict[str, str]]],
        *,
        ttl_sec: float = 2.0,
    ) -> list[dict[str, str]]:
        if board is None:
            return loader()
        bdir, rev = self._board_key(board)
        hub_id = id(getattr(board, "hub", None))
        repo_r = str(getattr(board, "repo_root", "") or "")
        key = (bdir, rev, hub_id, repo_r)
        now = time.monotonic()
        with self._lock:
            hit = self._projects.get(key)
            if hit is not None and (now - hit[0]) <= ttl_sec:
                self._projects.move_to_end(key)
                return hit[1]
        rows = loader()
        with self._lock:
            self._projects[key] = (time.monotonic(), rows)
            self._projects.move_to_end(key)
            while len(self._projects) > self._max_entries:
                self._projects.popitem(last=False)
        return rows

    def get_active_notices(
        self,
        board: Any,
        project_key: str,
        loader: Callable[[], list[dict[str, Any]]],
        *,
        ttl_sec: float = 1.5,
    ) -> list[dict[str, Any]]:
        if board is None:
            return loader()
        bdir, rev = self._board_key(board)
        key = (bdir, rev, str(project_key or ""))
        now = time.monotonic()
        with self._lock:
            hit = self._notices.get(key)
            if hit is not None and (now - hit[0]) <= ttl_sec:
                self._notices.move_to_end(key)
                return hit[1]
        rows = loader()
        with self._lock:
            self._notices[key] = (time.monotonic(), rows)
            self._notices.move_to_end(key)
            while len(self._notices) > self._max_entries:
                self._notices.popitem(last=False)
        return rows

    def invalidate_notices(self) -> None:
        with self._lock:
            self._notices.clear()

    def invalidate_all(self) -> None:
        with self._lock:
            self._tasks.clear()
            self._projects.clear()
            self._notices.clear()


FILE_CACHE = FileContentCache()
VERSION_RING = VersionSnapshotRing()
BOARD_CACHE = BoardSnapshotCache()


def read_and_verify_cas(
    target: Path,
    expected_sha: str,
) -> tuple[bool, str, str, bytes]:
    """Single-read CAS verification; must be called while holding serialize_file_mutation(target).

    Returns (ok, error_message, current_sha256, raw_bytes).
    """
    exp = str(expected_sha or "").strip().lower()
    if not exp:
        return False, "expectedSha256 必填；新文件请使用 expectedSha256='absent'", "", b""
    exists = target.exists()
    if exp == "absent":
        if exists:
            cur_sha = ""
            if target.is_file():
                try:
                    cur_sha = hashlib.sha256(target.read_bytes()).hexdigest()
                except OSError:
                    cur_sha = ""
            return False, "文件已存在（期望其不存在），请重新读取并提供当前 sha256", cur_sha, b""
        return True, "", "", b""
    if not exists or not target.is_file():
        return False, "文件不存在或类型已变化，请重新读取后再写入", "", b""
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        return False, f"读取文件失败: {exc}", "", b""
    current = hashlib.sha256(raw_bytes).hexdigest()
    if current != exp:
        return (
            False,
            f"文件已变更（期望 sha256={exp}，当前 sha256={current}），请重新 fs_read 后再写入",
            current,
            raw_bytes,
        )
    return True, "", current, raw_bytes
