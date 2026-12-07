"""Persistent SQLite WAL Operation & Audit Journal + Release Intelligence router for AllHarness Ops.

Open-source design lineage (per DEVELOPMENT-SPEC.md §2 & §4.3):
- Grafana Loki / OpenTelemetry Log Data Model (Apache-2.0): normalized severity (`ok`/`warn`/`err`),
  bounded facet labels (`source`, `project`, `actor`), lightweight summary rows + lazy detail fetch.
- SQLite WAL composite indexing (`(ts_epoch DESC, id DESC)`, `(project, id DESC)`, `(source, level, id DESC)`):
  strictly avoids full-table scans or `TEMP B-TREE` sorts on growing operation logs.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator

from . import mcp_audit

MAX_JOURNAL_ROWS = 50_000
_PRUNE_INTERVAL = 300
_SYNC_MIN_INTERVAL_SEC = 1.5

_NOISY_BOARD_EVENTS = frozenset({"hello", "beat", "heartbeat", "state_change"})
_READONLY_MCP_TOOLS = frozenset({
    "gateway_overview", "gateway_guide", "gateway_notices", "gateway_api_catalog",
    "board_summary", "board_metrics", "task_list", "task_get", "task_check",
    "locks_list", "events_query", "projects_list", "project_info", "context_pack",
    "context_index", "code_symbols", "fs_read", "fs_list", "fs_find", "fs_search",
    "git_status", "git_diff", "git_log", "git_show", "worktree_list", "worktree_diff", "worktree_advise", "worktree_radar",
    "env_diagnose", "gui_clients_status", "harness_list", "harness_matrix",
    "skills_search", "skill_get", "shared_context", "mcp_errors_list",
})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ops_journal_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ops_journal_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT UNIQUE,
    ts_epoch REAL NOT NULL,
    ts TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'console',
    category TEXT NOT NULL DEFAULT 'ops',
    level TEXT NOT NULL DEFAULT 'ok',
    action TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    task_id INTEGER,
    run_id INTEGER,
    duration_ms REAL NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_ops_j_id ON ops_journal_logs(id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_ts_id ON ops_journal_logs(ts_epoch DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_proj_id ON ops_journal_logs(project, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_src_lvl_id ON ops_journal_logs(source, level, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_src_id ON ops_journal_logs(source, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_lvl_id ON ops_journal_logs(level, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_j_actor_id ON ops_journal_logs(actor, id DESC);
"""

_LIST_COLS = (
    "id, ts_epoch, ts, source, category, level, action, project, "
    "actor, harness, task_id, run_id, duration_ms, summary"
)


def _fmt_ts(epoch: float | None = None) -> str:
    t = float(epoch) if epoch else time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def _norm_level(raw: Any, *, bad: bool = False) -> str:
    if bad:
        return "err"
    s = str(raw or "").strip().lower()
    if s in ("err", "error", "failed", "fail", "bad", "block"):
        return "err"
    if s in ("warn", "warning", "degraded", "rolled_back", "cancelled", "stale"):
        return "warn"
    return "ok"


def _board_event_summary(ev_type: str, actor: str, task_id: Any, payload: dict[str, Any]) -> tuple[str, str, str]:
    t = str(ev_type or "event").lower()
    lvl = "ok"
    proj = str(payload.get("project") or payload.get("projectKey") or "")
    if t == "claim":
        c_lvl = str(payload.get("conflictLevel") or "none").lower()
        if c_lvl in ("warn", "block"):
            lvl = "warn"
        sc = int(payload.get("scopeCount") or 0)
        msg = f"认领任务 #{task_id} ({payload.get('kind') or 'dev'} · {sc} 项范围)"
    elif t == "acquire":
        msg = f"获取独占文件锁 #{task_id} (P{payload.get('priority') or 5})"
    elif t in ("close", "release"):
        res = str(payload.get("result") or "done")
        if res in ("blocked", "abandoned", "failed"):
            lvl = "warn"
        msg = f"任务 #{task_id} 收工释放 ({res})"
    elif t == "handoff":
        msg = f"任务 #{task_id} 跨客户端交接 → {payload.get('to') or payload.get('assignee') or 'agent'}"
    elif t == "take":
        msg = f"接管任务 #{task_id}"
    elif t == "reap":
        lvl = "warn"
        msg = f"自动巡检收敛闲置/已完成任务 ({payload.get('autoDone') or payload.get('reason') or 1})"
    elif t == "worktree_update":
        msg = f"任务 #{task_id} 绑定隔离 Worktree"
    elif "security" in t or "deny" in t or "reject" in t:
        lvl = "err"
        msg = f"安全审计拦截: {t}"
    else:
        msg = f"协作事件 {t}" + (f" (#{task_id})" if task_id else "")
    return lvl, proj, mcp_audit.redact_text(msg, 260)


