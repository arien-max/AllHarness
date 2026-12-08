"""AllHarness Gateway 10x acceleration core: orjson, zero-subprocess git HEAD,
singleflight TTL/SWR cache, domain response cache, and startup prewarmer.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Callable

try:
    import orjson as _orjson  # type: ignore
except Exception:
    _orjson = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def fast_json_bytes(obj: Any) -> bytes:
    """Serialize *obj* to UTF-8 JSON bytes using orjson when available."""
    if _orjson is not None:
        try:
            return _orjson.dumps(obj, option=_orjson.OPT_NON_STR_KEYS)
        except Exception:
            pass
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------------
# Zero-subprocess .git/HEAD resolver (replaces 60ms `git rev-parse` spawns)
# ---------------------------------------------------------------------------
_GIT_HEAD_CACHE: dict[str, tuple[float, str]] = {}
_GIT_HEAD_LOCK = threading.Lock()


def _resolve_git_dir(root: Path) -> Path | None:
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            first = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
            if first.lower().startswith("gitdir:"):
                raw = first.split(":", 1)[1].strip()
                cand = Path(raw)
                return cand if cand.is_absolute() else (root / cand).resolve()
        except Exception:
            return None
    return None


def _read_packed_ref(common_dir: Path, ref_name: str) -> str:
    packed = common_dir / "packed-refs"
    if not packed.is_file():
        return ""
    try:
        for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("^"):
                continue
            parts = s.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref_name:
                return parts[0].strip()
    except OSError:
        pass
    return ""


def fast_git_head(repo_root: str | Path, short: int = 7) -> str:
    """Return short HEAD SHA in <0.1ms by reading .git/HEAD directly."""
    if not repo_root:
        return ""
    root = Path(repo_root)
    git_dir = _resolve_git_dir(root)
    if git_dir is None:
        return ""
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return ""
    try:
        head_txt = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        head_txt = ""

    if head_txt and not head_txt.startswith("ref:"):
        sha = head_txt.strip()
        if len(sha) >= short and all(c in "0123456789abcdefABCDEF" for c in sha[:short]):
            return sha[:short]

    if head_txt.startswith("ref:"):
        ref_name = head_txt[4:].strip()
        common_dir = git_dir
        commondir_file = git_dir / "commondir"
        if commondir_file.is_file():
            try:
                rel_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                if rel_common:
                    cand = (git_dir / rel_common).resolve()
                    if cand.is_dir():
                        common_dir = cand
            except OSError:
                pass
        for base in (git_dir, common_dir):
            ref_path = base / ref_name
            if ref_path.is_file():
                try:
                    val = ref_path.read_text(encoding="utf-8", errors="replace").strip()
                    if len(val) >= short:
                        return val[:short]
                except OSError:
                    pass
        packed_sha = _read_packed_ref(common_dir, ref_name)
        if len(packed_sha) >= short:
            return packed_sha[:short]

    # Fallback with 5s cache only if direct file parsing couldn't resolve
    cache_key = str(root)
    now = time.monotonic()
    with _GIT_HEAD_LOCK:
        cached = _GIT_HEAD_CACHE.get(cache_key)
        if cached and (now - cached[0]) < 5.0:
            return cached[1]
    sha = ""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", f"--short={short}", "HEAD"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        sha = proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        sha = ""
    with _GIT_HEAD_LOCK:
        _GIT_HEAD_CACHE[cache_key] = (now, sha)
    return sha


# ---------------------------------------------------------------------------
# Singleflight TTL + SWR Cache
# ---------------------------------------------------------------------------
class TTLSWRCache:
    """Thread-safe cache with singleflight deduplication, namespace invalidation, and SWR."""

    def __init__(self, max_entries: int = 512) -> None:
        self._max_entries = max(32, int(max_entries))
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, Any], tuple[float, float, Any]] = {}
        self._inflight: dict[tuple[str, Any], threading.Event] = {}
        self._bg_refreshing: set[tuple[str, Any]] = set()
        self._ns_epochs: dict[str, int] = {}

    def epoch(self, namespace: str) -> int:
        with self._lock:
            return self._ns_epochs.get(namespace, 0)

    def invalidate_namespace(self, namespace: str) -> None:
        with self._lock:
            self._ns_epochs[namespace] = self._ns_epochs.get(namespace, 0) + 1
            dead = [k for k in self._entries if k[0] == namespace]
            for k in dead:
                self._entries.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            for ns in list(self._ns_epochs.keys()):
                self._ns_epochs[ns] += 1
            self._entries.clear()

    def get_or_compute(
        self,
        namespace: str,
        key: Any,
        compute_fn: Callable[[], Any],
        *,
        ttl: float = 10.0,
        swr: float = 0.0,
        force: bool = False,
    ) -> Any:
        full_key = (namespace, key)
        now = time.monotonic()

        if not force:
            with self._lock:
                hit = self._entries.get(full_key)
                if hit is not None:
                    created_at, stored_ttl, val = hit
                    age = now - created_at
                    if age <= stored_ttl:
                        return val
                    if swr > 0.0 and age <= (stored_ttl + swr):
                        if full_key not in self._bg_refreshing:
                            self._bg_refreshing.add(full_key)
                            self._trigger_bg_refresh(full_key, ttl, compute_fn)
                        return val

        # Singleflight coordination
        leader = False
        ev: threading.Event | None = None
        with self._lock:
            if not force:
                hit = self._entries.get(full_key)
                if hit is not None and (time.monotonic() - hit[0]) <= hit[1]:
                    return hit[2]
            ev = self._inflight.get(full_key)
            if ev is None:
                ev = threading.Event()
                self._inflight[full_key] = ev
                leader = True
                start_epoch = self._ns_epochs.get(namespace, 0)

        if not leader and ev is not None:
            ev.wait(timeout=15.0)
            with self._lock:
                hit = self._entries.get(full_key)
                if hit is not None:
                    return hit[2]
            return compute_fn()

        try:
            val = compute_fn()
            with self._lock:
                if self._ns_epochs.get(namespace, 0) == start_epoch:
                    if len(self._entries) >= self._max_entries:
                        # Evict oldest 10%
                        oldest = sorted(self._entries.items(), key=lambda kv: kv[1][0])[: max(1, self._max_entries // 10)]
                        for ok, _ in oldest:
                            self._entries.pop(ok, None)
                    self._entries[full_key] = (time.monotonic(), float(ttl), val)
            return val
        finally:
            with self._lock:
                cur_ev = self._inflight.pop(full_key, None)
                if cur_ev is not None:
                    cur_ev.set()

    def _trigger_bg_refresh(self, full_key: tuple[str, Any], ttl: float, compute_fn: Callable[[], Any]) -> None:
        ns = full_key[0]
        with self._lock:
            start_epoch = self._ns_epochs.get(ns, 0)

        def _worker() -> None:
            try:
                val = compute_fn()
                with self._lock:
                    if self._ns_epochs.get(ns, 0) == start_epoch:
                        self._entries[full_key] = (time.monotonic(), float(ttl), val)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._bg_refreshing.discard(full_key)

        t = threading.Thread(target=_worker, name=f"swr-{ns}", daemon=True)
        t.start()


GLOBAL_CACHE = TTLSWRCache(max_entries=768)


# ---------------------------------------------------------------------------
# Domain GET Response Cache (for /_board/api/* and /_board/mcp/admin/*)
# ---------------------------------------------------------------------------
_ROUTE_DOMAIN_POLICIES: tuple[tuple[str, str, float, float], ...] = (
    ("/_board/api/harnesses/matrix", "harnesses", 10.0, 20.0),
    ("/_board/api/harnesses", "harnesses", 10.0, 20.0),
    ("/_board/api/skills/local", "skills", 15.0, 30.0),
    ("/_board/api/shared/context", "shared", 10.0, 20.0),
    ("/_board/api/collaboration/options", "collaboration", 10.0, 20.0),
    ("/_board/api/collaboration", "collaboration", 5.0, 10.0),
    ("/_board/api/kb/overview", "kb", 12.0, 20.0),
    ("/_board/api/kb/health", "kb", 15.0, 30.0),
    ("/_board/api/kb/wiki/tree", "kb", 15.0, 30.0),
    ("/_board/api/context/index", "context", 15.0, 30.0),
    ("/_board/api/traces", "traces", 8.0, 15.0),
    ("/_board/api/worktrees/snapshots", "worktrees", 8.0, 15.0),
    ("/_board/api/worktrees/ports", "worktrees", 8.0, 15.0),
    ("/_board/api/usage/analytics", "usage", 15.0, 30.0),
    ("/_board/api/usage", "usage", 10.0, 20.0),
    ("/_board/api/cockpit", "cockpit", 3.0, 6.0),
)

_WRITE_INVALIDATION_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("/_board/api/harnesses", ("harnesses", "cockpit", "collaboration")),
    ("/_board/api/skills", ("skills", "shared", "cockpit", "collaboration")),
    ("/_board/api/projects", ("shared", "skills", "cockpit", "collaboration", "kb")),
    ("/_board/api/shared", ("shared", "cockpit")),
    ("/_board/api/collaboration", ("collaboration", "cockpit")),
    ("/_board/api/kb", ("kb",)),
    ("/_board/api/context", ("context",)),
    ("/_board/api/traces", ("traces",)),
    ("/_board/api/worktrees", ("worktrees", "harnesses", "cockpit")),
    ("/_board/api/usage", ("usage",)),
    ("/_board/api/claim", ("cockpit", "worktrees")),
    ("/_board/api/acquire", ("cockpit", "worktrees")),
    ("/_board/api/release", ("cockpit", "worktrees")),
    ("/_board/api/close", ("cockpit", "worktrees")),
    ("/_board/api/take", ("cockpit",)),
    ("/_board/api/assign", ("cockpit",)),
    ("/_board/api/tasks", ("cockpit", "worktrees")),
    ("/_board/api/mcp-errors", ("shared", "cockpit")),
    ("/_board/mcp/admin/external", ("mcp_ext", "collaboration")),
)

_RESPONSE_CACHE = TTLSWRCache(max_entries=512)


class DomainResponseCache:
    """Short-TTL + SWR HTTP response cache keyed by route, query, auth role & project."""

    @staticmethod
    def match_policy(route: str) -> tuple[str, float, float] | None:
        for prefix, ns, ttl, swr in _ROUTE_DOMAIN_POLICIES:
            if route == prefix:
                return ns, ttl, swr
        return None

    @staticmethod
    def is_force_query(query: dict[str, list[str]]) -> bool:
        for flag in ("force", "refresh", "nocache"):
            vals = query.get(flag)
            if vals and str(vals[0]).strip().lower() in ("1", "true", "yes"):
                return True
        return False

    @classmethod
    def get_or_dispatch(
        cls,
        route: str,
        raw_path: str,
        query: dict[str, list[str]],
        auth: dict[str, Any],
        board: Any,
        compute_fn: Callable[[], tuple[int, dict[str, str], bytes]],
    ) -> tuple[int, dict[str, str], bytes] | None:
        pol = cls.match_policy(route)
        if pol is None:
            return None
        ns, ttl, swr = pol
        force = cls.is_force_query(query)
        role = str(auth.get("role") or "")
        proj = str(auth.get("project") or "") if role == "project" else ""
        rev = int(getattr(board, "revision", 0) or 0) if ns == "cockpit" else 0
        key = (id(board), raw_path, role, proj, rev)
        status, hdrs, body = _RESPONSE_CACHE.get_or_compute(
            ns,
            key,
            compute_fn,
            ttl=ttl,
            swr=swr,
            force=force,
        )
        if status != 200:
            _RESPONSE_CACHE.invalidate_namespace(ns)
        return status, dict(hdrs), body

    @classmethod
    def invalidate_for_write(cls, route: str) -> None:
        for prefix, namespaces in _WRITE_INVALIDATION_MAP:
            if route.startswith(prefix):
                for ns in namespaces:
                    _RESPONSE_CACHE.invalidate_namespace(ns)
                    GLOBAL_CACHE.invalidate_namespace(ns)

    @classmethod
    def clear_all(cls) -> None:
        _RESPONSE_CACHE.clear()
        GLOBAL_CACHE.clear()


# ---------------------------------------------------------------------------
# Targeted Domain Helpers (worktree discovery & fast SQLite hub counts)
# ---------------------------------------------------------------------------
def cached_discover_worktrees(
    board: Any,
    project: str,
    force_refresh: bool,
    fetch_fn: Callable[[], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Cache worktree discovery (10s TTL + 60s SWR) to eliminate 800ms cold cockpit stalls."""
    key = (id(board), str(project or ""))
    return GLOBAL_CACHE.get_or_compute(
        "worktrees",
        key,
        fetch_fn,
        ttl=10.0,
        swr=60.0,
        force=bool(force_refresh),
    )


