"""SQLite WAL step-by-step operation & audit log store for AllHarness Gateway MCP.

Stored privately under ``<board_dir>/mcp-logs.db`` (separate from ``board.db`` to
avoid lock contention and keep list/detail queries sub-millisecond).
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import json
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Iterator

MAX_AUDIT_READ = 120
MAX_OP_LOGS = 50_000
_PRUNE_INTERVAL = 500
_PRUNE_BATCH = 2000

_SECRET_RES = (
    re.compile(r"ahmcp_[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
    re.compile(r"(token|password|secret|key)\s*=\s*[^\s&\"']{8,}", re.IGNORECASE),
)

_DEV_TOOLS = frozenset({
    "project_info", "project_check", "git_status", "git_diff", "git_log", "git_show",
    "git_branch", "git_restore", "git_commit", "git_rm", "git_fetch", "git_pull",
    "git_push", "git_rebase", "git_tag", "workspace_clean", "git_ship", "git_platform",
    "code_symbols", "code_rename_symbol", "env_diagnose", "dev_service",
})

_BOARD_TOOLS = frozenset({
    "board_summary", "task_list", "task_get", "task_check", "task_claim",
    "task_acquire_lock", "task_take", "task_heartbeat", "task_release", "task_close",
    "task_assign", "task_comment", "inbox_read", "locks_list", "events_query",
    "board_metrics", "task_handoff", "task_verify", "workflow_get", "workflow_advance",
    "verifications_list", "evidence_chain_verify", "recovery_report", "project_join",
    "worktree_list", "worktree_diff", "worktree_create", "worktree_integrate", "worktree_remove", "worktree_advise", "worktree_radar",
    "run_list", "run_get", "run_log", "run_launch", "run_cancel",
    "chat_list", "chat_get", "chat_open", "chat_send", "chat_cancel", "chat_close",
})

_ARG_KEYS = (
    "project", "action", "path", "paths", "targets", "branch", "remote", "ref",
    "taskId", "id", "workspace", "service", "symbol", "newName", "command", "query", "pattern",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mcp_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_op_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    op_id TEXT NOT NULL UNIQUE,
    ts_epoch REAL NOT NULL,
    ts TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'tool',
    toolset TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    workspace_mode TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    token_label TEXT NOT NULL DEFAULT '',
    token_prefix TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    is_local INTEGER NOT NULL DEFAULT 1,
    client_ip TEXT NOT NULL DEFAULT '',
    client_origin TEXT NOT NULL DEFAULT '',
    client_host TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 1,
    duration_ms REAL NOT NULL DEFAULT 0,
    step_count INTEGER NOT NULL DEFAULT 0,
    args_summary TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_proj_id ON mcp_op_logs(project, id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_tool_id ON mcp_op_logs(tool, id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_local_ok_id ON mcp_op_logs(is_local, ok, id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_cat_id ON mcp_op_logs(category, id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_ok_id ON mcp_op_logs(ok, id DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_ts ON mcp_op_logs(ts_epoch DESC, id DESC);

CREATE TABLE IF NOT EXISTS mcp_op_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    op_log_id INTEGER NOT NULL,
    op_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok',
    ts_epoch REAL NOT NULL,
    duration_ms REAL NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_mcp_op_steps_op_seq ON mcp_op_steps(op_log_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_mcp_op_steps_opid_seq ON mcp_op_steps(op_id, seq ASC);
"""

_LIST_COLS = (
    "id, op_id, ts_epoch, ts, category, toolset, tool, action, project, path, "
    "workspace_mode, actor, client_name, session_id, token_label, token_prefix, "
    "role, is_local, client_ip, client_origin, client_host, ok, duration_ms, "
    "step_count, args_summary, detail, "
    "COALESCE(req_bytes, 0) AS req_bytes, COALESCE(resp_bytes, 0) AS resp_bytes, "
    "COALESCE(wire_bytes, 0) AS wire_bytes, COALESCE(image_bytes, 0) AS image_bytes, "
    "COALESCE(error_code, '') AS error_code, COALESCE(client_family, '') AS client_family"
)