class OpsJournalStore:
    """Thread-safe SQLite WAL store using scoped connections (Windows tempdir cleanup safe)."""

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "ops-journal.db"
        self._db_lock = threading.RLock()
        self._writes = 0
        self._last_sync_mono = 0.0
        self._initialized = False
        self._ensure_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=8.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA busy_timeout=5000;")
            if not self._initialized:
                conn.executescript(_SCHEMA_SQL)
                conn.commit()
                self._initialized = True
            yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._db_lock, self._conn():
            pass

    def close(self) -> None:
        return

    @staticmethod
    def _get_meta_int(conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT value FROM ops_journal_meta WHERE key=?", (key,)).fetchone()
        return int(row["value"]) if row and str(row["value"]).isdigit() else 0

    @staticmethod
    def _set_meta_int(conn: sqlite3.Connection, key: str, val: int) -> None:
        conn.execute(
            "INSERT INTO ops_journal_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(int(val))),
        )

    def record(
        self,
        *,
        source: str = "console",
        category: str = "ops",
        level: str = "ok",
        action: str = "",
        project: str = "",
        actor: str = "",
        harness: str = "",
        task_id: int | None = None,
        run_id: int | None = None,
        duration_ms: float = 0.0,
        summary: str = "",
        detail: dict[str, Any] | str | None = None,
        ts_epoch: float | None = None,
        dedup_key: str | None = None,
    ) -> int:
        clean_summary = mcp_audit.redact_text(summary or action or "operation", 360)
        if isinstance(detail, dict):
            raw_detail = json.dumps(detail, ensure_ascii=False)
        elif detail:
            raw_detail = json.dumps({"detail": str(detail)}, ensure_ascii=False)
        else:
            raw_detail = "{}"
        clean_detail = mcp_audit.redact_text(raw_detail, 6000)
        now_ep = float(ts_epoch) if ts_epoch else time.time()
        ts_str = _fmt_ts(now_ep)
        norm_lvl = _norm_level(level)
        norm_src = str(source or "console").strip().lower()[:32] or "console"
        norm_proj = str(project or "").strip()[:80]
        norm_actor = str(actor or "operator").strip()[:80]
        norm_harness = str(harness or "").strip()[:48]
        tid = int(task_id) if task_id not in (None, "", 0) else None
        rid = int(run_id) if run_id not in (None, "", 0) else None

        with self._db_lock, self._conn() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO ops_journal_logs(
                    dedup_key, ts_epoch, ts, source, category, level, action, project,
                    actor, harness, task_id, run_id, duration_ms, summary, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_key,
                    now_ep,
                    ts_str,
                    norm_src,
                    str(category or "ops")[:32],
                    norm_lvl,
                    str(action or "")[:64],
                    norm_proj,
                    norm_actor,
                    norm_harness,
                    tid,
                    rid,
                    round(max(0.0, float(duration_ms or 0.0)), 2),
                    clean_summary,
                    clean_detail,
                ),
            )
            row_id = int(cur.lastrowid or 0)
            self._writes += 1
            if self._writes % _PRUNE_INTERVAL == 0:
                self._prune_locked(conn)
            conn.commit()
            return row_id

    @staticmethod
    def _prune_locked(conn: sqlite3.Connection) -> None:
        r = conn.execute("SELECT COUNT(*) AS c FROM ops_journal_logs").fetchone()
        cnt = int(r["c"] or 0) if r else 0
        if cnt <= MAX_JOURNAL_ROWS:
            return
        excess = cnt - MAX_JOURNAL_ROWS + 1000
        cut = conn.execute(
            "SELECT id FROM ops_journal_logs ORDER BY id ASC LIMIT 1 OFFSET ?", (excess,)
        ).fetchone()
        if cut:
            conn.execute("DELETE FROM ops_journal_logs WHERE id < ?", (int(cut["id"]),))

    def sync_external_sources(self, board: Any = None, *, force: bool = False) -> int:
        """Incrementally ingest high-signal Board audit events & MCP mutating/error logs into SQLite WAL."""
        now_m = time.monotonic()
        if not force and (now_m - self._last_sync_mono) < _SYNC_MIN_INTERVAL_SEC:
            return 0
        self._last_sync_mono = now_m
        ingested = 0

        with self._db_lock, self._conn() as conn:
            wm_board = self._get_meta_int(conn, "wm_board_event_id")
            wm_mcp = self._get_meta_int(conn, "wm_mcp_op_id")

        storage = getattr(board, "storage", None) if board is not None else None
        ev_rows = []
        if storage is not None and hasattr(storage, "conn") and hasattr(storage, "_db_lock"):
            try:
                with storage._db_lock:
                    if wm_board == 0:
                        ev_rows = storage.conn.execute(
                            "SELECT e.id, e.event_type, e.task_id, e.run_id, e.actor, e.payload_json, e.created_at, "
                            "COALESCE(t.project, '') AS task_project "
                            "FROM events e LEFT JOIN tasks t ON e.task_id = t.id "
                            "ORDER BY e.id DESC LIMIT 220"
                        ).fetchall()
                        ev_rows = list(reversed(ev_rows))
                    else:
                        ev_rows = storage.conn.execute(
                            "SELECT e.id, e.event_type, e.task_id, e.run_id, e.actor, e.payload_json, e.created_at, "
                            "COALESCE(t.project, '') AS task_project "
                            "FROM events e LEFT JOIN tasks t ON e.task_id = t.id "
                            "WHERE e.id > ? ORDER BY e.id ASC LIMIT 200",
                            (wm_board,),
                        ).fetchall()
            except Exception:
                ev_rows = []

        mcp_db = self.state_dir / "mcp-logs.db"
        mcp_rows: list[sqlite3.Row] = []
        if mcp_db.is_file():
            try:
                mconn = sqlite3.connect(str(mcp_db), timeout=3.0)
                mconn.row_factory = sqlite3.Row
                try:
                    if wm_mcp == 0:
                        mcp_rows = mconn.execute(
                            "SELECT id, op_id, ts_epoch, ts, category, tool, action, project, path, "
                            "actor, client_name, ok, duration_ms, args_summary, detail "
                            "FROM mcp_op_logs ORDER BY id DESC LIMIT 180"
                        ).fetchall()
                        mcp_rows = list(reversed(mcp_rows))
                    else:
                        mcp_rows = mconn.execute(
                            "SELECT id, op_id, ts_epoch, ts, category, tool, action, project, path, "
                            "actor, client_name, ok, duration_ms, args_summary, detail "
                            "FROM mcp_op_logs WHERE id > ? ORDER BY id ASC LIMIT 180",
                            (wm_mcp,),
                        ).fetchall()
                finally:
                    mconn.close()
            except Exception:
                mcp_rows = []

        if not ev_rows and not mcp_rows:
            return 0

        with self._db_lock, self._conn() as conn:
            if ev_rows:
                max_ev_id = wm_board
                for er in ev_rows:
                    eid = int(er["id"])
                    if eid > max_ev_id:
                        max_ev_id = eid
                    ev_type = str(er["event_type"] or "").strip()
                    if ev_type.lower() in _NOISY_BOARD_EVENTS:
                        continue
                    try:
                        pl = json.loads(er["payload_json"] or "{}")
                        if not isinstance(pl, dict):
                            pl = {}
                    except Exception:
                        pl = {}
                    lvl, pl_proj, summary = _board_event_summary(
                        ev_type, str(er["actor"] or ""), er["task_id"], pl
                    )
                    proj = pl_proj or str(er["task_project"] or "")
                    harness = str(pl.get("actorHarness") or pl.get("taskHarness") or "")
                    ep = float(er["created_at"] or time.time())
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ops_journal_logs(
                            dedup_key, ts_epoch, ts, source, category, level, action, project,
                            actor, harness, task_id, run_id, duration_ms, summary, detail_json
                        ) VALUES (?, ?, ?, 'board', 'audit', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            f"board_ev:{eid}",
                            ep,
                            _fmt_ts(ep),
                            lvl,
                            ev_type[:64],
                            proj[:80],
                            str(er["actor"] or "board")[:80],
                            harness[:48],
                            er["task_id"],
                            er["run_id"],
                            summary,
                            mcp_audit.redact_text(json.dumps(pl, ensure_ascii=False), 4000),
                        ),
                    )
                    ingested += 1
                self._set_meta_int(conn, "wm_board_event_id", max_ev_id)

            if mcp_rows:
                max_mid = wm_mcp
                for mr in mcp_rows:
                    mid = int(mr["id"])
                    if mid > max_mid:
                        max_mid = mid
                    tool_name = str(mr["tool"] or "")
                    ok_flag = bool(mr["ok"])
                    if ok_flag and tool_name in _READONLY_MCP_TOOLS:
                        continue
                    ep = float(mr["ts_epoch"] or time.time())
                    src = "deploy" if "deploy" in tool_name else "mcp"
                    lvl = "ok" if ok_flag else "err"
                    act_str = f"{tool_name}" + (f" ({mr['action']})" if mr["action"] else "")
                    target_bit = f" · {mr['path']}" if mr["path"] else (f" · {mr['args_summary']}" if mr["args_summary"] else "")
                    summary = mcp_audit.redact_text(f"MCP {act_str}{target_bit}", 320)
                    det_obj = {
                        "opId": mr["op_id"],
                        "tool": tool_name,
                        "action": mr["action"],
                        "path": mr["path"],
                        "args": mr["args_summary"],
                        "detail": mr["detail"],
                    }
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ops_journal_logs(
                            dedup_key, ts_epoch, ts, source, category, level, action, project,
                            actor, harness, task_id, run_id, duration_ms, summary, detail_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                        """,
                        (
                            f"mcp_op:{mid}",
                            ep,
                            str(mr["ts"] or _fmt_ts(ep)),
                            src,
                            str(mr["category"] or "mcp")[:32],
                            lvl,
                            tool_name[:64],
                            str(mr["project"] or "")[:80],
                            str(mr["actor"] or "mcp")[:80],
                            str(mr["client_name"] or "mcp")[:48],
                            round(float(mr["duration_ms"] or 0.0), 2),
                            summary,
                            mcp_audit.redact_text(json.dumps(det_obj, ensure_ascii=False), 4000),
                        ),
                    )
                    ingested += 1
                self._set_meta_int(conn, "wm_mcp_op_id", max_mid)
            conn.commit()
        return ingested

    def query(
        self,
        *,
        project: str = "",
        source: str = "",
        level: str = "",
        actor: str = "",
        q: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        p = max(1, int(page or 1))
        ps = max(5, min(100, int(page_size or 20)))

        clauses: list[str] = []
        params: list[Any] = []
        if project and project != "all":
            clauses.append("project = ?")
            params.append(project)
        if source and source != "all":
            clauses.append("source = ?")
            params.append(source)
        if level and level != "all":
            clauses.append("level = ?")
            params.append(level)
        if actor and actor != "all":
            clauses.append("actor = ?")
            params.append(actor)
        q_clean = str(q or "").strip()
        if q_clean:
            like = f"%{q_clean}%"
            clauses.append("(summary LIKE ? OR actor LIKE ? OR action LIKE ? OR project LIKE ?)")
            params.extend([like, like, like, like])

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        offset = (p - 1) * ps
        day_cutoff = time.time() - 86400.0

        with self._db_lock, self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS c FROM ops_journal_logs {where_sql}", params
            ).fetchone()
            total = int(total_row["c"] or 0) if total_row else 0
            pages = max(1, (total + ps - 1) // ps)
            if p > pages:
                p = pages
                offset = (p - 1) * ps

            rows = conn.execute(
                f"SELECT {_LIST_COLS} FROM ops_journal_logs {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, ps, offset],
            ).fetchall()

            stat_row = conn.execute(
                "SELECT "
                "COUNT(*) AS all_cnt, "
                "SUM(CASE WHEN ts_epoch >= ? THEN 1 ELSE 0 END) AS day_cnt, "
                "SUM(CASE WHEN level = 'ok' THEN 1 ELSE 0 END) AS ok_cnt, "
                "SUM(CASE WHEN level = 'warn' THEN 1 ELSE 0 END) AS warn_cnt, "
                "SUM(CASE WHEN level = 'err' THEN 1 ELSE 0 END) AS err_cnt, "
                "SUM(CASE WHEN source IN ('deploy', 'lifecycle') THEN 1 ELSE 0 END) AS dep_cnt "
                "FROM ops_journal_logs",
                (day_cutoff,),
            ).fetchone()

            proj_rows = conn.execute(
                "SELECT DISTINCT project FROM ops_journal_logs WHERE project != '' ORDER BY project ASC LIMIT 40"
            ).fetchall()
            src_rows = conn.execute(
                "SELECT DISTINCT source FROM ops_journal_logs WHERE source != '' ORDER BY source ASC LIMIT 20"
            ).fetchall()
            act_rows = conn.execute(
                "SELECT DISTINCT actor FROM ops_journal_logs WHERE actor != '' ORDER BY actor ASC LIMIT 40"
            ).fetchall()

        items = [
            {
                "id": int(r["id"]),
                "tsEpoch": float(r["ts_epoch"] or 0.0),
                "ts": str(r["ts"] or ""),
                "source": str(r["source"] or "console"),
                "category": str(r["category"] or "ops"),
                "level": str(r["level"] or "ok"),
                "action": str(r["action"] or ""),
                "project": str(r["project"] or ""),
                "actor": str(r["actor"] or ""),
                "harness": str(r["harness"] or ""),
                "taskId": r["task_id"],
                "runId": r["run_id"],
                "durationMs": float(r["duration_ms"] or 0.0),
                "summary": str(r["summary"] or ""),
            }
            for r in rows
        ]
        return {
            "ok": True,
            "items": items,
            "total": total,
            "page": p,
            "pageSize": ps,
            "pages": pages,
            "stats": {
                "allCount": int((stat_row["all_cnt"] if stat_row else 0) or 0),
                "todayCount": int((stat_row["day_cnt"] if stat_row else 0) or 0),
                "okCount": int((stat_row["ok_cnt"] if stat_row else 0) or 0),
                "warnCount": int((stat_row["warn_cnt"] if stat_row else 0) or 0),
                "errCount": int((stat_row["err_cnt"] if stat_row else 0) or 0),
                "deployCount": int((stat_row["dep_cnt"] if stat_row else 0) or 0),
            },
            "facets": {
                "projects": [str(r["project"]) for r in proj_rows if r["project"]],
                "sources": [str(r["source"]) for r in src_rows if r["source"]],
                "actors": [str(r["actor"]) for r in act_rows if r["actor"]],
            },
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def get_detail(self, log_id: int) -> dict[str, Any] | None:
        lid = int(log_id or 0)
        if lid <= 0:
            return None
        with self._db_lock, self._conn() as conn:
            row = conn.execute(
                f"SELECT {_LIST_COLS}, detail_json FROM ops_journal_logs WHERE id=?", (lid,)
            ).fetchone()
        if not row:
            return None
        try:
            det = json.loads(row["detail_json"] or "{}")
        except Exception:
            det = {"raw": str(row["detail_json"] or "")}
        return {
            "id": int(row["id"]),
            "tsEpoch": float(row["ts_epoch"] or 0.0),
            "ts": str(row["ts"] or ""),
            "source": str(row["source"] or "console"),
            "category": str(row["category"] or "ops"),
            "level": str(row["level"] or "ok"),
            "action": str(row["action"] or ""),
            "project": str(row["project"] or ""),
            "actor": str(row["actor"] or ""),
            "harness": str(row["harness"] or ""),
            "taskId": row["task_id"],
            "runId": row["run_id"],
            "durationMs": float(row["duration_ms"] or 0.0),
            "summary": str(row["summary"] or ""),
            "detail": det,
        }


_STORES_LOCK = threading.Lock()
_STORES: dict[str, OpsJournalStore] = {}


def get_store(board: Any) -> OpsJournalStore:
    state_dir = Path(getattr(board, "dir", None) or (Path(__file__).resolve().parents[2] / "var" / "board"))
    key = str(state_dir.resolve())
    with _STORES_LOCK:
        st = _STORES.get(key)
        if st is None:
            st = OpsJournalStore(state_dir)
            _STORES[key] = st
        return st


def record_ops_event(board: Any, **kwargs: Any) -> int:
    """Safe helper for external modules (e.g. ManagedDeployManager) to record into OpsJournalStore."""
    if board is None:
        return 0
    try:
        return get_store(board).record(**kwargs)
    except Exception:
        return 0


def _json_resp(status: int, obj: dict[str, Any]):
    encoded = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return (
        status,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
        },
        encoded,
    )


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key)
    return str(vals[0] if vals else default)


def _int_q(query: dict[str, list[str]], key: str, default: int = 0) -> int:
    try:
        return int(_q(query, key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _parse_body(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _dispatch_release_intel(
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    auth: dict[str, Any],
    board: Any,
):
    role = str(auth.get("role") or "")
    if not role:
        return _json_resp(403, {"ok": False, "error": "需要登录授权后访问发布智能中心"})
    try:
        from deploy_queue import managed as managed_mod
    except ImportError:
        return _json_resp(200, {"ok": False, "available": False, "error": "宿主 deploy_queue 模块未启用（独立运行模式）"})

    mgr = managed_mod.get_managed_manager(board=board)
    scoped_proj = str(auth.get("project") or "") if role == "project" else ""

    if method in ("GET", "HEAD"):
        if route == "/_board/api/release-intel/runs":
            proj = scoped_proj or _q(query, "project", _q(query, "projectKey", ""))
            res = mgr.query_history(
                project_key=proj,
                status=_q(query, "status", ""),
                mode=_q(query, "mode", ""),
                q=_q(query, "q", ""),
                page=_int_q(query, "page", 1),
                page_size=_int_q(query, "pageSize", 10),
            )
            res["dora"] = mgr.dora_metrics(proj, window_days=_int_q(query, "days", 30))
            return _json_resp(200, res)

        if route == "/_board/api/release-intel/run-detail":
            rid = _int_q(query, "id", 0)
            detail = mgr.get_run_detail(rid, log_lines=_int_q(query, "lines", 200))
            if not detail:
                return _json_resp(404, {"ok": False, "error": f"未找到发布记录 #{rid}"})
            if scoped_proj and detail.get("projectKey") != scoped_proj:
                return _json_resp(403, {"ok": False, "error": "项目令牌无权查看其它项目发布详情"})
            return _json_resp(200, {"ok": True, "run": detail})

        if route == "/_board/api/release-intel/preflight":
            proj = scoped_proj or _q(query, "project", _q(query, "projectKey", ""))
            if not proj:
                return _json_resp(400, {"ok": False, "error": "缺少 project 参数"})
            return _json_resp(200, mgr.preflight_check(proj, requester_agent=_q(query, "agent", "")))

        if route == "/_board/api/release-intel/dora":
            proj = scoped_proj or _q(query, "project", _q(query, "projectKey", ""))
            return _json_resp(200, {"ok": True, "projectKey": proj, "dora": mgr.dora_metrics(proj, window_days=_int_q(query, "days", 30))})

    if method == "POST" and route == "/_board/api/release-intel/rollback":
        if role != "operator":
            return _json_resp(403, {"ok": False, "error": "执行回滚需要 operator 权限"})
        payload = _parse_body(body)
        proj = str(payload.get("projectKey") or payload.get("project") or "").strip()
        if not proj:
            return _json_resp(400, {"ok": False, "error": "缺少 projectKey"})
        res = mgr.trigger(
            proj,
            agent=str(payload.get("agent") or "operator"),
            task_id=payload.get("taskId"),
            note=str(payload.get("note") or "控制台一键回滚"),
            mode="rollback",
            dry_run=bool(payload.get("dryRun", False)),
            idempotency_key=str(payload.get("idempotencyKey") or ""),
        )
        return _json_resp(200 if res.get("ok") else 400, res)

    return _json_resp(404, {"ok": False, "error": "unknown release-intel endpoint"})


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
):
    if route == "/_board/api/release-intel" or route.startswith("/_board/api/release-intel/"):
        return _dispatch_release_intel(method, route, query, body, auth, board)

    if route != "/_board/api/ops-logs" and not route.startswith("/_board/api/ops-logs/"):
        return None

    role = str(auth.get("role") or "")
    if not role:
        return _json_resp(403, {"ok": False, "error": "需要登录授权后访问操作审计日志"})

    store = get_store(board)
    scoped_proj = str(auth.get("project") or "") if role == "project" else ""

    if method in ("GET", "HEAD") and route == "/_board/api/ops-logs":
        force_sync = _q(query, "sync", "0").lower() in ("1", "true", "yes")
        store.sync_external_sources(board, force=force_sync)
        proj = scoped_proj or _q(query, "project", "")
        res = store.query(
            project=proj,
            source=_q(query, "source", ""),
            level=_q(query, "level", ""),
            actor=_q(query, "actor", ""),
            q=_q(query, "q", ""),
            page=_int_q(query, "page", 1),
            page_size=_int_q(query, "pageSize", 20),
        )
        return _json_resp(200, res)

    if method in ("GET", "HEAD") and route == "/_board/api/ops-logs/detail":
        lid = _int_q(query, "id", 0)
        item = store.get_detail(lid)
        if not item:
            return _json_resp(404, {"ok": False, "error": f"未找到日志记录 #{lid}"})
        if scoped_proj and item.get("project") and item.get("project") != scoped_proj:
            return _json_resp(403, {"ok": False, "error": "项目令牌无权访问其它项目日志详情"})
        return _json_resp(200, {"ok": True, "item": item})

    if method == "POST" and route == "/_board/api/ops-logs/record":
        if role not in ("operator", "project"):
            return _json_resp(403, {"ok": False, "error": "仅 operator 或项目会话可写入操作日志"})
        payload = _parse_body(body)
        summary = str(payload.get("summary") or payload.get("message") or "").strip()
        if not summary:
            return _json_resp(400, {"ok": False, "error": "summary 不能为空"})
        proj = scoped_proj or str(payload.get("project") or "").strip()
        lvl = _norm_level(payload.get("level"), bad=bool(payload.get("bad", False)))
        row_id = store.record(
            source=str(payload.get("source") or "console"),
            category=str(payload.get("category") or "ui"),
            level=lvl,
            action=str(payload.get("action") or "ui_op"),
            project=proj,
            actor=str(payload.get("actor") or "gateway-operator"),
            harness=str(payload.get("harness") or "console"),
            task_id=payload.get("taskId"),
            run_id=payload.get("runId"),
            duration_ms=float(payload.get("durationMs") or 0.0),
            summary=summary,
            detail=payload.get("detail") if isinstance(payload.get("detail"), dict) else None,
        )
        return _json_resp(200, {"ok": True, "id": row_id})

    return _json_resp(405, {"ok": False, "error": "不支持的操作日志路由或方法"})
