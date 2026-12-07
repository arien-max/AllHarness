"""SQLite WAL read-only connection pool, PRAGMA tuner, and dirty-row diff helpers.

Pure Python 3.11+ stdlib. Keeps `storage.py` compact and unlocks concurrent
non-blocking read queries alongside single-writer WAL mutations.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable


def configure_wal_connection(conn: sqlite3.Connection, *, read_only: bool = False) -> None:
    """Apply high-throughput SQLite WAL pragmas safely across platforms."""
    pragmas = [
        "PRAGMA temp_store=MEMORY;",
        "PRAGMA mmap_size=268435456;",
        f"PRAGMA cache_size={-16000 if read_only else -32000};",
    ]
    if read_only:
        pragmas.insert(0, "PRAGMA query_only=ON;")
        pragmas.append("PRAGMA busy_timeout=5000;")
    else:
        pragmas = [
            "PRAGMA journal_mode=WAL;",
            "PRAGMA synchronous=NORMAL;",
            "PRAGMA foreign_keys=ON;",
            "PRAGMA busy_timeout=15000;",
            "PRAGMA journal_size_limit=67108864;",
            *pragmas,
        ]
    for stmt in pragmas:
        try:
            conn.execute(stmt)
        except sqlite3.Error:
            pass


class ReadOnlyConnPool:
    """Thread-local read-only SQLite WAL connection pool with deterministic close_all()."""

    def __init__(
        self,
        db_path: Path,
        *,
        udf_registrars: tuple[Callable[[sqlite3.Connection], None], ...] = (),
    ) -> None:
        self.db_path = Path(db_path)
        self._udf_registrars = udf_registrars
        self._lock = threading.Lock()
        self._conns: dict[int, sqlite3.Connection] = {}
        self._closed = False
        self._skip_temp_nt = os.name == "nt" and str(self.db_path).startswith(tempfile.gettempdir())

    def acquire(self) -> sqlite3.Connection | None:
        """Return a thread-local ?mode=ro connection or None if DB is not yet on disk."""
        if self._closed or self._skip_temp_nt or not self.db_path.is_file():
            return None
        tid = threading.get_ident()
        with self._lock:
            if self._closed:
                return None
            con = self._conns.get(tid)
        if con is not None:
            return con
        try:
            uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
            con.row_factory = sqlite3.Row
            configure_wal_connection(con, read_only=True)
            for reg in self._udf_registrars:
                reg(con)
            with self._lock:
                if self._closed:
                    con.close()
                    return None
                self._conns[tid] = con
            return con
        except sqlite3.Error:
            return None

    def close_all(self) -> None:
        """Close every pooled read-only connection (prevents Windows temp-dir unlink locks)."""
        with self._lock:
            self._closed = True
            conns = list(self._conns.values())
            self._conns.clear()
        for con in conns:
            try:
                con.close()
            except Exception:
                pass


class RevisionFacetCache:
    """Caches global task counts/facets keyed by (revision, live_task_ids)."""

    def __init__(self, ttl_sec: float = 10.0) -> None:
        self._ttl_sec = float(ttl_sec)
        self._lock = threading.Lock()
        self._key: tuple[Any, ...] | None = None
        self._ts: float = 0.0
        self._val: tuple[list[str], list[str], list[str], dict[str, int]] | None = None

    def get(self, key: tuple[Any, ...]) -> tuple[list[str], list[str], list[str], dict[str, int]] | None:
        now = time.monotonic()
        with self._lock:
            if self._key == key and self._val is not None and (now - self._ts) <= self._ttl_sec:
                return self._val
        return None

    def set(self, key: tuple[Any, ...], val: tuple[list[str], list[str], list[str], dict[str, int]]) -> None:
        with self._lock:
            self._key = key
            self._ts = time.monotonic()
            self._val = val

    def invalidate(self) -> None:
        with self._lock:
            self._key = None
            self._val = None


def diff_agent_rows(
    rows: list[tuple[Any, ...]],
    synced: dict[str, tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    """Return only agent rows whose tuple changed since last sync."""
    dirty: list[tuple[Any, ...]] = []
    for row in rows:
        name = str(row[0])
        if synced.get(name) != row:
            dirty.append(row)
    return dirty


def diff_task_rows(
    rows: list[tuple[Any, ...]],
    synced: dict[int, tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    """Return only task rows whose tuple changed since last sync."""
    dirty: list[tuple[Any, ...]] = []
    for row in rows:
        tid = int(row[0])
        if synced.get(tid) != row:
            dirty.append(row)
    return dirty


def diff_msg_rows(
    rows: list[tuple[Any, ...]],
    synced_ids: set[int],
) -> list[tuple[Any, ...]]:
    """Return only newly added message rows (messages are immutable once inserted)."""
    return [row for row in rows if int(row[0]) not in synced_ids]


AGENT_UPSERT_SQL = """
INSERT INTO agents(
    name, harness, label, model, instance, session_key,
    tasks_count, done_count, cursor_msg_id, last_seen, meta_json
) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(name) DO UPDATE SET
    harness = excluded.harness,
    label = excluded.label,
    model = excluded.model,
    instance = excluded.instance,
    session_key = excluded.session_key,
    tasks_count = excluded.tasks_count,
    done_count = excluded.done_count,
    cursor_msg_id = excluded.cursor_msg_id,
    last_seen = excluded.last_seen,
    meta_json = excluded.meta_json
