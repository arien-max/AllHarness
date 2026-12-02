"""SQLite WAL persistence, JSON migration, and paginated queries for Agent Board."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .client_family import client_family
from .collaboration_store import SCHEMA as COLLABORATION_SCHEMA
from .storage_chat import SQLiteChatStore
from .storage_utils import _iso, _json_dumps, _json_loads


def _mins(seconds: float) -> int:
    return int(max(0.0, seconds) // 60)


_SCHEMA_VERSION = 1
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY,
    harness TEXT DEFAULT '',
    label TEXT DEFAULT '',
    model TEXT DEFAULT '',
    instance TEXT DEFAULT '',
    session_key TEXT DEFAULT '',
    tasks_count INTEGER NOT NULL DEFAULT 0,
    done_count INTEGER NOT NULL DEFAULT 0,
    cursor_msg_id INTEGER NOT NULL DEFAULT 0,
    last_seen REAL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    agent TEXT NOT NULL,
    assignee TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'advisory',
    intent TEXT NOT NULL DEFAULT 'edit',
    kind TEXT NOT NULL DEFAULT 'dev',
    project TEXT NOT NULL DEFAULT 'default',
    priority INTEGER NOT NULL DEFAULT 5,
    harness TEXT NOT NULL DEFAULT '',
    active_harness TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL DEFAULT '',
    worktree TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    host TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    continued_from INTEGER,
    parent_id INTEGER,
    expire_reason TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL,
    beat_at REAL,
    expires_at REAL,
    granted_at REAL,
    closed_at REAL,
    scope_json TEXT NOT NULL DEFAULT '[]',
    scope_text TEXT NOT NULL DEFAULT '',
    modules_json TEXT NOT NULL DEFAULT '[]',
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    client_json TEXT NOT NULL DEFAULT '{}',
    extra_json TEXT NOT NULL DEFAULT '{}',
    msg_count INTEGER NOT NULL DEFAULT 0,
    last_msg TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    harness TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    agent_name TEXT NOT NULL DEFAULT '',
    exec_mode TEXT NOT NULL DEFAULT 'exec',
    status TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    cmd_preview TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    exit_code INTEGER,
    started_at REAL,
    finished_at REAL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    log_path TEXT NOT NULL DEFAULT '',
    output_tail TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    switched_from_run_id INTEGER,
    switched_from_harness TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    revision INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    task_id INTEGER,
    run_id INTEGER,
    actor TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agents_harness ON agents(harness);
CREATE INDEX IF NOT EXISTS idx_agents_last_seen ON agents(last_seen DESC);

CREATE INDEX IF NOT EXISTS idx_tasks_status_updated ON tasks(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_project_status_id ON tasks(project, status, id DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_agent_status ON tasks(agent, status);
CREATE INDEX IF NOT EXISTS idx_tasks_harness_status ON tasks(active_harness, status);
CREATE INDEX IF NOT EXISTS idx_tasks_mode_status ON tasks(mode, status);
CREATE INDEX IF NOT EXISTS idx_tasks_updated_id ON tasks(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status_priority_id ON tasks(status, priority DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status_expires_id ON tasks(status, expires_at ASC, id DESC);

CREATE INDEX IF NOT EXISTS idx_messages_task_id ON messages(task_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_messages_recipient_id ON messages(recipient, id ASC);

CREATE INDEX IF NOT EXISTS idx_runs_task_id ON task_runs(task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status_started ON task_runs(status, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_harness_id ON task_runs(harness, id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_started_id ON task_runs(started_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_events_revision ON events(revision DESC);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_type_id ON events(event_type, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_task_id ON events(task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_actor_id ON events(actor, id DESC);

CREATE TABLE IF NOT EXISTS projects (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    root_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_by TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL,
    last_injected_at REAL,
    injection_json TEXT NOT NULL DEFAULT '{}',
    token_hash TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_projects_root ON projects(root_path);
CREATE INDEX IF NOT EXISTS idx_projects_status_updated ON projects(status, updated_at DESC, key ASC);

CREATE TABLE IF NOT EXISTS skill_catalog (
    id TEXT PRIMARY KEY,
    harness TEXT NOT NULL DEFAULT 'shared',
    client_label TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'user',
    project_key TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    available INTEGER NOT NULL DEFAULT 1,
    shared INTEGER NOT NULL DEFAULT 0,
    shared_at REAL,
    shared_by TEXT NOT NULL DEFAULT '',
    first_seen REAL,
    last_seen REAL,
    content_text TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_skill_catalog_harness ON skill_catalog(harness, shared, available);
CREATE INDEX IF NOT EXISTS idx_skill_catalog_project ON skill_catalog(project_key, shared);
CREATE INDEX IF NOT EXISTS idx_skill_catalog_shared_avail ON skill_catalog(shared DESC, available DESC, harness, name);
CREATE INDEX IF NOT EXISTS idx_skill_catalog_name ON skill_catalog(name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS skill_roots (
    id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL UNIQUE,
    harness TEXT NOT NULL DEFAULT 'custom',
    client_label TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_skill_roots_harness ON skill_roots(harness);

CREATE TABLE IF NOT EXISTS mcp_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signature TEXT NOT NULL,
    harness TEXT NOT NULL DEFAULT 'unknown',
    project_key TEXT NOT NULL DEFAULT '',
    server_name TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL,
    context_text TEXT NOT NULL DEFAULT '',
    solution_text TEXT NOT NULL DEFAULT '',
    shared INTEGER NOT NULL DEFAULT 0,
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_seen REAL,
    last_seen REAL,
    reported_by TEXT NOT NULL DEFAULT '',
    shared_at REAL,
    shared_by TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_mcp_errors_sig ON mcp_errors(signature, harness, server_name);
CREATE INDEX IF NOT EXISTS idx_mcp_errors_shared ON mcp_errors(shared, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_errors_project_last ON mcp_errors(project_key, shared, last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_errors_harness_last ON mcp_errors(harness, last_seen DESC);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    harness TEXT NOT NULL,
    cwd TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    permission_mode TEXT NOT NULL DEFAULT 'default',
    effort TEXT NOT NULL DEFAULT '',
    acp_session_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'created',
    title TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    process_pid INTEGER,
    created_at REAL,
    updated_at REAL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_task ON chat_sessions(task_id, harness, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_task_updated ON chat_sessions(task_id, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_harness_updated ON chat_sessions(harness, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_acp ON chat_sessions(acp_session_id);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated ON chat_sessions(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_status_updated ON chat_sessions(status, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'text',
    message_key TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'complete',
    created_at REAL,
    updated_at REAL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages(chat_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_key ON chat_messages(chat_id, message_key);

CREATE TABLE IF NOT EXISTS chat_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    json_request_id TEXT NOT NULL DEFAULT '',
    acp_session_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    subject_json TEXT NOT NULL DEFAULT '{}',
    options_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    selected_option_id TEXT NOT NULL DEFAULT '',
    resolver TEXT NOT NULL DEFAULT '',
    created_at REAL,
    resolved_at REAL
);
CREATE INDEX IF NOT EXISTS idx_chat_permissions_chat ON chat_permissions(chat_id, status, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_permissions_status ON chat_permissions(status, id DESC);

CREATE TABLE IF NOT EXISTS discovered_sessions (
    source_key TEXT PRIMARY KEY,
    origin TEXT NOT NULL DEFAULT 'native',
    harness TEXT NOT NULL,
    client_family TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    task_id INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    preview TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    project_key TEXT NOT NULL DEFAULT '',
    updated_ts REAL NOT NULL DEFAULT 0,
    msg_count INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    scanned_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_updated ON discovered_sessions(updated_ts DESC, source_key ASC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_harness ON discovered_sessions(harness, updated_ts DESC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_harness_updated ON discovered_sessions(harness, updated_ts DESC, source_key ASC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_family ON discovered_sessions(client_family, updated_ts DESC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_family_updated ON discovered_sessions(client_family, updated_ts DESC, source_key ASC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_task ON discovered_sessions(task_id, updated_ts DESC);
CREATE INDEX IF NOT EXISTS idx_discovered_sessions_task_updated ON discovered_sessions(task_id, updated_ts DESC, source_key ASC);

CREATE TABLE IF NOT EXISTS context_scan_roots (
    id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL UNIQUE,
    harness TEXT NOT NULL DEFAULT 'auto',
    label TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL,
    last_scan_at REAL,
    last_scan_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_context_scan_roots_enabled ON context_scan_roots(enabled, updated_at DESC);

CREATE TABLE IF NOT EXISTS compressed_contexts (
    source_key TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'handoff',
    backend TEXT NOT NULL DEFAULT 'api',
    model TEXT NOT NULL DEFAULT '',
    compressed_text TEXT NOT NULL DEFAULT '',
    raw_chars INTEGER NOT NULL DEFAULT 0,
    compressed_chars INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_compressed_contexts_task ON compressed_contexts(task_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS compressed_context_validations (
    source_key TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'unknown',
    score REAL NOT NULL DEFAULT 0,
    coverage_pct REAL NOT NULL DEFAULT 0,
    fact_count INTEGER NOT NULL DEFAULT 0,
    missing_count INTEGER NOT NULL DEFAULT 0,
    unexpected_count INTEGER NOT NULL DEFAULT 0,
    validation_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL DEFAULT 0
);
""" + COLLABORATION_SCHEMA

