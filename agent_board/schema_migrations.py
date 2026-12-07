"""Ordered, checksummed SQLite WAL schema migration engine with automatic pre-upgrade backup.

Unlocks safe, lossless forward upgrades (v1 -> v2 -> vN) and tolerant minor-version
rollbacks without hard-failing on `PRAGMA user_version == 1`.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import time
from typing import Any

from . import env_compat

LATEST_SCHEMA_VERSION = 4

_MIGRATION_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at REAL NOT NULL
);
"""

# Ordered additive migrations after baseline v1 (`_SCHEMA_SQL` in `storage.py`).
MIGRATIONS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (
        2,
        "v0_4_multi_lane_and_dirty_sync_indexes",
        (
            "CREATE INDEX IF NOT EXISTS idx_tasks_project_updated ON tasks(project, updated_at DESC, id DESC)",
            "CREATE INDEX IF NOT EXISTS idx_events_rev_asc ON events(revision ASC, id ASC)",
            "CREATE INDEX IF NOT EXISTS idx_collab_obj_room_lane ON collaboration_objects(kind, json_extract(data,'$.roomId'), COALESCE(json_extract(data,'$.lane'),'main'), updated DESC)",
        ),
    ),
    (
        3,
        "v0_5_receipts_requests_tickets_automations",
        (
            """CREATE TABLE IF NOT EXISTS mutation_receipts (
                caller_fp TEXT NOT NULL,
                request_id TEXT NOT NULL,
                method TEXT NOT NULL,
                route TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',
                status_code INTEGER NOT NULL DEFAULT 200,
                body_json TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                PRIMARY KEY (caller_fp, request_id)
            )""",
            "CREATE INDEX IF NOT EXISTS idx_mutation_receipts_exp ON mutation_receipts(expires_at)",
            """CREATE TABLE IF NOT EXISTS runtime_requests (
                id TEXT PRIMARY KEY,
                task_id INTEGER NOT NULL DEFAULT 0,
                chat_id INTEGER NOT NULL DEFAULT 0,
                session_id TEXT NOT NULL DEFAULT '',
                harness TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'user_input',
                title TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}',
                response_capability TEXT NOT NULL DEFAULT 'live',
                status TEXT NOT NULL DEFAULT 'pending',
                answer_json TEXT NOT NULL DEFAULT '',
                responder TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_runtime_req_status ON runtime_requests(status, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_runtime_req_chat ON runtime_requests(chat_id, status)",
            """CREATE TABLE IF NOT EXISTS used_ticket_jtis (
                jti TEXT PRIMARY KEY,
                purpose TEXT NOT NULL DEFAULT '',
                expires_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_used_jti_exp ON used_ticket_jtis(expires_at)",
            """CREATE TABLE IF NOT EXISTS automation_jobs (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                schedule_expr TEXT NOT NULL DEFAULT '',
                command TEXT NOT NULL DEFAULT '',
                cwd TEXT NOT NULL DEFAULT '',
                trust_hash TEXT NOT NULL DEFAULT '',
                missed_run_policy TEXT NOT NULL DEFAULT 'run_once_within_grace',
                grace_sec REAL NOT NULL DEFAULT 300.0,
                max_spread_ms INTEGER NOT NULL DEFAULT 0,
                one_shot INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_run_at REAL NOT NULL DEFAULT 0.0,
                next_run_at REAL NOT NULL DEFAULT 0.0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_auto_jobs_due ON automation_jobs(enabled, next_run_at ASC)",
            """CREATE TABLE IF NOT EXISTS automation_runs (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'completed',
                detail TEXT NOT NULL DEFAULT '',
                started_at REAL NOT NULL,
                finished_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_auto_runs_job ON automation_runs(job_id, started_at DESC)",
        ),
    ),
    (
        4,
        "v0_6_autonomy_missions_and_blackboard",
        (
            """CREATE TABLE IF NOT EXISTS autonomy_missions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                goal TEXT NOT NULL DEFAULT '',
                project TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                strategy TEXT NOT NULL DEFAULT 'hybrid_dag',
                created_by TEXT NOT NULL DEFAULT 'operator',
                generation INTEGER NOT NULL DEFAULT 1,
                budget_json TEXT NOT NULL DEFAULT '{}',
                policy_json TEXT NOT NULL DEFAULT '{}',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                summary TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_missions_status_updated ON autonomy_missions(status, updated_at DESC, id DESC)",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_missions_project_updated ON autonomy_missions(project, updated_at DESC, id DESC)",
            """CREATE TABLE IF NOT EXISTS autonomy_nodes (
                id TEXT PRIMARY KEY,
                mission_id TEXT NOT NULL,
                node_key TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'implement',
                dispatch_mode TEXT NOT NULL DEFAULT 'push',
                harness TEXT NOT NULL DEFAULT 'auto',
                model TEXT NOT NULL DEFAULT '',
                effort TEXT NOT NULL DEFAULT '',
                permission_mode TEXT NOT NULL DEFAULT 'read-only',
                isolation TEXT NOT NULL DEFAULT 'auto',
                priority INTEGER NOT NULL DEFAULT 0,
                depends_on_json TEXT NOT NULL DEFAULT '[]',
                scope_json TEXT NOT NULL DEFAULT '[]',
                verify_cmds_json TEXT NOT NULL DEFAULT '[]',
                spec TEXT NOT NULL DEFAULT '',
                review_policy_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                assigned_agent TEXT NOT NULL DEFAULT '',
                board_task_id INTEGER NOT NULL DEFAULT 0,
                dispatch_id TEXT NOT NULL DEFAULT '',
                worktree_path TEXT NOT NULL DEFAULT '',
                gate_request_id TEXT NOT NULL DEFAULT '',
                fence_token INTEGER NOT NULL DEFAULT 0,
                lease_owner TEXT NOT NULL DEFAULT '',
                lease_expires_at REAL NOT NULL DEFAULT 0.0,
                attempt INTEGER NOT NULL DEFAULT 0,
                max_retries INTEGER NOT NULL DEFAULT 1,
                rework_round INTEGER NOT NULL DEFAULT 0,
                max_rework_rounds INTEGER NOT NULL DEFAULT 2,
                last_error_hash TEXT NOT NULL DEFAULT '',
                consecutive_same_err INTEGER NOT NULL DEFAULT 0,
                output_summary TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            )""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_autonomy_nodes_mission_key ON autonomy_nodes(mission_id, node_key)",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_nodes_sched ON autonomy_nodes(mission_id, status, priority DESC, created_at ASC)",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_nodes_lease ON autonomy_nodes(status, lease_expires_at)",
            """CREATE TABLE IF NOT EXISTS autonomy_blackboard (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT NOT NULL,
                node_key TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL DEFAULT '',
                entry_type TEXT NOT NULL DEFAULT 'finding',
                topic TEXT NOT NULL DEFAULT '',
                confidence TEXT NOT NULL DEFAULT 'verified',
                body TEXT NOT NULL DEFAULT '',
                refs_json TEXT NOT NULL DEFAULT '[]',
                provenance TEXT NOT NULL DEFAULT 'agent',
                created_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_bb_mission_id ON autonomy_blackboard(mission_id, id DESC)",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_bb_mission_type ON autonomy_blackboard(mission_id, entry_type, id DESC)",
            """CREATE TABLE IF NOT EXISTS autonomy_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT NOT NULL,
                node_key TEXT NOT NULL DEFAULT '',
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT '',
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_autonomy_ev_mission_id ON autonomy_events(mission_id, id DESC)",
        ),
    ),
)


def _migration_checksum(version: int, name: str, statements: tuple[str, ...]) -> str:
    payload = f"{version}:{name}:" + ";".join(s.strip() for s in statements)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _backup_sqlite_online(conn: sqlite3.Connection, db_path: Path, from_version: int) -> Path | None:
    """Create a crash-consistent online backup before running schema migrations."""
    if not db_path.is_file() or db_path.stat().st_size <= 0:
        return None
    stamp = int(time.time())
    backup_path = db_path.parent / f"{db_path.stem}.bak-v{from_version}-{stamp}{db_path.suffix}"
    dst = None
    try:
        dst = sqlite3.connect(str(backup_path), timeout=10.0)
        conn.backup(dst)
        dst.close()
        dst = None
        # Prune older auto-backups beyond the 3 newest snapshots.
        backups = sorted(
            db_path.parent.glob(f"{db_path.stem}.bak-v*{db_path.suffix}"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        for old in backups[3:]:
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
        return backup_path
    except Exception:
        if dst is not None:
            try:
                dst.close()
            except Exception:
                pass
        try:
            backup_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def ensure_and_migrate(
    conn: sqlite3.Connection,
    db_path: Path,
    baseline_sql: str,
    *,
    allow_newer: bool | None = None,
) -> dict[str, Any]:
    """Initialize baseline v1 if needed, then apply ordered migrations up to LATEST_SCHEMA_VERSION."""
    cur_ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
    strict_downgrade = env_compat.env_bool("ALLHARNESS_STRICT_SCHEMA_DOWNGRADE", default=False)
    permit_newer = (not strict_downgrade) if allow_newer is None else bool(allow_newer)

    if cur_ver > LATEST_SCHEMA_VERSION:
        if not permit_newer:
            raise RuntimeError(
                f"Unsupported Agent Board schema version {cur_ver} (max supported {LATEST_SCHEMA_VERSION})"
            )
        return {
            "fromVersion": cur_ver,
            "toVersion": cur_ver,
            "forwardCompatible": True,
            "applied": [],
            "backupPath": "",
        }

    backup_file: Path | None = None
    if 0 < cur_ver < LATEST_SCHEMA_VERSION:
        has_rows = False
        try:
            row = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone()
            if row and int(row[0]) > 0:
                cnt = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] or 0)
                has_rows = cnt > 0
        except sqlite3.Error:
            has_rows = False
        if has_rows:
            backup_file = _backup_sqlite_online(conn, db_path, cur_ver)

    applied: list[int] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        recheck_ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        if recheck_ver == 0:
            start = 0
            for end, char in enumerate(baseline_sql, 1):
                if char == ";":
                    stmt = baseline_sql[start:end]
                    if sqlite3.complete_statement(stmt):
                        conn.execute(stmt)
                        start = end
            if baseline_sql[start:].strip():
                raise sqlite3.OperationalError("Incomplete Agent Board baseline schema SQL")
            recheck_ver = 1
            conn.execute("PRAGMA user_version = 1")

        for stmt in _MIGRATION_TABLE_SQL.split(";"):
            if stmt.strip():
                conn.execute(stmt)

        now = time.time()
        if recheck_ver >= 1:
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, name, checksum, applied_at) VALUES(1, 'v0_2_baseline_core', 'baseline-v1', ?)",
                (now,),
            )

        for ver, name, statements in MIGRATIONS:
            if ver <= recheck_ver:
                continue
            for stmt in statements:
                if stmt.strip():
                    try:
                        conn.execute(stmt)
                    except sqlite3.OperationalError:
                        # Only optional extension indexes on lazily-created tables (e.g. collaboration_objects) may be skipped.
                        if ver == 2 and "collaboration_objects" in stmt:
                            pass
                        else:
                            raise
            csum = _migration_checksum(ver, name, statements)
            conn.execute(
                "INSERT OR REPLACE INTO schema_migrations(version, name, checksum, applied_at) VALUES(?, ?, ?, ?)",
                (ver, name, csum, time.time()),
            )
            conn.execute(f"PRAGMA user_version = {int(ver)}")
            recheck_ver = ver
            applied.append(ver)

        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    return {
        "fromVersion": cur_ver,
        "toVersion": int(conn.execute("PRAGMA user_version").fetchone()[0] or LATEST_SCHEMA_VERSION),
        "forwardCompatible": False,
        "applied": applied,
        "backupPath": str(backup_file) if backup_file else "",
    }


def list_applied_migrations(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        return [
            {
                "version": int(r[0]),
                "name": str(r[1]),
                "checksum": str(r[2]),
                "appliedAt": float(r[3] or 0.0),
            }
            for r in rows
        ]
    except sqlite3.Error:
        return []