"""

TASK_UPSERT_SQL = """
INSERT INTO tasks(
    id, agent, assignee, title, status, mode, intent, kind,
    project, priority, harness, active_harness, lane, worktree,
    pid, host, note, continued_from, parent_id, expire_reason,
    result, created_at, updated_at, beat_at, expires_at,
    granted_at, closed_at, scope_json, scope_text, modules_json,
    acceptance_json, client_json, extra_json, msg_count, last_msg
) VALUES(
    ?, ?, ?, ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?,
    ?, ?, ?, ?, ?
)
ON CONFLICT(id) DO UPDATE SET
    agent = excluded.agent,
    assignee = excluded.assignee,
    title = excluded.title,
    status = excluded.status,
    mode = excluded.mode,
    intent = excluded.intent,
    kind = excluded.kind,
    project = excluded.project,
    priority = excluded.priority,
    harness = excluded.harness,
    active_harness = excluded.active_harness,
    lane = excluded.lane,
    worktree = excluded.worktree,
    pid = excluded.pid,
    host = excluded.host,
    note = excluded.note,
    continued_from = excluded.continued_from,
    parent_id = excluded.parent_id,
    expire_reason = excluded.expire_reason,
    result = excluded.result,
    created_at = excluded.created_at,
    updated_at = excluded.updated_at,
    beat_at = excluded.beat_at,
    expires_at = excluded.expires_at,
    granted_at = excluded.granted_at,
    closed_at = excluded.closed_at,
    scope_json = excluded.scope_json,
    scope_text = excluded.scope_text,
    modules_json = excluded.modules_json,
    acceptance_json = excluded.acceptance_json,
    client_json = excluded.client_json,
    extra_json = excluded.extra_json,
    msg_count = excluded.msg_count,
    last_msg = excluded.last_msg