_CORE_TASK_KEYS = frozenset({
    "id", "agent", "assignee", "title", "status", "mode", "intent", "kind",
    "project", "priority", "lane", "worktree", "pid", "host", "note",
    "continued_from", "parent", "expire_reason", "result", "created_at",
    "updated_at", "beat_at", "expires_at", "granted_at", "closed_at",
    "scope", "modules", "acceptance", "client", "messages", "active_harness",
})

_AGENT_KNOWN_KEYS = frozenset({
    "harness", "label", "model", "instance", "session_key",
    "tasks", "done", "cursor", "last_seen",
})


class SQLiteStore(SQLiteChatStore):
    """Thread-safe SQLite WAL store for Agent Board tasks, runs, and events."""

    def __init__(self, state_dir: Path, *, default_project: str = "default") -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "board.db"
        self.default_project = default_project
        self._db_lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.create_function("board_client_family", 3,
                                      lambda active, declared, agent: client_family(active, declared, actor=agent),
                                      deterministic=True)
            self._init_schema()
            self._ensure_schema_objects()
            self._configure()
        except BaseException:
            self.close()
            raise

    def _configure(self) -> None:
        with self._db_lock:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA foreign_keys=ON;")
            self.conn.execute("PRAGMA busy_timeout=15000;")
            self.conn.execute("PRAGMA temp_store=MEMORY;")
            self.conn.execute("PRAGMA cache_size=-16000;")

    def _schema_version(self) -> int:
        version = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, _SCHEMA_VERSION):
            raise RuntimeError(f"Unsupported Agent Board schema version {version} (expected 0 or {_SCHEMA_VERSION})")
        return version

    def _ensure_schema_objects(self) -> None:
        with self._db_lock, self.conn:
            for prefix in ("CREATE TABLE", "CREATE INDEX"):
                for statement in _SCHEMA_SQL.split(";"):
                    if statement.strip().upper().startswith(prefix):
                        self.conn.execute(statement)

    def _init_schema(self) -> None:
        with self._db_lock:
            if self._schema_version() == _SCHEMA_VERSION:
                return
            self.conn.execute("BEGIN IMMEDIATE")
            with self.conn:
                # 等待写锁期间，另一个进程可能已经完成迁移。
                if self._schema_version() == _SCHEMA_VERSION:
                    return
                # sqlite3.executescript 会先提交当前事务，不能用于原子迁移。
                start = 0
                for end, char in enumerate(_SCHEMA_SQL, 1):
                    if char == ";":
                        statement = _SCHEMA_SQL[start:end]
                        if sqlite3.complete_statement(statement):
                            self.conn.execute(statement)
                            start = end
                if _SCHEMA_SQL[start:].strip():
                    raise sqlite3.OperationalError("Incomplete Agent Board schema SQL")
                self.conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def close(self) -> None:
        with self._db_lock:
            try:
                self.conn.close()
            except Exception:
                pass

    # -------------------------------------------------------- Meta / Migration
    def _get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def _set_meta(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def get_auth_record(self) -> dict:
        """Read the console-auth record stored inside board.db (never plaintext)."""
        with self._db_lock:
            raw = self._get_meta("auth_credentials", "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def save_auth_record(self, record: dict) -> None:
        payload = json.dumps(record or {}, ensure_ascii=False, separators=(",", ":"))
        with self._db_lock:
            with self.conn:
                self._set_meta("auth_credentials", payload)

    def migrate_from_json_if_needed(self, json_path: Path) -> bool:
        """One-time lossless migration from legacy board.json into SQLite."""
        if not json_path.exists():
            return False
        with self._db_lock:
            if self._get_meta("migrated_from_json_at"):
                return False
            cnt = self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if cnt > 0:
                return False
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                return False
            if not isinstance(data, dict):
                return False
            state = {
                "next_task": int(data.get("next_task") or 1),
                "next_msg": int(data.get("next_msg") or 1),
                "agents": data.get("agents") if isinstance(data.get("agents"), dict) else {},
                "tasks": data.get("tasks") if isinstance(data.get("tasks"), list) else [],
            }
            self.sync_state(state, revision=1, record_migration=True)
            return True

    # -------------------------------------------------------- Task Mapping
    def _task_to_row(self, t: dict) -> tuple:
        scope = t.get("scope") or []
        msgs = t.get("messages") or []
        client = t.get("client") or {}
        harness = str(client.get("harness") or t.get("harness") or "")
        active_harness = str(t.get("active_harness") or harness or "")
        extra = {k: v for k, v in t.items() if k not in _CORE_TASK_KEYS}
        last_msg = ""
        if msgs:
            last_msg = str((msgs[-1] or {}).get("text") or "")[:160]
        return (
            int(t["id"]),
            str(t.get("agent") or ""),
            str(t.get("assignee") or ""),
            str(t.get("title") or ""),
            str(t.get("status") or "active"),
            str(t.get("mode") or "advisory"),
            str(t.get("intent") or "edit"),
            str(t.get("kind") or "dev"),
            str(t.get("project") or self.default_project),
            int(t.get("priority") or 5),
            harness,
            active_harness,
            str(t.get("lane") or ""),
            str(t.get("worktree") or ""),
            int(t["pid"]) if t.get("pid") not in (None, "") else None,
            str(t.get("host") or ""),
            str(t.get("note") or ""),
            int(t["continued_from"]) if t.get("continued_from") not in (None, "") else None,
            int(t["parent"]) if t.get("parent") not in (None, "") else None,
            str(t.get("expire_reason") or ""),
            str(t.get("result") or ""),
            t.get("created_at"),
            t.get("updated_at"),
            t.get("beat_at"),
            t.get("expires_at"),
            t.get("granted_at"),
            t.get("closed_at"),
            _json_dumps(scope),
            "\n".join(str(x) for x in scope[:200]),
            _json_dumps(t.get("modules") or []),
            _json_dumps(t.get("acceptance") or []),
            _json_dumps(client),
            _json_dumps(extra),
            len(msgs),
            last_msg,
        )

    @staticmethod
    def _row_to_task(row: sqlite3.Row, messages: list[dict] | None = None) -> dict:
        extra = _json_loads(row["extra_json"], {})
        task: dict[str, Any] = dict(extra)
        task.update({
            "id": row["id"],
            "agent": row["agent"],
            "assignee": row["assignee"],
            "title": row["title"],
            "status": row["status"],
            "mode": row["mode"],
            "intent": row["intent"],
            "kind": row["kind"],
            "project": row["project"],
            "priority": row["priority"],
            "harness": row["harness"],
            "active_harness": row["active_harness"] or row["harness"],
            "lane": row["lane"],
            "worktree": row["worktree"],
            "pid": row["pid"],
            "host": row["host"],
            "note": row["note"],
            "continued_from": row["continued_from"],
            "parent": row["parent_id"],
            "expire_reason": row["expire_reason"],
            "result": row["result"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "beat_at": row["beat_at"],
            "expires_at": row["expires_at"],
            "granted_at": row["granted_at"],
            "closed_at": row["closed_at"],
            "scope": _json_loads(row["scope_json"], []),
            "modules": _json_loads(row["modules_json"], []),
            "acceptance": _json_loads(row["acceptance_json"], []),
            "client": _json_loads(row["client_json"], {}),
            "messages": messages if messages is not None else [],
        })
        return task

    def load_working_state(self, keep_closed: int = 400) -> dict:
        """Load active/waiting tasks + recent closed tasks + agents for Board in-memory ops."""
        with self._db_lock:
            next_task = int(self._get_meta("next_task", "1") or 1)
            next_msg = int(self._get_meta("next_msg", "1") or 1)
            revision = int(self._get_meta("revision", "1") or 1)

            agents: dict[str, dict] = {}
            for row in self.conn.execute("SELECT * FROM agents"):
                meta = _json_loads(row["meta_json"], {})
                rec = dict(meta)
                rec.update({
                    "harness": row["harness"] or "",
                    "label": row["label"] or "",
                    "model": row["model"] or "",
                    "instance": row["instance"] or "",
                    "session_key": row["session_key"] or "",
                    "tasks": int(row["tasks_count"] or 0),
                    "done": int(row["done_count"] or 0),
                    "cursor": int(row["cursor_msg_id"] or 0),
                    "last_seen": row["last_seen"],
                })
                agents[row["name"]] = rec

            live_rows = self.conn.execute(
                "SELECT * FROM tasks WHERE status IN ('active', 'waiting') ORDER BY id ASC"
            ).fetchall()
            closed_rows = self.conn.execute(
                "SELECT * FROM (SELECT * FROM tasks WHERE status NOT IN ('active', 'waiting') "
                "ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (int(keep_closed),),
            ).fetchall()
            rows = live_rows + closed_rows
            ids = [int(r["id"]) for r in rows]
            msg_map: dict[int, list[dict]] = {tid: [] for tid in ids}
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for mrow in self.conn.execute(
                    f"SELECT * FROM messages WHERE task_id IN ({placeholders}) ORDER BY id ASC",
                    ids,
                ):
                    meta = _json_loads(mrow["meta_json"], {})
                    msg = dict(meta)
                    msg.update({
                        "id": mrow["id"],
                        "at": _iso(mrow["created_at"]),
                        "from": mrow["sender"],
                        "to": mrow["recipient"],
                        "text": mrow["text"],
                        "ts": mrow["created_at"],
                    })
                    msg_map.setdefault(int(mrow["task_id"]), []).append(msg)

            tasks = [self._row_to_task(r, msg_map.get(int(r["id"]), [])) for r in rows]
            tasks.sort(key=lambda t: t["id"])
            return {
                "version": 1,
                "next_task": next_task,
                "next_msg": next_msg,
                "_revision": revision,
                "agents": agents,
                "tasks": tasks,
            }

    def sync_state(self, state: dict, revision: int, record_migration: bool = False) -> None:
        """Persist working state atomically without deleting older archived tasks."""
        with self._db_lock:
            with self.conn:
                self._set_meta("next_task", int(state.get("next_task") or 1))
                self._set_meta("next_msg", int(state.get("next_msg") or 1))
                self._set_meta("revision", int(revision))
                if record_migration:
                    self._set_meta("migrated_from_json_at", str(time.time()))

                agent_rows = []
                for name, rec in (state.get("agents") or {}).items():
                    if not isinstance(rec, dict):
                        continue
                    meta = {k: v for k, v in rec.items() if k not in _AGENT_KNOWN_KEYS}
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
                        _json_dumps(meta),
                    ))
                if agent_rows:
                    self.conn.executemany(
                        """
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
                        """,
                        agent_rows,
                    )

                task_rows = []
                msg_rows = []
                for t in state.get("tasks") or []:
                    task_rows.append(self._task_to_row(t))
                    tid = int(t["id"])
                    for m in t.get("messages") or []:
                        if not isinstance(m, dict) or m.get("id") is None:
                            continue
                        m_meta = {k: v for k, v in m.items() if k not in ("id", "at", "from", "to", "text", "ts")}
                        msg_rows.append((
                            int(m["id"]),
                            tid,
                            str(m.get("from") or "agent"),
                            str(m.get("to") or ""),
                            str(m.get("text") or ""),
                            float(m.get("ts") or t.get("updated_at") or time.time()),
                            _json_dumps(m_meta),
                        ))

                if task_rows:
                    self.conn.executemany(
                        """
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
                        """,
                        task_rows,
                    )

                if msg_rows:
                    self.conn.executemany(
                        """
                        INSERT OR IGNORE INTO messages(
                            id, task_id, sender, recipient, text, created_at, meta_json
                        ) VALUES(?, ?, ?, ?, ?, ?, ?)
                        """,
                        msg_rows,
                    )

    # -------------------------------------------------------- Paginated Queries
    def query_tasks(
        self,
        *,
        status: str = "",
        project: str = "",
        harness: str = "",
        client: str = "",
        mode: str = "",
        q: str = "",
        sort: str = "updated_desc",
        page: int = 1,
        page_size: int = 20,
        include_closed: bool = True,
        stale_after: int = 900,
        default_project: str | None = None,
        display_path_fn: Callable[[str], str] | None = None,
    ) -> dict:
        t0 = time.perf_counter()
        now = time.time()
        page = max(1, int(page or 1))
        page_size = max(1, min(100, int(page_size or 20)))
        disp = display_path_fn or (lambda p: p)
        if default_project is None:
            default_project = self.default_project

        clauses: list[str] = []
        params: list[Any] = []

        st = (status or "").strip().lower()
        if st == "stale":
            clauses.append("status = 'active' AND (? - COALESCE(beat_at, updated_at, 0)) > ?")
            params.extend([now, stale_after])
        elif st == "exclusive":
            clauses.append("status = 'active' AND mode = 'exclusive'")
        elif st == "live":
            clauses.append("status IN ('active', 'waiting')")
        elif st == "handoff":
            clauses.append("status IN ('expired', 'abandoned', 'revoked')")
        elif st in ("active", "waiting", "done", "expired", "abandoned", "revoked"):
            clauses.append("status = ?")
            params.append(st)
        elif not include_closed:
            clauses.append("status IN ('active', 'waiting')")

        if project:
            clauses.append("project = ?")
            params.append(project.strip())

        family_sql = "board_client_family(active_harness, harness, agent)"
        if client:
            clauses.append(f"{family_sql} = ?")
            params.append(client_family(client))
        elif harness:
            hv = harness.strip()
            clauses.append("(active_harness = ? OR harness = ? OR agent = ?)")
            params.extend([hv, hv, hv])

        if mode in ("advisory", "exclusive"):
            clauses.append("mode = ?")
            params.append(mode)

        if q:
            qv = q.strip()
            like = f"%{qv}%"
            clauses.append(
                "(CAST(id AS TEXT) = ? OR title LIKE ? OR agent LIKE ? OR assignee LIKE ? "
                "OR project LIKE ? OR scope_text LIKE ? OR note LIKE ? OR last_msg LIKE ? "
                "OR active_harness LIKE ? OR harness LIKE ?)"
            )
            params.extend([qv.lstrip("#"), like, like, like, like, like, like, like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        order_map = {
            "updated_desc": "CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END ASC, COALESCE(updated_at, created_at, 0) DESC, id DESC",
            "priority_desc": "CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END ASC, priority DESC, id DESC",
            "id_desc": "id DESC",
            "expires_asc": "CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END ASC, COALESCE(expires_at, 9999999999) ASC, id DESC",
        }
        order_sql = order_map.get(sort, order_map["updated_desc"])

        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM tasks {where}", params).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()

            ids = [int(r["id"]) for r in rows]
            latest_runs: dict[int, dict] = {}
            if ids:
                ph = ",".join("?" for _ in ids)
                run_rows = self.conn.execute(
                    f"""
                    SELECT r.* FROM task_runs r
                    INNER JOIN (
                        SELECT task_id, MAX(id) AS max_id
                        FROM task_runs WHERE task_id IN ({ph})
                        GROUP BY task_id
                    ) latest ON r.id = latest.max_id
                    """,
                    ids,
                ).fetchall()
                for rr in run_rows:
                    latest_runs[int(rr["task_id"])] = self._row_to_run(rr, include_prompt=False)

            projects_facet = [
                r[0] for r in self.conn.execute(
                    "SELECT DISTINCT project FROM tasks WHERE project != '' ORDER BY project ASC"
                )
            ]
            harnesses_facet = [
                r[0] for r in self.conn.execute(
                    "SELECT DISTINCT active_harness FROM tasks WHERE active_harness != '' ORDER BY active_harness ASC"
                )
            ]
            clients_facet = [r[0] for r in self.conn.execute(
                f"SELECT DISTINCT {family_sql} AS family FROM tasks ORDER BY family"
            )]
            counts_row = self.conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS active,
                    SUM(CASE WHEN status = 'waiting' THEN 1 ELSE 0 END) AS waiting,
                    SUM(CASE WHEN status = 'active' AND mode = 'exclusive' THEN 1 ELSE 0 END) AS locked,
                    SUM(CASE WHEN status IN ('expired','abandoned','revoked') THEN 1 ELSE 0 END) AS handoff,
                    SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done
                FROM tasks
                """
            ).fetchone()

        items = []
        for r in rows:
            scope = _json_loads(r["scope_json"], [])
            client = _json_loads(r["client_json"], {})
            extra = _json_loads(r["extra_json"], {})
            expires = float(r["expires_at"] or 0)
            beat = float(r["beat_at"] or r["updated_at"] or 0)
            st_val = r["status"]
            items.append({
                "id": r["id"],
                "agent": r["agent"],
                "assignee": r["assignee"],
                "title": r["title"],
                "status": st_val,
                "intent": r["intent"],
                "kind": r["kind"],
                "lane": r["lane"],
                "worktree": r["worktree"],
                "modules": _json_loads(r["modules_json"], []),
                "project": r["project"] or default_project,
                "scope": [disp(p)[:120] for p in scope[:8]],
                "scopeCount": len(scope),
                "note": r["note"],
                "acceptance": _json_loads(r["acceptance_json"], []),
                "parent": r["parent_id"],
                "createdAt": _iso(r["created_at"]),
                "updatedAt": _iso(r["updated_at"]),
                "expiresAt": _iso(expires),
                "closedAt": _iso(r["closed_at"]),
                "ageMin": _mins(now - float(r["created_at"] or now)),
                "remainingMin": _mins(expires - now) if st_val == "active" else 0,
                "stale": bool(st_val == "active" and now - beat > stale_after),
                "msgs": int(r["msg_count"] or 0),
                "lastMsg": (r["last_msg"] or "")[:120],
                "client": {
                    "label": client.get("label", ""),
                    "model": client.get("model", ""),
                    "harness": client.get("harness", "") or r["harness"],
                },
                "activeHarness": r["active_harness"] or r["harness"] or client.get("harness", ""),
                "clientFamily": client_family(r["active_harness"], r["harness"], actor=r["agent"]),
                "beatAt": _iso(beat),
                "host": r["host"],
                "mode": r["mode"],
                "priority": int(r["priority"] or 5),
                "pid": r["pid"],
                "grantedAt": _iso(r["granted_at"]),
                "expireReason": r["expire_reason"],
                "continuedFrom": r["continued_from"],
                "latestRun": latest_runs.get(int(r["id"])),
                "suppressedBy": extra.get("suppressedBy") or [],
            })

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": True,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "items": items,
            "facets": {
                "projects": projects_facet,
                "harnesses": harnesses_facet,
                "clients": clients_facet,
            },
            "counts": {
                "total": int(counts_row["total"] or 0),
                "active": int(counts_row["active"] or 0),
                "waiting": int(counts_row["waiting"] or 0),
                "locked": int(counts_row["locked"] or 0),
                "handoff": int(counts_row["handoff"] or 0),
                "done": int(counts_row["done"] or 0),
            },
            "queryMs": elapsed_ms,
        }

    def get_task(self, task_id: int) -> dict | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            return self._row_to_task(row, []) if row else None

    def get_task_full(self, task_id: int) -> tuple[dict | None, list[dict], list[dict]]:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
            if not row:
                return None, [], []
            msgs = []
            for mrow in self.conn.execute(
                "SELECT * FROM messages WHERE task_id = ? ORDER BY id ASC", (int(task_id),)
            ):
                meta = _json_loads(mrow["meta_json"], {})
                m = dict(meta)
                m.update({
                    "id": mrow["id"],
                    "at": _iso(mrow["created_at"]),
                    "from": mrow["sender"],
                    "to": mrow["recipient"],
                    "text": mrow["text"],
                    "ts": mrow["created_at"],
                })
                msgs.append(m)
            runs = [
                self._row_to_run(r, include_prompt=True)
                for r in self.conn.execute(
                    "SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 25",
                    (int(task_id),),
                )
            ]
            return self._row_to_task(row, msgs), msgs, runs

    # -------------------------------------------------------- Runs
    @staticmethod
    def _row_to_run(row: sqlite3.Row, include_prompt: bool = False) -> dict:
        out = {
            "id": row["id"],
            "taskId": row["task_id"],
            "harness": row["harness"],
            "model": row["model"],
            "agent": row["agent_name"],
            "execMode": row["exec_mode"],
            "status": row["status"],
            "cmdPreview": row["cmd_preview"],
            "cwd": row["cwd"],
            "pid": row["pid"],
            "exitCode": row["exit_code"],
            "startedAt": _iso(row["started_at"]),
            "finishedAt": _iso(row["finished_at"]),
            "durationMs": int(row["duration_ms"] or 0),
            "logPath": row["log_path"],
            "outputTail": row["output_tail"],
            "error": row["error_text"],
            "switchedFromRunId": row["switched_from_run_id"],
            "switchedFromHarness": row["switched_from_harness"],
            "createdAt": _iso(row["created_at"]),
        }
        if include_prompt:
            out["prompt"] = row["prompt"]
        return out

    def create_run(
        self,
        *,
        task_id: int,
        harness: str,
        model: str = "",
        agent_name: str = "",
        exec_mode: str = "exec",
        status: str = "queued",
        prompt: str = "",
        cmd_preview: str = "",
        cwd: str = "",
        log_path: str = "",
        switched_from_run_id: int | None = None,
        switched_from_harness: str = "",
    ) -> dict:
        now = time.time()
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO task_runs(
                        task_id, harness, model, agent_name, exec_mode, status,
                        prompt, cmd_preview, cwd, started_at, log_path,
                        switched_from_run_id, switched_from_harness, created_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(task_id), str(harness), str(model), str(agent_name),
                        str(exec_mode), str(status), str(prompt), str(cmd_preview),
                        str(cwd), now, str(log_path),
                        switched_from_run_id, str(switched_from_harness or ""), now,
                    ),
                )
                run_id = int(cur.lastrowid)
                row = self.conn.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone()
                return self._row_to_run(row, include_prompt=True)

    def update_run(self, run_id: int, **fields: Any) -> dict | None:
        col_map = {
            "status": "status",
            "pid": "pid",
            "exit_code": "exit_code",
            "started_at": "started_at",
            "finished_at": "finished_at",
            "duration_ms": "duration_ms",
            "log_path": "log_path",
            "output_tail": "output_tail",
            "error_text": "error_text",
            "cmd_preview": "cmd_preview",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            col = col_map.get(k)
            if col:
                sets.append(f"{col} = ?")
                vals.append(v)
        if not sets:
            return self.get_run(run_id)
        vals.append(int(run_id))
        with self._db_lock:
            with self.conn:
                self.conn.execute(f"UPDATE task_runs SET {', '.join(sets)} WHERE id = ?", vals)
            row = self.conn.execute("SELECT * FROM task_runs WHERE id = ?", (int(run_id),)).fetchone()
            return self._row_to_run(row, include_prompt=True) if row else None

    def get_run(self, run_id: int) -> dict | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM task_runs WHERE id = ?", (int(run_id),)).fetchone()
            return self._row_to_run(row, include_prompt=True) if row else None

    def active_runs(self) -> list[dict]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM task_runs WHERE status IN ('queued', 'running') ORDER BY id DESC"
            ).fetchall()
            return [self._row_to_run(r, include_prompt=False) for r in rows]

    def query_runs(
        self,
        *,
        task_id: int | None = None,
        harness: str = "", status: str = "", project: str = "",
        page: int = 1, page_size: int = 20,
    ) -> dict:
        page = max(1, int(page or 1))
        page_size = max(1, min(100, int(page_size or 20)))
        clauses: list[str] = []
        params: list[Any] = []
        if task_id not in (None, ""):
            clauses.append("task_id = ?")
            params.append(int(task_id))
        if harness:
            clauses.append("harness = ?")
            params.append(harness.strip())
        if status:
            clauses.append("status = ?")
            params.append(status.strip())
        if project:
            clauses.append("task_id IN (SELECT id FROM tasks WHERE project = ?)")
            params.append(str(project).strip())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM task_runs {where}", params).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM task_runs {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            items = [self._row_to_run(r, include_prompt=False) for r in rows]
        return {"ok": True, "total": total, "page": page, "pageSize": page_size, "pages": pages, "items": items}

    def mark_orphaned_runs_interrupted(self, pid_alive_fn: Callable[[Any], bool]) -> int:
        now = time.time()
        changed = 0
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT id, pid, started_at FROM task_runs WHERE status IN ('queued', 'running')"
            ).fetchall()
            with self.conn:
                for r in rows:
                    pid = r["pid"]
                    if pid and pid_alive_fn(pid):
                        continue
                    dur = int(max(0.0, now - float(r["started_at"] or now)) * 1000)
                    self.conn.execute(
                        "UPDATE task_runs SET status = 'interrupted', finished_at = ?, duration_ms = ?, "
                        "error_text = 'gateway restarted while run was active' WHERE id = ?",
                        (now, dur, int(r["id"])),
                    )
                    changed += 1
        return changed

    # -------------------------------------------------------- Projects ----
    @staticmethod
    def _row_to_project(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "key": row["key"],
            "label": row["label"],
            "rootPath": row["root_path"],
            "status": row["status"],
            "createdBy": row["created_by"],
            "createdAt": _iso(row["created_at"]),
            "updatedAt": _iso(row["updated_at"]),
            "lastInjectedAt": _iso(row["last_injected_at"]),
            "injection": _json_loads(row["injection_json"], {}),
            "hasToken": bool(row["token_hash"]),
            "meta": _json_loads(row["meta_json"], {}),
        }

    def upsert_project(self, key: str, label: str, root_path: str, created_by: str = "") -> dict:
        now = time.time()
        key = str(key or "").strip()[:48]
        if not key:
            raise ValueError("project key required")
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO projects(key, label, root_path, created_by, created_at, updated_at)
                    VALUES(?, ?, ?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        label = excluded.label,
                        root_path = excluded.root_path,
                        status = 'active',
                        updated_at = excluded.updated_at
                    """,
                    (key, str(label or key)[:160], str(root_path or ""), str(created_by or "")[:80], now, now),
                )
            row = self.conn.execute("SELECT * FROM projects WHERE key = ?", (key,)).fetchone()
        return self._row_to_project(row)

    def get_project(self, key: str) -> dict | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM projects WHERE key = ?", (str(key or ""),)).fetchone()
        return self._row_to_project(row)

    def list_projects(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM projects"
        if not include_archived:
            sql += " WHERE status != 'archived'"
        sql += " ORDER BY CASE WHEN key = ? THEN 0 ELSE 1 END, key"
        with self._db_lock:
            rows = self.conn.execute(sql, (self.default_project,)).fetchall()
        return [self._row_to_project(r) for r in rows]

    def query_projects(
        self,
        *,
        status: str = "",
        q: str = "",
        page: int = 1,
        page_size: int = 20,
        include_archived: bool = False,
    ) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(100, int(page_size or 20)))
        clauses: list[str] = []
        args: list[Any] = []
        st = str(status or "").strip().lower()
        if st:
            clauses.append("status = ?")
            args.append(st)
        elif not include_archived:
            clauses.append("status != 'archived'")
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append("(LOWER(key) LIKE ? OR LOWER(label) LIKE ? OR LOWER(root_path) LIKE ?)")
            args.extend([like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM projects {where}", args).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM projects {where} "
                "ORDER BY CASE WHEN key = ? THEN 0 ELSE 1 END, COALESCE(updated_at, 0) DESC, key ASC "
                "LIMIT ? OFFSET ?",
                [*args, self.default_project, page_size, offset],
            ).fetchall()
        return {
            "ok": True,
            "items": [self._row_to_project(r) for r in rows],
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def update_project_injection(self, key: str, details: dict, token_hash: str = "") -> dict | None:
        now = time.time()
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE projects SET last_injected_at = ?, updated_at = ?, injection_json = ?, token_hash = ?
                    WHERE key = ?
                    """,
                    (now, now, _json_dumps(details or {}), str(token_hash or ""), str(key or "")),
                )
            row = self.conn.execute("SELECT * FROM projects WHERE key = ?", (str(key or ""),)).fetchone()
        return self._row_to_project(row)

    def validate_project_token(self, key: str, token: str) -> bool:
        key = str(key or "").strip()
        token = str(token or "").strip()
        if not key or not token:
            return False
        with self._db_lock:
            row = self.conn.execute("SELECT token_hash, status FROM projects WHERE key = ?", (key,)).fetchone()
        if not row or row["status"] == "archived" or not row["token_hash"]:
            return False
        digest = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
        return hmac.compare_digest(digest, str(row["token_hash"]))

    def task_project(self, task_id) -> str:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return ""
        with self._db_lock:
            row = self.conn.execute("SELECT project FROM tasks WHERE id = ?", (tid,)).fetchone()
        return str(row["project"]) if row else ""

    # ---------------------------------------------------------- Skills ----
    @staticmethod
    def _row_to_skill(row: sqlite3.Row | None, include_content: bool = False) -> dict | None:
        if row is None:
            return None
        out = {
            "id": row["id"],
            "harness": row["harness"],
            "clientLabel": row["client_label"],
            "name": row["name"],
            "description": row["description"],
            "sourcePath": row["source_path"],
            "origin": row["origin"],
            "projectKey": row["project_key"],
            "sizeBytes": int(row["size_bytes"] or 0),
            "sha256": row["sha256"],
            "available": bool(row["available"]),
            "shared": bool(row["shared"]),
            "sharedAt": _iso(row["shared_at"]),
            "sharedBy": row["shared_by"],
            "firstSeen": _iso(row["first_seen"]),
            "lastSeen": _iso(row["last_seen"]),
            "meta": _json_loads(row["meta_json"], {}),
        }
        if include_content:
            out["content"] = row["content_text"] if row["shared"] else ""
        return out

    def upsert_skill(self, item: dict) -> dict:
        now = time.time()
        sid = str(item.get("id") or "")[:40]
        if not sid:
            raise ValueError("skill id required")
        meta_json = _json_dumps({"mtimeNs": int(item.get("mtimeNs") or 0)}) if item.get("mtimeNs") else "{}"
        values = (
            sid,
            str(item.get("harness") or "shared")[:60],
            str(item.get("clientLabel") or "")[:120],
            str(item.get("name") or sid)[:160],
            str(item.get("description") or "")[:700],
            str(item.get("sourcePath") or "")[:700],
            str(item.get("origin") or "user")[:20],
            str(item.get("projectKey") or "")[:60],
            int(item.get("sizeBytes") or 0),
            str(item.get("sha256") or "")[:80],
            now,
            now,
            meta_json,
        )
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO skill_catalog(
                        id, harness, client_label, name, description, source_path, origin,
                        project_key, size_bytes, sha256, first_seen, last_seen, meta_json
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        harness = excluded.harness,
                        client_label = excluded.client_label,
                        name = excluded.name,
                        description = excluded.description,
                        source_path = excluded.source_path,
                        origin = excluded.origin,
                        project_key = excluded.project_key,
                        size_bytes = excluded.size_bytes,
                        sha256 = excluded.sha256,
                        available = 1,
                        last_seen = excluded.last_seen,
                        meta_json = excluded.meta_json
                    """,
                    values,
                )
            row = self.conn.execute("SELECT * FROM skill_catalog WHERE id = ?", (sid,)).fetchone()
        return self._row_to_skill(row)

    def list_skill_fingerprints(self) -> dict[str, dict]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT id, harness, client_label, origin, project_key, source_path, size_bytes, available, meta_json FROM skill_catalog"
            ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            meta = _json_loads(r["meta_json"], {})
            out[r["id"]] = {
                "harness": r["harness"],
                "clientLabel": r["client_label"],
                "origin": r["origin"],
                "projectKey": r["project_key"],
                "sourcePath": r["source_path"],
                "sizeBytes": int(r["size_bytes"] or 0),
                "available": bool(r["available"]),
                "mtimeNs": int(meta.get("mtimeNs") or 0),
            }
        return out

    def bulk_upsert_skills(self, items: list[dict]) -> int:
        if not items:
            return 0
        now = time.time()
        rows_data = []
        for item in items:
            sid = str(item.get("id") or "")[:40]
            if not sid:
                continue
            meta_json = _json_dumps({"mtimeNs": int(item.get("mtimeNs") or 0)}) if item.get("mtimeNs") else "{}"
            rows_data.append((
                sid,
                str(item.get("harness") or "shared")[:60],
                str(item.get("clientLabel") or "")[:120],
                str(item.get("name") or sid)[:160],
                str(item.get("description") or "")[:700],
                str(item.get("sourcePath") or "")[:700],
                str(item.get("origin") or "user")[:20],
                str(item.get("projectKey") or "")[:60],
                int(item.get("sizeBytes") or 0),
                str(item.get("sha256") or "")[:80],
                now,
                now,
                meta_json,
            ))
        if not rows_data:
            return 0
        with self._db_lock:
            with self.conn:
                self.conn.executemany(
                    """
                    INSERT INTO skill_catalog(
                        id, harness, client_label, name, description, source_path, origin,
                        project_key, size_bytes, sha256, first_seen, last_seen, meta_json
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        harness = excluded.harness,
                        client_label = excluded.client_label,
                        name = excluded.name,
                        description = excluded.description,
                        source_path = excluded.source_path,
                        origin = excluded.origin,
                        project_key = excluded.project_key,
                        size_bytes = excluded.size_bytes,
                        sha256 = excluded.sha256,
                        available = 1,
                        last_seen = excluded.last_seen,
                        meta_json = excluded.meta_json
                    """,
                    rows_data,
                )
        return len(rows_data)

    def get_skill(self, skill_id: str, include_content: bool = True) -> dict | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM skill_catalog WHERE id = ?", (str(skill_id or ""),)).fetchone()
        return self._row_to_skill(row, include_content=include_content)

    def list_skills(self, shared=None, include_content: bool = False) -> list[dict]:
        sql = "SELECT * FROM skill_catalog"
        args = []
        if shared is not None:
            sql += " WHERE shared = ?"
            args.append(1 if shared else 0)
        sql += " ORDER BY shared DESC, available DESC, harness, client_label, name"
        with self._db_lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [self._row_to_skill(r, include_content=include_content) for r in rows]

    def query_skills(
        self,
        *,
        shared=None,
        harness: str = "",
        project_key: str = "",
        origin: str = "",
        root_path: str = "",
        q: str = "",
        page: int = 1,
        page_size: int = 50,
        include_content: bool = False,
        available_only: bool = True,
    ) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(200, int(page_size or 50)))
        clauses: list[str] = []
        args: list[Any] = []
        if available_only:
            clauses.append("(available = 1 OR shared = 1)")
        if shared is not None:
            clauses.append("shared = ?")
            args.append(1 if shared else 0)
        if harness:
            clauses.append("harness = ?")
            args.append(str(harness).strip())
        if project_key:
            clauses.append("project_key = ?")
            args.append(str(project_key).strip())
        if origin:
            clauses.append("origin = ?")
            args.append(str(origin).strip())
        if root_path:
            root_norm = str(root_path).strip().replace("\\", "/").rstrip("/").lower()
            if root_norm:
                clauses.append("(LOWER(REPLACE(source_path, '\\', '/')) = ? OR LOWER(REPLACE(source_path, '\\', '/')) LIKE ?)")
                args.extend([root_norm + "/skill.md", root_norm + "/%"])
        q_norm = str(q or "").strip().lower()
        if q_norm:
            tokens = [tok for tok in q_norm.split() if tok][:5]
            for tok in tokens:
                like = f"%{tok}%"
                clauses.append(
                    "(LOWER(name) LIKE ? OR LOWER(client_label) LIKE ? OR LOWER(harness) LIKE ? "
                    "OR LOWER(source_path) LIKE ? OR LOWER(description) LIKE ? OR LOWER(project_key) LIKE ?)"
                )
                args.extend([like, like, like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM skill_catalog {where}", args).fetchone()[0])
            agg = self.conn.execute(
                "SELECT COUNT(*) AS total_all, "
                "COALESCE(SUM(CASE WHEN shared = 1 THEN 1 ELSE 0 END), 0) AS shared_cnt, "
                "COALESCE(SUM(CASE WHEN shared = 0 AND available = 1 THEN 1 ELSE 0 END), 0) AS local_cnt "
                "FROM skill_catalog WHERE available = 1 OR shared = 1"
            ).fetchone()
            total_all = int(agg["total_all"] or 0) if agg else 0
            shared_count = int(agg["shared_cnt"] or 0) if agg else 0
            local_count = int(agg["local_cnt"] or 0) if agg else 0
            facet_rows = self.conn.execute(
                "SELECT harness, MAX(client_label) AS client_label, COUNT(*) AS total, "
                "COALESCE(SUM(CASE WHEN shared = 1 THEN 1 ELSE 0 END), 0) AS shared "
                "FROM skill_catalog WHERE available = 1 OR shared = 1 "
                "GROUP BY harness ORDER BY total DESC, harness ASC"
            ).fetchall()
            origin_rows = self.conn.execute(
                "SELECT origin, COUNT(*) AS total FROM skill_catalog WHERE available = 1 OR shared = 1 GROUP BY origin"
            ).fetchall()
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM skill_catalog {where} "
                "ORDER BY shared DESC, available DESC, harness, client_label, name LIMIT ? OFFSET ?",
                [*args, page_size, offset],
            ).fetchall()
        harness_facets = [
            {
                "harness": r["harness"],
                "clientLabel": r["client_label"] or r["harness"],
                "total": int(r["total"] or 0),
                "shared": int(r["shared"] or 0),
            }
            for r in facet_rows
        ]
        origin_facets = {str(r["origin"]): int(r["total"] or 0) for r in origin_rows}
        return {
            "ok": True,
            "items": [self._row_to_skill(r, include_content=include_content) for r in rows],
            "total": total,
            "sharedCount": shared_count,
            "totalAll": total_all,
            "localCount": local_count,
            "harnessFacets": harness_facets,
            "originFacets": origin_facets,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def set_skill_shared(self, skill_id: str, shared: bool, content: str = "", actor: str = "") -> dict | None:
        now = time.time()
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE skill_catalog SET shared = ?, shared_at = ?, shared_by = ?, content_text = ?
                    WHERE id = ?
                    """,
                    (1 if shared else 0, now if shared else None, str(actor or "")[:80],
                     str(content or "") if shared else "", str(skill_id or "")),
                )
            row = self.conn.execute("SELECT * FROM skill_catalog WHERE id = ?", (str(skill_id or ""),)).fetchone()
        return self._row_to_skill(row, include_content=True)

    def set_skills_shared_bulk(self, entries: list[tuple[str, bool, str]], actor: str = "") -> int:
        if not entries:
            return 0
        now = time.time()
        actor_clean = str(actor or "")[:80]
        params = [
            (1 if sh else 0, now if sh else None, actor_clean, str(content or "") if sh else "", str(sid or ""))
            for sid, sh, content in entries
        ]
        with self._db_lock:
            with self.conn:
                cur = self.conn.executemany(
                    "UPDATE skill_catalog SET shared = ?, shared_at = ?, shared_by = ?, content_text = ? WHERE id = ?",
                    params,
                )
        return int(cur.rowcount or 0)

    def mark_missing_skills(self, seen_ids) -> int:
        ids = {str(x) for x in (seen_ids or []) if str(x)}
        if not ids:
            return 0
        changed = 0
        with self._db_lock:
            rows = self.conn.execute("SELECT id FROM skill_catalog WHERE available = 1").fetchall()
            missing = [(r["id"],) for r in rows if r["id"] not in ids]
            if missing:
                with self.conn:
                    cur = self.conn.executemany("UPDATE skill_catalog SET available = 0 WHERE id = ?", missing)
                    changed = int(cur.rowcount or 0)
        return changed

    @staticmethod
    def _row_to_skill_root(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "rootPath": row["root_path"],
            "harness": row["harness"],
            "clientLabel": row["client_label"],
            "createdBy": row["created_by"],
            "createdAt": _iso(row["created_at"]),
            "updatedAt": _iso(row["updated_at"]),
            "meta": _json_loads(row["meta_json"], {}),
        }

    def list_custom_skill_roots(self) -> list[dict]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM skill_roots ORDER BY updated_at DESC, client_label ASC"
            ).fetchall()
        return [self._row_to_skill_root(r) for r in rows]

    def upsert_custom_skill_root(
        self,
        root_path: str,
        harness: str = "custom",
        client_label: str = "",
        created_by: str = "",
    ) -> dict:
        now = time.time()
        raw = str(root_path or "").strip()
        norm_lower = raw.replace("\\", "/").rstrip("/").lower()
        rid = hashlib.sha1(norm_lower.encode("utf-8", "replace")).hexdigest()[:16]
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO skill_roots(id, root_path, harness, client_label, created_by, created_at, updated_at, meta_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, '{}')
                    ON CONFLICT(root_path) DO UPDATE SET
                        harness = excluded.harness,
                        client_label = excluded.client_label,
                        updated_at = excluded.updated_at
                    """,
                    (
                        rid,
                        raw[:700],
                        str(harness or "custom")[:60],
                        str(client_label or "")[:120],
                        str(created_by or "")[:80],
                        now,
                        now,
                    ),
                )
            row = self.conn.execute("SELECT * FROM skill_roots WHERE root_path = ?", (raw[:700],)).fetchone()
        return self._row_to_skill_root(row)

    def delete_custom_skill_root(self, root_id_or_path: str) -> dict | None:
        key = str(root_id_or_path or "").strip()
        if not key:
            return None
        norm = key.replace("\\", "/").rstrip("/").lower()
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM skill_roots WHERE id = ? OR LOWER(REPLACE(root_path, '\\', '/')) = ?",
                (key, norm),
            ).fetchone()
            if not row:
                return None
            out = self._row_to_skill_root(row)
            root_norm = str(row["root_path"] or "").replace("\\", "/").rstrip("/").lower()
            with self.conn:
                self.conn.execute("DELETE FROM skill_roots WHERE id = ?", (row["id"],))
                if root_norm:
                    exact = root_norm + "/skill.md"
                    prefix = root_norm + "/%"
                    self.conn.execute(
                        "DELETE FROM skill_catalog WHERE origin = 'custom' AND shared = 0 "
                        "AND (LOWER(REPLACE(source_path, '\\', '/')) = ? OR LOWER(REPLACE(source_path, '\\', '/')) LIKE ?)",
                        (exact, prefix),
                    )
                    self.conn.execute(
                        "UPDATE skill_catalog SET available = 0 WHERE origin = 'custom' AND shared = 1 "
                        "AND (LOWER(REPLACE(source_path, '\\', '/')) = ? OR LOWER(REPLACE(source_path, '\\', '/')) LIKE ?)",
                        (exact, prefix),
                    )
        return out

    # ------------------------------------------------------- MCP errors ----
    @staticmethod
    def _row_to_mcp_error(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "signature": row["signature"],
            "harness": row["harness"],
            "projectKey": row["project_key"],
            "server": row["server_name"],
            "error": row["error_text"],
            "context": row["context_text"],
            "solution": row["solution_text"],
            "shared": bool(row["shared"]),
            "occurrences": int(row["occurrences"] or 1),
            "firstSeen": _iso(row["first_seen"]),
            "lastSeen": _iso(row["last_seen"]),
            "reportedBy": row["reported_by"],
            "sharedAt": _iso(row["shared_at"]),
            "sharedBy": row["shared_by"],
            "meta": _json_loads(row["meta_json"], {}),
        }

    def report_mcp_error(self, item: dict) -> dict:
        now = time.time()
        server = str(item.get("server") or "")[:160]
        error = str(item.get("error") or "")[:4000]
        harness = str(item.get("harness") or "unknown")[:60]
        signature = hashlib.sha256((server.lower() + "\n" + error.lower()[:600]).encode("utf-8", "replace")).hexdigest()[:32]
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM mcp_errors WHERE signature = ? AND harness = ? AND server_name = ?",
                (signature, harness, server),
            ).fetchone()
            with self.conn:
                if row:
                    solution = str(item.get("solution") or "")
                    context = str(item.get("context") or "")
                    project_key = str(item.get("projectKey") or "")
                    self.conn.execute(
                        """
                        UPDATE mcp_errors SET occurrences = occurrences + 1, last_seen = ?,
                            error_text = ?, context_text = CASE WHEN ? != '' THEN ? ELSE context_text END,
                            solution_text = CASE WHEN ? != '' THEN ? ELSE solution_text END,
                            project_key = CASE WHEN ? != '' THEN ? ELSE project_key END,
                            shared = CASE WHEN ? THEN 1 ELSE shared END
                        WHERE id = ?
                        """,
                        (now, error, context, context, solution, solution,
                         project_key, project_key, 1 if item.get("shared") else 0, row["id"]),
                    )
                    mid = row["id"]
                else:
                    cur = self.conn.execute(
                        """
                        INSERT INTO mcp_errors(
                            signature, harness, project_key, server_name, error_text, context_text,
                            solution_text, shared, occurrences, first_seen, last_seen, reported_by, shared_at, shared_by
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                        """,
                        (signature, harness, str(item.get("projectKey") or "")[:60], server,
                         error, str(item.get("context") or "")[:2000], str(item.get("solution") or "")[:4000],
                         1 if item.get("shared") else 0, now, now, str(item.get("reportedBy") or "")[:80],
                         now if item.get("shared") else None, str(item.get("reportedBy") or "")[:80]),
                    )
                    mid = int(cur.lastrowid)
            out = self.conn.execute("SELECT * FROM mcp_errors WHERE id = ?", (mid,)).fetchone()
        return self._row_to_mcp_error(out)

    def list_mcp_errors(self, shared=None) -> list[dict]:
        sql = "SELECT * FROM mcp_errors"
        args = []
        if shared is not None:
            sql += " WHERE shared = ?"
            args.append(1 if shared else 0)
        sql += " ORDER BY shared DESC, last_seen DESC LIMIT 500"
        with self._db_lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [self._row_to_mcp_error(r) for r in rows]

    def query_mcp_errors(
        self,
        *,
        shared=None,
        harness: str = "",
        project_key: str = "",
        q: str = "",
        page: int = 1,
        page_size: int = 30,
    ) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(100, int(page_size or 30)))
        clauses: list[str] = []
        args: list[Any] = []
        if shared is not None:
            clauses.append("shared = ?")
            args.append(1 if shared else 0)
        if harness:
            clauses.append("harness = ?")
            args.append(str(harness).strip())
        if project_key:
            clauses.append("project_key = ?")
            args.append(str(project_key).strip())
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append(
                "(LOWER(server_name) LIKE ? OR LOWER(error_text) LIKE ? OR LOWER(solution_text) LIKE ? "
                "OR LOWER(context_text) LIKE ? OR LOWER(harness) LIKE ?)"
            )
            args.extend([like, like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM mcp_errors {where}", args).fetchone()[0])
            shared_count = int(self.conn.execute("SELECT COUNT(*) FROM mcp_errors WHERE shared = 1").fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM mcp_errors {where} ORDER BY shared DESC, last_seen DESC, id DESC LIMIT ? OFFSET ?",
                [*args, page_size, offset],
            ).fetchall()
        return {
            "ok": True,
            "items": [self._row_to_mcp_error(r) for r in rows],
            "total": total,
            "sharedCount": shared_count,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def set_mcp_error_shared(self, error_id: int, shared: bool, solution: str = "", actor: str = "") -> dict | None:
        now = time.time()
        with self._db_lock:
            with self.conn:
                if solution:
                    self.conn.execute(
                        "UPDATE mcp_errors SET shared = ?, shared_at = ?, shared_by = ?, solution_text = ? WHERE id = ?",
                        (1 if shared else 0, now if shared else None, str(actor or "")[:80], solution[:4000], int(error_id)),
                    )
                else:
                    self.conn.execute(
                        "UPDATE mcp_errors SET shared = ?, shared_at = ?, shared_by = ? WHERE id = ?",
                        (1 if shared else 0, now if shared else None, str(actor or "")[:80], int(error_id)),
                    )
            row = self.conn.execute("SELECT * FROM mcp_errors WHERE id = ?", (int(error_id),)).fetchone()
        return self._row_to_mcp_error(row)

    # ------------------------------------------------- Discovered Sessions --
    def upsert_discovered_sessions(self, rows: list[dict], *, replace_native: bool = False) -> int:
        now = time.time()
        items = list(rows or [])
        with self._db_lock:
            with self.conn:
                if replace_native:
                    self.conn.execute("DELETE FROM discovered_sessions WHERE origin = 'native' AND source_key NOT LIKE 'custom_scan:%'")
                for r in items:
                    key = str(r.get("key") or "")[:160]
                    if not key:
                        continue
                    payload = {k: v for k, v in r.items() if not str(k).startswith("_") or k == "_nativeId"}
                    self.conn.execute(
                        """
                        INSERT INTO discovered_sessions(
                            source_key, origin, harness, client_family, source_id, task_id,
                            title, preview, cwd, project_key, updated_ts, msg_count, payload_json, scanned_at
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_key) DO UPDATE SET
                            origin = excluded.origin,
                            harness = excluded.harness,
                            client_family = excluded.client_family,
                            source_id = excluded.source_id,
                            task_id = excluded.task_id,
                            title = excluded.title,
                            preview = excluded.preview,
                            cwd = excluded.cwd,
                            project_key = excluded.project_key,
                            updated_ts = excluded.updated_ts,
                            msg_count = excluded.msg_count,
                            payload_json = excluded.payload_json,
                            scanned_at = excluded.scanned_at
                        """,
                        (
                            key,
                            str(r.get("origin") or "native")[:24],
                            str(r.get("harness") or "")[:60],
                            str(r.get("clientFamily") or "")[:60],
                            str(r.get("sourceId") or "")[:160],
                            int(r.get("taskId") or 0),
                            str(r.get("title") or "")[:300],
                            str(r.get("preview") or "")[:400],
                            str(r.get("cwd") or "")[:400],
                            str(r.get("projectKey") or "")[:80],
                            float(r.get("updatedTs") or 0.0),
                            int(r.get("messageCount") or 0),
                            _json_dumps(payload),
                            now,
                        ),
                    )
        return len(items)

    def query_discovered_sessions(
        self,
        *,
        harness: str = "",
        client_family_val: str = "",
        task_id: int | None = None,
        q: str = "",
        page: int = 1,
        page_size: int = 60,
    ) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(120, int(page_size or 60)))
        clauses: list[str] = []
        args: list[Any] = []
        if harness:
            clauses.append("harness = ?")
            args.append(str(harness).strip())
        if client_family_val:
            clauses.append("client_family = ?")
            args.append(str(client_family_val).strip())
        if task_id not in (None, ""):
            clauses.append("task_id = ?")
            args.append(int(task_id))
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(preview) LIKE ? OR LOWER(harness) LIKE ? "
                "OR LOWER(cwd) LIKE ? OR LOWER(source_id) LIKE ?)"
            )
            args.extend([like, like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM discovered_sessions {where}", args).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT payload_json FROM discovered_sessions {where} ORDER BY updated_ts DESC, source_key ASC LIMIT ? OFFSET ?",
                [*args, page_size, offset],
            ).fetchall()
        return {
            "ok": True,
            "items": [_json_loads(r["payload_json"], {}) for r in rows],
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # -------------------------------------------------------- Events & Stats
    def append_event(
        self,
        revision: int,
        event_type: str,
        *,
        task_id: int | None = None,
        run_id: int | None = None,
        actor: str = "",
        payload: dict | None = None,
    ) -> None:
        now = time.time()
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO events(revision, event_type, task_id, run_id, actor, payload_json, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(revision),
                        str(event_type),
                        int(task_id) if task_id not in (None, "") else None,
                        int(run_id) if run_id not in (None, "") else None,
                        str(actor or "")[:64],
                        _json_dumps(payload or {}),
                        now,
                    ),
                )
                if int(revision) % 500 == 0:
                    self.conn.execute(
                        "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 50000)"
                    )

    def recent_events(self, limit: int = 50) -> list[dict]:
        lim = max(1, min(200, int(limit or 50)))
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (lim,)
            ).fetchall()
        return [
            {
                "id": r["id"],
                "revision": r["revision"],
                "type": r["event_type"],
                "taskId": r["task_id"],
                "runId": r["run_id"],
                "actor": r["actor"],
                "payload": _json_loads(r["payload_json"], {}),
                "at": _iso(r["created_at"]),
            }
            for r in rows
        ]

    def query_events(
        self,
        *,
        event_type: str = "",
        task_id: int | None = None,
        actor: str = "", q: str = "", project: str = "",
        page: int = 1, page_size: int = 50,
    ) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(200, int(page_size or 50)))
        clauses: list[str] = []
        args: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            args.append(str(event_type).strip())
        if task_id not in (None, ""):
            clauses.append("task_id = ?")
            args.append(int(task_id))
        if actor:
            clauses.append("actor = ?")
            args.append(str(actor).strip())
        if project:
            clauses.append("task_id IN (SELECT id FROM tasks WHERE project = ?)")
            args.append(str(project).strip())
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append("(LOWER(event_type) LIKE ? OR LOWER(actor) LIKE ? OR LOWER(payload_json) LIKE ?)")
            args.extend([like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM events {where}", args).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM events {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*args, page_size, offset],
            ).fetchall()
        items = [
            {
                "id": r["id"],
                "revision": r["revision"],
                "type": r["event_type"],
                "taskId": r["task_id"],
                "runId": r["run_id"],
                "actor": r["actor"],
                "payload": _json_loads(r["payload_json"], {}),
                "at": _iso(r["created_at"]),
            }
            for r in rows
        ]
        return {
            "ok": True,
            "items": items,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def query_agents(self, *, harness: str = "", q: str = "", page: int = 1, page_size: int = 50) -> dict:
        t0 = time.perf_counter()
        page = max(1, int(page or 1))
        page_size = max(1, min(200, int(page_size or 50)))
        clauses: list[str] = []
        args: list[Any] = []
        if harness:
            clauses.append("harness = ?")
            args.append(str(harness).strip())
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append("(LOWER(name) LIKE ? OR LOWER(label) LIKE ? OR LOWER(harness) LIKE ? OR LOWER(model) LIKE ?)")
            args.extend([like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db_lock:
            total = int(self.conn.execute(f"SELECT COUNT(*) FROM agents {where}", args).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                f"SELECT * FROM agents {where} ORDER BY COALESCE(last_seen, 0) DESC, name ASC LIMIT ? OFFSET ?",
                [*args, page_size, offset],
            ).fetchall()
        items = [
            {
                "name": r["name"],
                "harness": r["harness"],
                "label": r["label"],
                "model": r["model"],
                "instance": r["instance"],
                "sessionKey": r["session_key"],
                "tasks": int(r["tasks_count"] or 0),
                "done": int(r["done_count"] or 0),
                "cursor": int(r["cursor_msg_id"] or 0),
                "lastSeen": _iso(r["last_seen"]),
                "meta": _json_loads(r["meta_json"], {}),
            }
            for r in rows
        ]
        return {
            "ok": True,
            "items": items,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def stats(self) -> dict:
        with self._db_lock:
            t_total = int(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            t_active = int(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'active'").fetchone()[0])
            m_total = int(self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            r_total = int(self.conn.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0])
            r_active = int(self.conn.execute("SELECT COUNT(*) FROM task_runs WHERE status IN ('queued','running')").fetchone()[0])
            e_total = int(self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            p_total = int(self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0])
            s_total = int(self.conn.execute("SELECT COUNT(*) FROM skill_catalog").fetchone()[0])
            me_total = int(self.conn.execute("SELECT COUNT(*) FROM mcp_errors").fetchone()[0])
            cs_total = int(self.conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0])
            cm_total = int(self.conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0])
            ds_total = int(self.conn.execute("SELECT COUNT(*) FROM discovered_sessions").fetchone()[0])
            jmode = str(self.conn.execute("PRAGMA journal_mode;").fetchone()[0])
            rev = int(self._get_meta("revision", "1") or 1)
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        wal_path = Path(str(self.db_path) + "-wal")
        if wal_path.exists():
            size += wal_path.stat().st_size
        return {
            "engine": f"sqlite-{jmode}",
            "dbPath": str(self.db_path),
            "dbSizeBytes": size,
            "journalMode": jmode,
            "tasksTotal": t_total,
            "tasksActive": t_active,
            "messagesTotal": m_total,
            "runsTotal": r_total,
            "runsActive": r_active,
            "eventsTotal": e_total,
            "projectsTotal": p_total,
            "skillsTotal": s_total,
            "mcpErrorsTotal": me_total,
            "chatSessionsTotal": cs_total,
            "chatMessagesTotal": cm_total,
            "discoveredSessionsTotal": ds_total,
            "revision": rev,
        }