def fast_hub_counts(storage: Any) -> dict[str, int] | None:
    """Fetch all 5 hub counts in a single SQLite lock acquisition."""
    conn = getattr(storage, "conn", None)
    db_lock = getattr(storage, "_db_lock", None)
    if conn is None or db_lock is None:
        return None
    try:
        with db_lock:
            row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM projects),
                    (SELECT COUNT(*) FROM skills),
                    (SELECT COUNT(*) FROM skills WHERE shared = 1),
                    (SELECT COUNT(*) FROM mcp_errors),
                    (SELECT COUNT(*) FROM mcp_errors WHERE shared = 1)
                """
            ).fetchone()
        if not row:
            return None
        return {
            "projectsTotal": int(row[0] or 0),
            "skillsTotal": int(row[1] or 0),
            "skillsShared": int(row[2] or 0),
            "mcpErrorsTotal": int(row[3] or 0),
            "mcpErrorsShared": int(row[4] or 0),
        }
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Startup Background Prewarmer
# ---------------------------------------------------------------------------
_PREWARM_LOCK = threading.Lock()
_PREWARM_STARTED = False


def start_background_prewarm(board: Any = None, page_mod: Any = None) -> None:
    """Warm precompressed page bundles & hot board caches in background after bind."""
    global _PREWARM_STARTED
    with _PREWARM_LOCK:
        if _PREWARM_STARTED:
            return
        _PREWARM_STARTED = True

    def _run() -> None:
        tasks: list[Callable[[], Any]] = []
        if page_mod is not None and hasattr(page_mod, "prewarm_bundles"):
            tasks.append(page_mod.prewarm_bundles)
        if board is not None:
            if hasattr(board, "runner") and hasattr(board.runner, "list_harnesses"):
                tasks.append(board.runner.list_harnesses)
            if hasattr(board, "cockpit"):
                tasks.append(board.cockpit)
            if hasattr(board, "scan_local_skills"):
                tasks.append(board.scan_local_skills)
            if hasattr(board, "shared_context"):
                tasks.append(board.shared_context)
            tasks.append(lambda: __import__("agent_board.collaboration", fromlist=["manager"]).manager(board).catalog())
        if not tasks:
            return
        with ThreadPoolExecutor(max_workers=min(4, len(tasks)), thread_name_prefix="gw-prewarm") as pool:
            futs = [pool.submit(fn) for fn in tasks]
            for fut in futs:
                try:
                    fut.result(timeout=20.0)
                except Exception:
                    pass

    t = threading.Thread(target=_run, name="gateway-prewarm", daemon=True)
    t.start()