"""


def task_to_row(t: dict, core_keys: frozenset[str], default_project: str, json_dumps_fn) -> tuple:
    scope = t.get("scope") or []
    msgs = t.get("messages") or []
    client = t.get("client") or {}
    harness = str(client.get("harness") or t.get("harness") or "")
    active_harness = str(t.get("active_harness") or harness or "")
    extra = {k: v for k, v in t.items() if k not in core_keys}
    last_msg = str((msgs[-1] or {}).get("text") or "")[:160] if msgs else ""
    return (
        int(t["id"]), str(t.get("agent") or ""), str(t.get("assignee") or ""),
        str(t.get("title") or ""), str(t.get("status") or "active"),
        str(t.get("mode") or "advisory"), str(t.get("intent") or "edit"),
        str(t.get("kind") or "dev"), str(t.get("project") or default_project),
        int(t.get("priority") or 5), harness, active_harness,
        str(t.get("lane") or ""), str(t.get("worktree") or ""),
        int(t["pid"]) if t.get("pid") not in (None, "") else None,
        str(t.get("host") or ""), str(t.get("note") or ""),
        int(t["continued_from"]) if t.get("continued_from") not in (None, "") else None,
        int(t["parent"]) if t.get("parent") not in (None, "") else None,
        str(t.get("expire_reason") or ""), str(t.get("result") or ""),
        t.get("created_at"), t.get("updated_at"), t.get("beat_at"),
        t.get("expires_at"), t.get("granted_at"), t.get("closed_at"),
        json_dumps_fn(scope), "\n".join(str(x) for x in scope[:200]),
        json_dumps_fn(t.get("modules") or []), json_dumps_fn(t.get("acceptance") or []),
        json_dumps_fn(client), json_dumps_fn(extra), len(msgs), last_msg,
    )


def row_to_task(row: sqlite3.Row, json_loads_fn, messages: list[dict] | None = None) -> dict:
    extra = json_loads_fn(row["extra_json"], {})
    task: dict[str, Any] = dict(extra)
    task.update({
        "id": row["id"], "agent": row["agent"], "assignee": row["assignee"],
        "title": row["title"], "status": row["status"], "mode": row["mode"],
        "intent": row["intent"], "kind": row["kind"], "project": row["project"],
        "priority": row["priority"], "harness": row["harness"],
        "active_harness": row["active_harness"] or row["harness"],
        "lane": row["lane"], "worktree": row["worktree"], "pid": row["pid"],
        "host": row["host"], "note": row["note"],
        "continued_from": row["continued_from"], "parent": row["parent_id"],
        "expire_reason": row["expire_reason"], "result": row["result"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "beat_at": row["beat_at"], "expires_at": row["expires_at"],
        "granted_at": row["granted_at"], "closed_at": row["closed_at"],
        "scope": json_loads_fn(row["scope_json"], []),
        "modules": json_loads_fn(row["modules_json"], []),
        "acceptance": json_loads_fn(row["acceptance_json"], []),
        "client": json_loads_fn(row["client_json"], {}),
        "messages": messages if messages is not None else [],
    })
    return task


def closed_task_fp(t: dict[str, Any]) -> tuple[Any, ...]:
    """O(1) fingerprint for archived closed tasks to skip 400x JSON re-serializations."""
    msgs = t.get("messages") or ()
    return (
        t.get("status"),
        t.get("updated_at"),
        t.get("closed_at"),
        t.get("result"),
        t.get("note"),
        len(msgs),
    )


def sync_state_atomic(
    conn: sqlite3.Connection,
    state: dict[str, Any],
    revision: int,
    *,
    set_meta_fn: Callable[[str, Any], None],
    agent_known_keys: frozenset[str],
    task_to_row_fn: Callable[[dict[str, Any]], tuple[Any, ...]],
    json_dumps_fn: Callable[[Any], str],
    synced_agents: dict[str, tuple[Any, ...]],
    synced_tasks: dict[int, tuple[Any, ...]],
    synced_closed_fp: dict[int, tuple[Any, ...]],
    synced_msg_ids: set[int],
    record_migration: bool = False,
    dirty_task_id: int | None = None,
    fast_dirty: bool = False,
    event: dict[str, Any] | None = None,
) -> None:
    """Single-transaction incremental WAL sync + optional audit event commit."""
    dirty_tid = int(dirty_task_id) if dirty_task_id not in (None, "") else None
    now = time.time()

    agent_rows: list[tuple[Any, ...]] = []
    for name, rec in (state.get("agents") or {}).items():
        if not isinstance(rec, dict):
            continue
        meta = {k: v for k, v in rec.items() if k not in agent_known_keys}
        agent_rows.append((
            str(name),
            str(rec.get("harness") or ""),
            str(rec.get("label") or ""),
            str(rec.get("model") or ""),
            str(rec.get("instance") or ""),
            str(rec.get("session_key") or ""),
            int(rec.get("tasks") or 0),
            int(rec.get("done") or 0),
            int(rec.get("cursor") or 0),
            rec.get("last_seen"),
            json_dumps_fn(meta),
        ))
    dirty_agents = diff_agent_rows(agent_rows, synced_agents)

    task_rows: list[tuple[Any, ...]] = []
    msg_rows: list[tuple[Any, ...]] = []
    next_closed_fp: dict[int, tuple[Any, ...]] = {}

    for t in state.get("tasks") or []:
        tid = int(t["id"])
        status = str(t.get("status") or "active")
        is_live = status in ("active", "waiting")
        if fast_dirty and not is_live and tid != dirty_tid:
            fp = closed_task_fp(t)
            if synced_closed_fp.get(tid) == fp and tid in synced_tasks:
                next_closed_fp[tid] = fp
                continue
            next_closed_fp[tid] = fp
        elif not is_live:
            next_closed_fp[tid] = closed_task_fp(t)

        row = task_to_row_fn(t)
        if synced_tasks.get(tid) != row:
            task_rows.append(row)
        for m in t.get("messages") or []:
            if not isinstance(m, dict) or m.get("id") is None:
                continue
            mid = int(m["id"])
            if mid in synced_msg_ids:
                continue
            m_meta = {k: v for k, v in m.items() if k not in ("id", "at", "from", "to", "text", "ts")}
            msg_rows.append((
                mid,
                tid,
                str(m.get("from") or "agent"),
                str(m.get("to") or ""),
                str(m.get("text") or ""),
                float(m.get("ts") or t.get("updated_at") or now),
                json_dumps_fn(m_meta),
            ))

    with conn:
        set_meta_fn("next_task", int(state.get("next_task") or 1))
        set_meta_fn("next_msg", int(state.get("next_msg") or 1))
        set_meta_fn("revision", int(revision))
        if record_migration:
            set_meta_fn("migrated_from_json_at", str(now))
        if dirty_agents:
            conn.executemany(AGENT_UPSERT_SQL, dirty_agents)
        if task_rows:
            conn.executemany(TASK_UPSERT_SQL, task_rows)
        if msg_rows:
            conn.executemany(
                """
                INSERT OR IGNORE INTO messages(
                    id, task_id, sender, recipient, text, created_at, meta_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                msg_rows,
            )
        if event is not None:
            ev_tid = event.get("task_id")
            ev_rid = event.get("run_id")
            conn.execute(
                "INSERT INTO events(revision, event_type, task_id, run_id, actor, payload_json, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    int(revision),
                    str(event.get("type") or "state_change"),
                    int(ev_tid) if ev_tid not in (None, "") else None,
                    int(ev_rid) if ev_rid not in (None, "") else None,
                    str(event.get("actor") or "")[:64],
                    json_dumps_fn(event.get("payload") or {}),
                    now,
                ),
            )
            if int(revision) % 500 == 0:
                conn.execute(
                    "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 50000)"
                )

    for row in dirty_agents:
        synced_agents[str(row[0])] = row
    for row in task_rows:
        synced_tasks[int(row[0])] = row
    synced_closed_fp.clear()
    synced_closed_fp.update(next_closed_fp)
    for row in msg_rows:
        synced_msg_ids.add(int(row[0]))