_TELEMETRY_MIGRATIONS = (
    ("req_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("resp_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("wire_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("image_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("error_code", "TEXT NOT NULL DEFAULT ''"),
    ("client_family", "TEXT NOT NULL DEFAULT ''"),
)


def redact_text(text: Any, max_len: int = 0) -> str:
    s = str(text or "")
    for rx in _SECRET_RES:
        if "Bearer" in rx.pattern:
            s = rx.sub("Bearer <redacted>", s)
        elif "(token|password" in rx.pattern:
            s = rx.sub(r"\1=<redacted>", s)
        else:
            s = rx.sub("<redacted-secret>", s)
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1] + "…"
    return s


def infer_category(tool: str, toolset: str = "") -> str:
    t = str(tool or "").strip().lower()
    ts = str(toolset or "").strip().lower()
    if t.startswith("oauth_"):
        return "oauth"
    if t == "mcp_http":
        return "http"
    if t.startswith("fs_"):
        return "fs"
    if t in _DEV_TOOLS or t.startswith("git_"):
        return "dev"
    if t in _BOARD_TOOLS or ts in ("board", "workflow", "runs", "chat", "worktrees"):
        return "board"
    if ts == "fs":
        return "dev"
    return "tool"


def summarize_args(arguments: dict[str, Any] | None) -> str:
    if not isinstance(arguments, dict) or not arguments:
        return ""
    parts: list[str] = []
    for k in _ARG_KEYS:
        if k not in arguments:
            continue
        v = arguments.get(k)
        if v is None or v == "" or v == []:
            continue
        if isinstance(v, list):
            preview = ",".join(str(x) for x in v[:4])
            if len(v) > 4:
                preview += f",+{len(v) - 4}"
            val_str = f"[{preview}]"
        elif isinstance(v, bool):
            val_str = "true" if v else "false"
        else:
            val_str = str(v)
        parts.append(f"{k}={val_str}")
        if sum(len(p) for p in parts) >= 240:
            break
    if not parts:
        keys = [str(k) for k in list(arguments.keys())[:5]]
        return redact_text(f"keys=[{','.join(keys)}]", 260)
    return redact_text(" ".join(parts), 260)


class StepRecorder:
    """Collects ordered execution steps for a single MCP operation."""

    def __init__(
        self,
        *,
        tool: str,
        toolset: str = "",
        action: str = "",
        project: str = "",
        path: str = "",
        workspace_mode: str = "",
        op_id: str = "",
    ) -> None:
        self.op_id = op_id or f"op_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
        self.tool = str(tool or "")
        self.toolset = str(toolset or "")
        self.action = str(action or "")
        self.project = str(project or "")
        self.path = str(path or "")
        self.workspace_mode = str(workspace_mode or "")
        self.started_at = time.time()
        self.steps: list[dict[str, Any]] = []
        self.meta: dict[str, Any] = {}
        self._lock = threading.Lock()

    def set_context(
        self,
        *,
        project: str | None = None,
        path: str | None = None,
        action: str | None = None,
        workspace_mode: str | None = None,
    ) -> None:
        with self._lock:
            if project is not None and str(project).strip():
                self.project = str(project).strip()
            if path is not None and str(path).strip():
                self.path = str(path).strip()
            if action is not None and str(action).strip():
                self.action = str(action).strip()
            if workspace_mode is not None and str(workspace_mode).strip():
                self.workspace_mode = str(workspace_mode).strip()

    def add(
        self,
        phase: str,
        title: str = "",
        *,
        target: str = "",
        status: str = "ok",
        duration_ms: float = 0.0,
        detail: str = "",
    ) -> None:
        st_norm = str(status or "ok").strip().lower()
        if st_norm not in ("ok", "err", "warn", "skip"):
            st_norm = "ok"
        with self._lock:
            seq = len(self.steps) + 1
            self.steps.append({
                "seq": seq,
                "phase": redact_text(phase, 48),
                "title": redact_text(title or phase, 120),
                "target": redact_text(target, 180),
                "status": st_norm,
                "tsEpoch": time.time(),
                "durationMs": round(max(0.0, float(duration_ms or 0.0)), 2),
                "detail": redact_text(detail, 280),
            })

    @contextmanager
    def span(self, phase: str, title: str = "", *, target: str = "") -> Iterator[dict[str, str]]:
        t0 = time.perf_counter()
        info = {"status": "ok", "detail": "", "target": target}
        try:
            yield info
        except Exception as exc:
            info["status"] = "err"
            if not info.get("detail"):
                info["detail"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            ms = (time.perf_counter() - t0) * 1000.0
            self.add(
                phase,
                title or phase,
                target=info.get("target") or target,
                status=info.get("status") or "ok",
                duration_ms=ms,
                detail=info.get("detail") or "",
            )

    def snapshot_steps(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(s) for s in self.steps]


class McpAuditStore:
    """Thread-safe SQLite WAL store for MCP operation & step logs."""

    def __init__(self, board_dir: Path | str) -> None:
        self.dir = Path(board_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "mcp-logs.db"
        self.legacy_jsonl_path = self.dir / "mcp-audit.jsonl"
        self._db_lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        self.conn.row_factory = sqlite3.Row
        self._total_count: int = 0
        self._writes_since_prune: int = 0
        self._configure()
        self._init_schema()
        self._migrate_legacy_jsonl_if_needed()
        self._refresh_total_locked()
        self._write_queue: queue.Queue[tuple[tuple[Any, ...], list[dict[str, Any]], float, str] | None] = queue.Queue(maxsize=512)
        self._flush_lock = threading.Lock()
        self._flush_cond = threading.Condition(self._flush_lock)
        self._flushed_seq = 0
        self._enqueued_seq = 0
        self._flush_requested = False
        self._closed = False
        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="ah-mcp-audit-wal", daemon=True
        )
        self._writer_thread.start()

    def _configure(self) -> None:
        with self._db_lock:
            for pragma in (
                "PRAGMA journal_mode=WAL",
                "PRAGMA synchronous=NORMAL",
                "PRAGMA busy_timeout=5000",
                "PRAGMA temp_store=MEMORY",
                "PRAGMA cache_size=-16384",
                "PRAGMA mmap_size=67108864",
            ):
                try:
                    self.conn.execute(pragma)
                except sqlite3.DatabaseError:
                    pass

    def _init_schema(self) -> None:
        with self._db_lock:
            with self.conn:
                self.conn.executescript(_SCHEMA_SQL)
                existing_cols = {
                    str(r[1])
                    for r in self.conn.execute("PRAGMA table_info(mcp_op_logs)").fetchall()
                }
                for col_name, col_def in _TELEMETRY_MIGRATIONS:
                    if col_name not in existing_cols:
                        self.conn.execute(
                            f"ALTER TABLE mcp_op_logs ADD COLUMN {col_name} {col_def}"
                        )
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_mcp_op_logs_client_ts "
                    "ON mcp_op_logs(client_family, ts_epoch DESC)"
                )

    def _refresh_total_locked(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM mcp_op_logs").fetchone()
        self._total_count = int(row[0]) if row else 0
        return self._total_count

    def _migrate_legacy_jsonl_if_needed(self) -> None:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT value FROM mcp_meta WHERE key = 'legacy_jsonl_migrated'"
            ).fetchone()
            if row and row[0] == "1":
                return
            if not self.legacy_jsonl_path.is_file():
                with self.conn:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO mcp_meta(key, value) VALUES ('legacy_jsonl_migrated', '1')"
                    )
                return
            try:
                raw_lines = self.legacy_jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return
            base_epoch = time.time() - max(1.0, len(raw_lines) * 0.001)
            rows_to_insert: list[tuple[Any, ...]] = []
            for idx, ln in enumerate(raw_lines):
                s = ln.strip()
                if not s:
                    continue
                try:
                    item = json.loads(s)
                except Exception:
                    continue
                if not isinstance(item, dict):
                    continue
                ts_str = str(item.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"))
                ts_ep = base_epoch + idx * 0.001
                try:
                    ts_ep = time.mktime(time.strptime(ts_str[:19], "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    pass
                tool = str(item.get("tool") or "")
                cat = infer_category(tool)
                rows_to_insert.append((
                    f"legacy_{idx}_{secrets.token_hex(3)}",
                    ts_ep,
                    ts_str,
                    cat,
                    "",
                    redact_text(tool, 80),
                    redact_text(item.get("action") or "", 40),
                    redact_text(item.get("project") or "", 80),
                    redact_text(item.get("path") or "", 200),
                    "",
                    redact_text(item.get("tokenLabel") or "", 80),
                    "",
                    "",
                    redact_text(item.get("tokenLabel") or "", 80),
                    redact_text(item.get("tokenPrefix") or "", 32),
                    redact_text(item.get("role") or "", 32),
                    1 if item.get("isLocal") else 0,
                    redact_text(item.get("clientIp") or "", 64),
                    redact_text(item.get("clientOrigin") or "", 160),
                    redact_text(item.get("clientHost") or "", 120),
                    1 if item.get("ok") else 0,
                    0.0,
                    0,
                    "",
                    redact_text(item.get("detail") or "", 260),
                    "{}",
                    0,
                    0,
                    0,
                    0,
                    "" if item.get("ok") else "INTERNAL_ERROR",
                    "",
                ))
            with self.conn:
                if rows_to_insert:
                    self.conn.executemany(
                        """
                        INSERT OR IGNORE INTO mcp_op_logs (
                            op_id, ts_epoch, ts, category, toolset, tool, action, project, path,
                            workspace_mode, actor, client_name, session_id, token_label, token_prefix,
                            role, is_local, client_ip, client_origin, client_host, ok, duration_ms,
                            step_count, args_summary, detail, meta_json,
                            req_bytes, resp_bytes, wire_bytes, image_bytes, error_code, client_family
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        rows_to_insert,
                    )
                self.conn.execute(
                    "INSERT OR REPLACE INTO mcp_meta(key, value) VALUES ('legacy_jsonl_migrated', '1')"
                )

    def _write_batch_locked(self, batch: list[tuple[tuple[Any, ...], list[dict[str, Any]], float, str]]) -> int:
        if not batch:
            return 0
        last_log_id = 0
        with self._db_lock:
            with self.conn:
                for params, step_list, now_ep, op_id in batch:
                    cur = self.conn.execute(
                        """
                        INSERT INTO mcp_op_logs (
                            op_id, ts_epoch, ts, category, toolset, tool, action, project, path,
                            workspace_mode, actor, client_name, session_id, token_label, token_prefix,
                            role, is_local, client_ip, client_origin, client_host, ok, duration_ms,
                            step_count, args_summary, detail, meta_json,
                            req_bytes, resp_bytes, wire_bytes, image_bytes, error_code, client_family
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        params,
                    )
                    log_id = int(cur.lastrowid or 0)
                    last_log_id = log_id
                    if step_list and log_id > 0:
                        step_rows = [
                            (
                                log_id,
                                op_id,
                                int(st.get("seq") or (i + 1)),
                                redact_text(st.get("phase") or "", 48),
                                redact_text(st.get("title") or st.get("phase") or "", 120),
                                redact_text(st.get("target") or "", 180),
                                str(st.get("status") or "ok")[:16],
                                float(st.get("tsEpoch") or now_ep),
                                round(max(0.0, float(st.get("durationMs") or 0.0)), 2),
                                redact_text(st.get("detail") or "", 280),
                            )
                            for i, st in enumerate(step_list)
                        ]
                        self.conn.executemany(
                            """
                            INSERT INTO mcp_op_steps (
                                op_log_id, op_id, seq, phase, title, target, status, ts_epoch, duration_ms, detail
                            ) VALUES (?,?,?,?,?,?,?,?,?,?)
                            """,
                            step_rows,
                        )
                    self._total_count += 1
            self._prune_if_needed_locked()
        return last_log_id

    def _writer_loop(self) -> None:
        while True:
            try:
                first = self._write_queue.get(timeout=0.25)
            except queue.Empty:
                if self._closed:
                    return
                continue
            if first is None:
                self._write_queue.task_done()
                return
            batch = [first]
            # Drain already-queued items immediately up to 512 per transaction
            while len(batch) < 512:
                try:
                    nxt = self._write_queue.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self._write_queue.task_done()
                    if batch:
                        try:
                            self._write_batch_locked(batch)
                        except Exception:
                            pass
                        for _ in batch:
                            self._write_queue.task_done()
                        with self._flush_cond:
                            self._flushed_seq += len(batch)
                            self._flush_cond.notify_all()
                    return
                batch.append(nxt)
            if len(batch) < 64 and not self._flush_requested and not self._closed:
                deadline = time.monotonic() + 0.015
                while len(batch) < 64 and not self._flush_requested:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    try:
                        nxt = self._write_queue.get(timeout=rem)
                    except queue.Empty:
                        break
                    if nxt is None:
                        self._write_queue.task_done()
                        if batch:
                            try:
                                self._write_batch_locked(batch)
                            except Exception:
                                pass
                            for _ in batch:
                                self._write_queue.task_done()
                            with self._flush_cond:
                                self._flushed_seq += len(batch)
                                self._flush_cond.notify_all()
                        return
                    batch.append(nxt)
            try:
                self._write_batch_locked(batch)
            except Exception:
                pass
            finally:
                for _ in batch:
                    self._write_queue.task_done()
                with self._flush_cond:
                    self._flushed_seq += len(batch)
                    if self._flushed_seq >= self._enqueued_seq:
                        self._flush_requested = False
                    self._flush_cond.notify_all()

    def flush(self, timeout: float = 2.0) -> None:
        with self._flush_cond:
            target = self._enqueued_seq
            if self._flushed_seq >= target:
                return
            self._flush_requested = True
            deadline = time.monotonic() + max(0.1, float(timeout))
            while self._flushed_seq < target:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._flush_cond.wait(timeout=rem)

    def close(self) -> None:
        self._closed = True
        self.flush(timeout=2.0)
        try:
            self._write_queue.put_nowait(None)
        except queue.Full:
            pass
        if getattr(self, "_writer_thread", None) is not None and self._writer_thread.is_alive():
            self._writer_thread.join(timeout=1.0)
        with self._db_lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def _prune_if_needed_locked(self) -> None:
        self._writes_since_prune += 1
        if self._writes_since_prune < _PRUNE_INTERVAL:
            return
        self._writes_since_prune = 0
        if self._total_count <= MAX_OP_LOGS:
            return
        excess = self._total_count - MAX_OP_LOGS
        del_count = min(excess + _PRUNE_BATCH // 4, self._total_count)
        row = self.conn.execute(
            "SELECT id FROM mcp_op_logs ORDER BY id ASC LIMIT 1 OFFSET ?",
            (max(0, del_count - 1),),
        ).fetchone()
        if not row:
            return
        cutoff_id = int(row[0])
        with self.conn:
            self.conn.execute("DELETE FROM mcp_op_steps WHERE op_log_id <= ?", (cutoff_id,))
            self.conn.execute("DELETE FROM mcp_op_logs WHERE id <= ?", (cutoff_id,))
        self._refresh_total_locked()

    def record_operation(self, op: dict[str, Any], steps: list[dict[str, Any]] | None = None) -> int:
        now_ep = float(op.get("tsEpoch") or time.time())
        ts_str = str(op.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ep)))
        tool = redact_text(op.get("tool") or "", 80)
        toolset = redact_text(op.get("toolset") or "", 40)
        category = str(op.get("category") or "").strip().lower() or infer_category(tool, toolset)
        op_id = str(op.get("opId") or "").strip() or f"op_{int(now_ep * 1000)}_{secrets.token_hex(4)}"
        step_list = list(steps or [])
        meta_obj = op.get("meta")
        meta_str = redact_text(json.dumps(meta_obj, ensure_ascii=False), 2000) if isinstance(meta_obj, dict) and meta_obj else "{}"

        params = (
            op_id,
            now_ep,
            ts_str,
            category,
            toolset,
            tool,
            redact_text(op.get("action") or "", 40),
            redact_text(op.get("project") or "", 80),
            redact_text(op.get("path") or "", 200),
            redact_text(op.get("workspaceMode") or "", 32),
            redact_text(op.get("actor") or "", 80),
            redact_text(op.get("clientName") or "", 80),
            redact_text(op.get("sessionId") or "", 64),
            redact_text(op.get("tokenLabel") or "", 80),
            redact_text(op.get("tokenPrefix") or "", 32),
            redact_text(op.get("role") or "", 32),
            1 if op.get("isLocal", True) else 0,
            redact_text(op.get("clientIp") or "", 64),
            redact_text(op.get("clientOrigin") or "", 160),
            redact_text(op.get("clientHost") or "", 120),
            1 if op.get("ok", True) else 0,
            round(max(0.0, float(op.get("durationMs") or 0.0)), 2),
            len(step_list),
            redact_text(op.get("argsSummary") or "", 260),
            redact_text(op.get("detail") or "", 260),
            meta_str,
            max(0, int(op.get("reqBytes") or 0)),
            max(0, int(op.get("respBytes") or 0)),
            max(0, int(op.get("wireBytes") or 0)),
            max(0, int(op.get("imageBytes") or 0)),
            redact_text(op.get("errorCode") or "", 40),
            redact_text(op.get("clientFamily") or "", 32),
        )

        if self._closed:
            return self._write_batch_locked([(params, step_list, now_ep, op_id)])
        with self._flush_cond:
            self._enqueued_seq += 1
        try:
            self._write_queue.put_nowait((params, step_list, now_ep, op_id))
            return 0
        except queue.Full:
            # Queue saturated: fall back to synchronous WAL write without dropping logs
            with self._flush_cond:
                self._flushed_seq += 1
            return self._write_batch_locked([(params, step_list, now_ep, op_id)])

    def record_audit(self, entry: dict[str, Any]) -> int:
        tool = str(entry.get("tool") or "")
        return self.record_operation({
            "ts": entry.get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"),
            "tsEpoch": time.time(),
            "category": infer_category(tool),
            "tool": tool,
            "action": str(entry.get("action") or ""),
            "project": str(entry.get("project") or ""),
            "path": str(entry.get("path") or ""),
            "actor": str(entry.get("tokenLabel") or ""),
            "tokenLabel": str(entry.get("tokenLabel") or ""),
            "tokenPrefix": str(entry.get("tokenPrefix") or ""),
            "role": str(entry.get("role") or ""),
            "isLocal": bool(entry.get("isLocal")),
            "clientIp": str(entry.get("clientIp") or ""),
            "clientOrigin": str(entry.get("clientOrigin") or ""),
            "clientHost": str(entry.get("clientHost") or ""),
            "ok": bool(entry.get("ok")),
            "detail": str(entry.get("detail") or ""),
        })

    @staticmethod
    def _row_to_log(r: sqlite3.Row, *, include_meta: bool = False) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": int(r["id"]),
            "opId": r["op_id"],
            "tsEpoch": float(r["ts_epoch"]),
            "ts": r["ts"],
            "category": r["category"],
            "toolset": r["toolset"],
            "tool": r["tool"],
            "action": r["action"],
            "project": r["project"],
            "path": r["path"],
            "workspaceMode": r["workspace_mode"],
            "actor": r["actor"],
            "clientName": r["client_name"],
            "sessionId": r["session_id"],
            "tokenLabel": r["token_label"],
            "tokenPrefix": r["token_prefix"],
            "role": r["role"],
            "isLocal": bool(r["is_local"]),
            "clientIp": r["client_ip"],
            "clientOrigin": r["client_origin"],
            "clientHost": r["client_host"],
            "ok": bool(r["ok"]),
            "durationMs": float(r["duration_ms"] or 0.0),
            "stepCount": int(r["step_count"] or 0),
            "argsSummary": r["args_summary"],
            "detail": r["detail"],
            "reqBytes": int(r["req_bytes"] or 0),
            "respBytes": int(r["resp_bytes"] or 0),
            "wireBytes": int(r["wire_bytes"] or 0),
            "imageBytes": int(r["image_bytes"] or 0),
            "errorCode": str(r["error_code"] or ""),
            "clientFamily": str(r["client_family"] or ""),
        }
        if include_meta:
            try:
                item["meta"] = json.loads(r["meta_json"] or "{}")
            except Exception:
                item["meta"] = {}
        return item

    @staticmethod
    def _row_to_step(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "opLogId": int(r["op_log_id"]),
            "opId": r["op_id"],
            "seq": int(r["seq"]),
            "phase": r["phase"],
            "title": r["title"],
            "target": r["target"],
            "status": r["status"],
            "tsEpoch": float(r["ts_epoch"]),
            "durationMs": float(r["duration_ms"] or 0.0),
            "detail": r["detail"],
        }

    def query_logs(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        before_id: int = 0,
        project: str = "",
        tool: str = "",
        toolset: str = "",
        category: str = "",
        scope: str = "all",
        result: str = "all",
        q: str = "",
        include_steps: bool = False,
    ) -> dict[str, Any]:
        self.flush()
        t0 = time.perf_counter()
        pg = max(1, int(page or 1))
        ps = max(1, min(100, int(page_size or 20)))
        bid = max(0, int(before_id or 0))

        clauses: list[str] = []
        args: list[Any] = []
        proj_s = str(project or "").strip()
        if proj_s and proj_s.lower() != "all":
            clauses.append("project = ?")
            args.append(proj_s)
        tool_s = str(tool or "").strip()
        if tool_s and tool_s.lower() != "all":
            clauses.append("tool = ?")
            args.append(tool_s)
        ts_s = str(toolset or "").strip().lower()
        if ts_s and ts_s != "all":
            clauses.append("toolset = ?")
            args.append(ts_s)
        cat_s = str(category or "").strip().lower()
        if cat_s and cat_s != "all":
            if cat_s == "remote_dev":
                clauses.append("(category IN ('fs', 'dev') OR toolset = 'fs')")
            elif cat_s == "auth_http":
                clauses.append("category IN ('http', 'oauth')")
            else:
                clauses.append("category = ?")
                args.append(cat_s)
        sc_s = str(scope or "all").strip().lower()
        if sc_s == "remote":
            clauses.append("is_local = 0")
        elif sc_s == "local":
            clauses.append("is_local = 1")
        res_s = str(result or "all").strip().lower()
        if res_s == "ok":
            clauses.append("ok = 1")
        elif res_s in ("err", "deny", "fail"):
            clauses.append("ok = 0")
        q_s = str(q or "").strip().lower()
        if q_s:
            like = f"%{q_s}%"
            clauses.append(
                "(LOWER(tool) LIKE ? OR LOWER(path) LIKE ? OR LOWER(project) LIKE ? "
                "OR LOWER(detail) LIKE ? OR LOWER(args_summary) LIKE ? OR LOWER(client_ip) LIKE ? "
                "OR LOWER(actor) LIKE ?)"
            )
            args.extend([like] * 7)

        filtered = bool(clauses)
        keyset_clauses = list(clauses)
        keyset_args = list(args)
        if bid > 0:
            keyset_clauses.append("id < ?")
            keyset_args.append(bid)

        where_count = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        where_rows = ("WHERE " + " AND ".join(keyset_clauses)) if keyset_clauses else ""

        with self._db_lock:
            if not filtered:
                total = self._total_count
            else:
                row = self.conn.execute(
                    f"SELECT COUNT(*) FROM mcp_op_logs {where_count}", args
                ).fetchone()
                total = int(row[0]) if row else 0

            pages = max(1, (total + ps - 1) // ps)
            if bid > 0:
                rows = self.conn.execute(
                    f"SELECT {_LIST_COLS} FROM mcp_op_logs {where_rows} ORDER BY id DESC LIMIT ?",
                    [*keyset_args, ps + 1],
                ).fetchall()
                has_more = len(rows) > ps
                rows = rows[:ps]
            else:
                if pg > pages:
                    pg = pages
                offset = (pg - 1) * ps
                rows = self.conn.execute(
                    f"SELECT {_LIST_COLS} FROM mcp_op_logs {where_rows} ORDER BY id DESC LIMIT ? OFFSET ?",
                    [*keyset_args, ps, offset],
                ).fetchall()
                has_more = (pg * ps) < total

            items = [self._row_to_log(r) for r in rows]
            if include_steps and items:
                ids = [it["id"] for it in items]
                placeholders = ",".join("?" for _ in ids)
                step_rows = self.conn.execute(
                    f"SELECT * FROM mcp_op_steps WHERE op_log_id IN ({placeholders}) ORDER BY op_log_id DESC, seq ASC LIMIT ?",
                    [*ids, min(2000, len(ids) * 50)],
                ).fetchall()
                by_id: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
                for sr in step_rows:
                    by_id[int(sr["op_log_id"])].append(self._row_to_step(sr))
                for it in items:
                    it["steps"] = by_id.get(it["id"], [])

        next_cursor = items[-1]["id"] if (items and has_more) else 0
        return {
            "ok": True,
            "items": items,
            "total": total,
            "page": pg,
            "pageSize": ps,
            "pages": pages,
            "hasMore": has_more,
            "nextCursor": next_cursor,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def get_log_detail(self, *, log_id: int = 0, op_id: str = "") -> dict[str, Any] | None:
        self.flush()
        t0 = time.perf_counter()
        lid = int(log_id or 0)
        oid = str(op_id or "").strip()
        if lid <= 0 and not oid:
            return None
        with self._db_lock:
            if lid > 0:
                row = self.conn.execute("SELECT * FROM mcp_op_logs WHERE id = ?", (lid,)).fetchone()
            else:
                row = self.conn.execute("SELECT * FROM mcp_op_logs WHERE op_id = ?", (oid,)).fetchone()
            if row is None:
                return None
            item = self._row_to_log(row, include_meta=True)
            step_rows = self.conn.execute(
                "SELECT * FROM mcp_op_steps WHERE op_log_id = ? ORDER BY seq ASC LIMIT 200",
                (item["id"],),
            ).fetchall()
            steps = [self._row_to_step(sr) for sr in step_rows]
        return {
            "ok": True,
            "item": item,
            "steps": steps,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def list_audit(self, limit: int = 80) -> list[dict[str, Any]]:
        self.flush()
        lim = max(1, min(int(limit or 80), MAX_AUDIT_READ))
        with self._db_lock:
            rows = self.conn.execute(
                f"SELECT {_LIST_COLS} FROM mcp_op_logs ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "id": int(r["id"]),
                "opId": r["op_id"],
                "ts": r["ts"],
                "category": r["category"],
                "tool": r["tool"],
                "project": r["project"],
                "path": r["path"],
                "action": r["action"],
                "tokenLabel": r["token_label"] or r["actor"],
                "tokenPrefix": r["token_prefix"],
                "role": r["role"],
                "isLocal": bool(r["is_local"]),
                "clientIp": r["client_ip"],
                "clientOrigin": r["client_origin"],
                "clientHost": r["client_host"],
                "ok": bool(r["ok"]),
                "durationMs": float(r["duration_ms"] or 0.0),
                "stepCount": int(r["step_count"] or 0),
                "detail": r["detail"],
            })
        return out

    def total_count(self) -> int:
        self.flush()
        with self._db_lock:
            return self._total_count

    def query_health_rows(
        self,
        *,
        cutoff_epoch: float,
        project: str = "",
        tool: str = "",
        limit: int = 10000,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return bounded operation rows for tool-health analytics plus `truncated` flag."""
        self.flush(timeout=2.0)
        cap = max(1, min(int(limit or 10000), 20000))
        clauses = ["ts_epoch >= ?"]
        params: list[Any] = [float(cutoff_epoch)]
        proj_f = str(project or "").strip()
        tool_f = str(tool or "").strip()
        if proj_f:
            clauses.append("project = ?")
            params.append(proj_f)
        if tool_f:
            clauses.append("tool = ?")
            params.append(tool_f)
        where_sql = " AND ".join(clauses)
        with self._db_lock:
            rows = self.conn.execute(
                f"SELECT tool, toolset, ok, duration_ms, detail FROM mcp_op_logs WHERE {where_sql} ORDER BY id DESC LIMIT ?",
                [*params, cap + 1],
            ).fetchall()
        truncated = len(rows) > cap
        out = [
            {
                "tool": str(r["tool"] or ""),
                "toolset": str(r["toolset"] or ""),
                "ok": bool(r["ok"]),
                "duration_ms": float(r["duration_ms"] or 0.0),
                "detail": str(r["detail"] or ""),
            }
            for r in rows[:cap]
        ]
        return out, truncated

    def query_telemetry_rows(
        self,
        *,
        cutoff_epoch: float,
        project: str = "",
        tool: str = "",
        client_family: str = "",
        scope: str = "all",
        include_http: bool = False,
        limit: int = 25000,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return bounded rich operation rows for telemetry profiling."""
        self.flush(timeout=2.0)
        cap = max(1, min(int(limit or 25000), 50000))
        clauses = ["ts_epoch >= ?"]
        params: list[Any] = [float(cutoff_epoch)]
        if not include_http:
            clauses.append("tool != 'mcp_http'")
        proj_f = str(project or "").strip()
        if proj_f and proj_f.lower() != "all":
            clauses.append("project = ?")
            params.append(proj_f)
        tool_f = str(tool or "").strip()
        if tool_f and tool_f.lower() != "all":
            clauses.append("tool = ?")
            params.append(tool_f)
        cf_f = str(client_family or "").strip().lower()
        if cf_f and cf_f != "all":
            clauses.append("LOWER(COALESCE(client_family, '')) = ?")
            params.append(cf_f)
        sc_f = str(scope or "all").strip().lower()
        if sc_f == "remote":
            clauses.append("is_local = 0")
        elif sc_f == "local":
            clauses.append("is_local = 1")
        where_sql = " AND ".join(clauses)
        with self._db_lock:
            rows = self.conn.execute(
                f"""
                SELECT ts_epoch, ts, tool, toolset, category, project, path,
                       client_name, COALESCE(client_family, '') AS client_family,
                       session_id, is_local, ok, duration_ms,
                       COALESCE(req_bytes, 0) AS req_bytes,
                       COALESCE(resp_bytes, 0) AS resp_bytes,
                       COALESCE(wire_bytes, 0) AS wire_bytes,
                       COALESCE(image_bytes, 0) AS image_bytes,
                       COALESCE(error_code, '') AS error_code,
                       detail, args_summary
                FROM mcp_op_logs
                WHERE {where_sql}
                ORDER BY id DESC LIMIT ?
                """,
                [*params, cap + 1],
            ).fetchall()
        truncated = len(rows) > cap
        out = [
            {
                "ts_epoch": float(r["ts_epoch"] or 0.0),
                "ts": str(r["ts"] or ""),
                "tool": str(r["tool"] or ""),
                "toolset": str(r["toolset"] or ""),
                "category": str(r["category"] or ""),
                "project": str(r["project"] or ""),
                "path": str(r["path"] or ""),
                "client_name": str(r["client_name"] or ""),
                "client_family": str(r["client_family"] or ""),
                "session_id": str(r["session_id"] or ""),
                "is_local": bool(r["is_local"]),
                "ok": bool(r["ok"]),
                "duration_ms": float(r["duration_ms"] or 0.0),
                "req_bytes": int(r["req_bytes"] or 0),
                "resp_bytes": int(r["resp_bytes"] or 0),
                "wire_bytes": int(r["wire_bytes"] or 0),
                "image_bytes": int(r["image_bytes"] or 0),
                "error_code": str(r["error_code"] or ""),
                "detail": str(r["detail"] or ""),
                "args_summary": str(r["args_summary"] or ""),
            }
            for r in rows[:cap]
        ]
        return out, truncated


_STORES_LOCK = threading.Lock()
_STORES: dict[str, McpAuditStore] = {}


def get_store(board_or_dir: Any) -> McpAuditStore:
    if isinstance(board_or_dir, (str, Path)):
        board_dir = board_or_dir
    else:
        board_dir = getattr(board_or_dir, "dir", None)
    if not board_dir:
        raise ValueError("board has no dir attribute")
    key = str(Path(board_dir).resolve())
    with _STORES_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = McpAuditStore(key)
            _STORES[key] = store
        return store


def close_all_stores() -> None:
    with _STORES_LOCK:
        stores = list(_STORES.values())
        _STORES.clear()
    for st in stores:
        st.close()


atexit.register(close_all_stores)