class CoalescingWriteBatcher:
    """Bounded coalescing write batcher (inspired by T3 Code ProviderCommitBatch).

    Batches high-frequency writes up to ``max_events`` / ``max_bytes`` / ``max_hold_sec``
    and coalesces snapshot updates sharing the same ``coalesce_key_fn(item)``.
    """

    def __init__(
        self,
        flush_fn: Callable[[list[dict[str, Any]]], None],
        *,
        max_events: int = 64,
        max_bytes: int = 1_048_576,
        max_hold_sec: float = 0.10,
        coalesce_key_fn: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        import json as _json
        import threading as _threading

        self._json = _json
        self._flush_fn = flush_fn
        self._max_events = max(1, int(max_events))
        self._max_bytes = max(1024, int(max_bytes))
        self._max_hold_sec = max(0.01, float(max_hold_sec))
        self._coalesce_key_fn = coalesce_key_fn
        self._lock = _threading.Lock()
        self._items: list[dict[str, Any]] = []
        self._key_index: dict[str, int] = {}
        self._bytes = 0
        self._timer: Any = None
        self._flushed_batches = 0

    def _cancel_timer_locked(self) -> None:
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None

    def enqueue(self, item: dict[str, Any]) -> int:
        import threading as _threading

        raw_bytes = len(self._json.dumps(item, ensure_ascii=False).encode("utf-8"))
        flush_now: list[dict[str, Any]] = []
        with self._lock:
            ck = self._coalesce_key_fn(item) if self._coalesce_key_fn else ""
            if ck and ck in self._key_index:
                idx = self._key_index[ck]
                self._items[idx] = item
            else:
                if ck:
                    self._key_index[ck] = len(self._items)
                self._items.append(item)
                self._bytes += raw_bytes
            if len(self._items) >= self._max_events or self._bytes >= self._max_bytes:
                flush_now = self._drain_locked()
            elif self._timer is None:
                t = _threading.Timer(self._max_hold_sec, self.flush)
                t.daemon = True
                self._timer = t
                t.start()
        if flush_now:
            try:
                self._flush_fn(flush_now)
                return len(flush_now)
            except Exception:
                self._restore_batch(flush_now)
                raise
        return 0

    def _restore_batch(self, batch: list[dict[str, Any]]) -> None:
        if not batch:
            return
        with self._lock:
            merged = list(batch) + list(self._items)
            self._items = merged
            self._key_index.clear()
            total_b = 0
            for idx, it in enumerate(self._items):
                ck = self._coalesce_key_fn(it) if self._coalesce_key_fn else ""
                if ck:
                    self._key_index[ck] = idx
                total_b += len(self._json.dumps(it, ensure_ascii=False).encode("utf-8"))
            self._bytes = total_b

    def _drain_locked(self) -> list[dict[str, Any]]:
        self._cancel_timer_locked()
        batch = list(self._items)
        self._items.clear()
        self._key_index.clear()
        self._bytes = 0
        if batch:
            self._flushed_batches += 1
        return batch

    def flush(self) -> int:
        with self._lock:
            batch = self._drain_locked()
        if batch:
            try:
                self._flush_fn(batch)
            except Exception:
                self._restore_batch(batch)
                raise
        return len(batch)

