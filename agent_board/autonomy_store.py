"""SQLite WAL durable state, DAG validation, scope conflict & lease store for Autonomy Engine.

Zero third-party dependencies (Python 3.11+ stdlib only).
Lock discipline: ``storage._db_lock`` is strictly leaf-most; never call external
subsystems (Board, AgentMesh, Worktree, EvidenceLedger, RuntimeRequests, StreamBus)
from inside any function in this module.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
from pathlib import PurePosixPath
import re
import sqlite3
import threading
import time
from typing import Any, Callable
import uuid

MAX_NODES_PER_MISSION = 64

LEGAL_MISSION_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"queued", "running", "paused", "cancelled", "failed", "interrupted"}),
    "running": frozenset({"running", "paused", "completed", "failed", "cancelled", "interrupted"}),
    "paused": frozenset({"paused", "running", "cancelled", "failed"}),
    "interrupted": frozenset({"interrupted", "running", "paused", "cancelled", "failed"}),
    "completed": frozenset({"completed"}),
    "failed": frozenset({"failed", "running", "cancelled"}),
    "cancelled": frozenset({"cancelled"}),
}

LEGAL_NODE_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"pending", "ready", "skipped", "cancelled", "failed"}),
    "ready": frozenset({"ready", "claimed", "running", "skipped", "cancelled", "failed", "waiting_gate"}),
    "claimed": frozenset({"claimed", "ready", "verifying", "reviewing", "completed", "failed", "cancelled", "interrupted", "waiting_gate"}),
    "running": frozenset({"running", "verifying", "reviewing", "rework", "ready", "completed", "failed", "cancelled", "interrupted", "waiting_gate"}),
    "verifying": frozenset({"verifying", "reviewing", "rework", "ready", "completed", "failed", "cancelled", "interrupted", "waiting_gate"}),
    "reviewing": frozenset({"reviewing", "pending", "rework", "ready", "completed", "failed", "cancelled", "interrupted", "waiting_gate"}),
    "rework": frozenset({"rework", "ready", "running", "waiting_gate", "failed", "cancelled"}),
    "waiting_gate": frozenset({"waiting_gate", "ready", "running", "skipped", "failed", "cancelled"}),
    "interrupted": frozenset({"interrupted", "ready", "skipped", "failed", "cancelled"}),
    "completed": frozenset({"rework"}),
    "skipped": frozenset({"skipped"}),
    "failed": frozenset({"failed", "ready", "skipped", "cancelled"}),
    "cancelled": frozenset({"cancelled"}),
}

TERMINAL_MISSION_STATUSES = frozenset({"completed", "failed", "cancelled"})
TERMINAL_NODE_STATUSES = frozenset({"completed", "skipped", "failed", "cancelled"})
ACTIVE_NODE_STATUSES = frozenset({"claimed", "running", "verifying", "reviewing"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS autonomy_missions (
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
);
CREATE INDEX IF NOT EXISTS idx_autonomy_missions_status_updated ON autonomy_missions(status, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_autonomy_missions_project_updated ON autonomy_missions(project, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS autonomy_nodes (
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
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_autonomy_nodes_mission_key ON autonomy_nodes(mission_id, node_key);
CREATE INDEX IF NOT EXISTS idx_autonomy_nodes_sched ON autonomy_nodes(mission_id, status, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_autonomy_nodes_lease ON autonomy_nodes(status, lease_expires_at);

CREATE TABLE IF NOT EXISTS autonomy_blackboard (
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
);
CREATE INDEX IF NOT EXISTS idx_autonomy_bb_mission_id ON autonomy_blackboard(mission_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_autonomy_bb_mission_type ON autonomy_blackboard(mission_id, entry_type, id DESC);

CREATE TABLE IF NOT EXISTS autonomy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    node_key TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_autonomy_ev_mission_id ON autonomy_events(mission_id, id DESC);
"""

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?([A-Za-z0-9._-]{12,})['\"]?"),
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def redact_secrets(text: str) -> str:
    s = str(text or "")
    try:
        from .chat_chain_store import redact_text
        s = redact_text(s)
    except Exception:
        pass
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 2:
            s = pat.sub(lambda m: f"{m.group(1)}=[REDACTED]", s)
        else:
            s = pat.sub("[REDACTED]", s)
    return s


def _jload(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw:
        return default() if callable(default) else default
    try:
        val = json.loads(str(raw))
        expected = type(default() if callable(default) else default)
        return val if isinstance(val, expected) else (default() if callable(default) else default)
    except Exception:
        return default() if callable(default) else default


def _jdump(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def normalize_scope_path(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    if not s:
        return ""
    if _CTRL_CHARS_RE.search(s):
        raise ValueError("scope 路径包含非法控制字符")
    if _DRIVE_PREFIX_RE.match(s) or s.startswith("/"):
        raise ValueError(f"scope 必须为相对路径: {s}")
    parts = [p for p in PurePosixPath(s).parts if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"scope 禁止目录穿越 (..): {s}")
    norm = "/".join(parts)
    if norm in ("", "."):
        return "."
    return norm


def normalize_scope_list(raw_scope: Any) -> list[str]:
    if isinstance(raw_scope, str):
        raw_items = [x.strip() for x in raw_scope.split(",") if x.strip()]
    elif isinstance(raw_scope, (list, tuple)):
        raw_items = [str(x or "").strip() for x in raw_scope if str(x or "").strip()]
    else:
        raw_items = []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items[:40]:
        norm = normalize_scope_path(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def scopes_overlap(scope_a: list[str], scope_b: list[str]) -> bool:
    """Return True if two normalized relative path lists overlap (exact or prefix containment)."""
    if not scope_a or not scope_b:
        return False
    for a in scope_a:
        if a == ".":
            return True
        a_dir = a.rstrip("/") + "/"
        for b in scope_b:
            if b == ".":
                return True
            b_dir = b.rstrip("/") + "/"
            if a == b or b.startswith(a_dir) or a.startswith(b_dir):
                return True
    return False


def validate_dag_nodes(
    raw_nodes: list[dict[str, Any]],
    *,
    existing_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Validate DAG nodes (uniqueness, dependency refs, Kahn acyclicity) and compute critical-path depth."""
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ValueError("nodes 不能为空")
    existing = set(existing_keys or ())
    if len(existing) + len(raw_nodes) > MAX_NODES_PER_MISSION:
        raise ValueError(f"单个 Mission 节点总数不能超过 {MAX_NODES_PER_MISSION}")

    parsed: list[dict[str, Any]] = []
    new_keys: set[str] = set()
    for idx, item in enumerate(raw_nodes):
        if not isinstance(item, dict):
            raise ValueError(f"nodes[{idx}] 必须为对象")
        key = str(item.get("key") or item.get("nodeKey") or item.get("id") or f"n{idx + 1}").strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key):
            raise ValueError(f"无效节点 key: {key!r}")
        if key in new_keys or key in existing:
            raise ValueError(f"重复节点 key: {key}")
        new_keys.add(key)

        spec = str(item.get("spec") or item.get("prompt") or item.get("title") or "").strip()
        if not spec:
            raise ValueError(f"节点 {key} 缺少 spec/prompt")

        role = str(item.get("role") or "implement").strip().lower()
        if role not in ("research", "implement", "verify", "review", "integrate", "plan"):
            role = "implement"

        dmode = str(item.get("dispatchMode") or item.get("dispatch_mode") or "push").strip().lower()
        if dmode not in ("push", "pull", "auto"):
            dmode = "push"

        isolation = str(item.get("isolation") or "auto").strip().lower()
        if isolation not in ("auto", "shared", "worktree"):
            isolation = "auto"

        raw_deps = item.get("dependsOn") if isinstance(item.get("dependsOn"), list) else []
        deps = [str(d).strip() for d in raw_deps if str(d or "").strip()]
        if key in deps:
            raise ValueError(f"节点 {key} 不能依赖自身")

        scope = normalize_scope_list(item.get("scope"))
        raw_cmds = item.get("verifyCmds") if isinstance(item.get("verifyCmds"), list) else []
        verify_cmds = [str(c).strip()[:500] for c in raw_cmds if str(c or "").strip()][:10]
        review_pol = item.get("reviewPolicy") if isinstance(item.get("reviewPolicy"), dict) else {}

        parsed.append({
            "key": key,
            "title": str(item.get("title") or key)[:160],
            "role": role,
            "dispatchMode": dmode,
            "harness": str(item.get("harness") or "auto").strip()[:64] or "auto",
            "model": str(item.get("model") or "").strip()[:128],
            "effort": str(item.get("effort") or "").strip()[:32],
            "permissionMode": str(item.get("permissionMode") or ("read-only" if role in ("research", "review", "plan") else "workspace-write")).strip()[:32],
            "isolation": isolation,
            "priority": max(-100, min(100, int(item.get("priority") or 0))),
            "dependsOn": list(dict.fromkeys(deps)),
            "scope": scope,
            "verifyCmds": verify_cmds,
            "spec": spec[:12000],
            "reviewPolicy": review_pol,
            "maxRetries": max(0, min(5, int(item.get("maxRetries", 1)))),
            "maxReworkRounds": max(0, min(5, int(item.get("maxReworkRounds", 2)))),
        })

    all_keys = existing | new_keys
    indegree: dict[str, int] = {n["key"]: 0 for n in parsed}
    adj: dict[str, list[str]] = {n["key"]: [] for n in parsed}
    for n in parsed:
        k = n["key"]
        for dep in n["dependsOn"]:
            if dep not in all_keys:
                raise ValueError(f"节点 {k} 依赖了不存在的节点 {dep}")
            if dep in new_keys:
                indegree[k] += 1
                adj[dep].append(k)

    q: deque[str] = deque([k for k, deg in indegree.items() if deg == 0])
    topo: list[str] = []
    while q:
        cur = q.popleft()
        topo.append(cur)
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                q.append(nxt)

    if len(topo) != len(parsed):
        raise ValueError("DAG 存在循环依赖 (cycle detected)")

    depths: dict[str, int] = {k: 1 for k in topo}
    for cur in reversed(topo):
        if adj[cur]:
            depths[cur] = 1 + max(depths[nxt] for nxt in adj[cur])
    return parsed, depths


def ensure_schema(storage: Any) -> None:
    if storage is None or not hasattr(storage, "conn"):
        return
    if getattr(storage, "_autonomy_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_autonomy_schema_ready", False):
            return
        for stmt in _SCHEMA_SQL.split(";"):
            s = stmt.strip()
            if s:
                storage.conn.execute(s)
        storage.conn.commit()
        try:
            setattr(storage, "_autonomy_schema_ready", True)
        except Exception:
            pass


def increment_mission_metric(storage: Any, mission_id: str, key: str, delta: int = 1) -> None:
    """Atomically increment a single counter in autonomy_missions.metrics_json."""
    ensure_schema(storage)
    now = time.time()
    mid = str(mission_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute("SELECT metrics_json FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
            if row is None:
                storage.conn.rollback()
                return
            metrics = _jload(row["metrics_json"], dict)
            metrics[key] = int(metrics.get(key) or 0) + int(delta)
            storage.conn.execute(
                "UPDATE autonomy_missions SET metrics_json = ?, updated_at = ? WHERE id = ?",
                (_jdump(metrics), now, mid),
            )
            storage.conn.commit()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise


def _row_to_mission(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "title": row["title"],
        "goal": row["goal"],
        "project": row["project"],
        "status": row["status"],
        "strategy": row["strategy"],
        "createdBy": row["created_by"],
        "generation": int(row["generation"] or 1),
        "budget": _jload(row["budget_json"], dict),
        "policy": _jload(row["policy_json"], dict),
        "metrics": _jload(row["metrics_json"], dict),
        "summary": row["summary"],
        "error": row["error"],
        "createdAt": float(row["created_at"] or 0.0),
        "updatedAt": float(row["updated_at"] or 0.0),
        "startedAt": float(row["started_at"]) if row["started_at"] else None,
        "finishedAt": float(row["finished_at"]) if row["finished_at"] else None,
    }


def _row_to_node(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "missionId": row["mission_id"],
        "key": row["node_key"],
        "title": row["title"],
        "role": row["role"],
        "dispatchMode": row["dispatch_mode"],
        "harness": row["harness"],
        "model": row["model"],
        "effort": row["effort"],
        "permissionMode": row["permission_mode"],
        "isolation": row["isolation"],
        "priority": int(row["priority"] or 0),
        "dependsOn": _jload(row["depends_on_json"], list),
        "scope": _jload(row["scope_json"], list),
        "verifyCmds": _jload(row["verify_cmds_json"], list),
        "spec": row["spec"],
        "reviewPolicy": _jload(row["review_policy_json"], dict),
        "status": row["status"],
        "assignedAgent": row["assigned_agent"],
        "boardTaskId": int(row["board_task_id"] or 0),
        "dispatchId": row["dispatch_id"],
        "worktreePath": row["worktree_path"],
        "gateRequestId": row["gate_request_id"],
        "fenceToken": int(row["fence_token"] or 0),
        "leaseOwner": row["lease_owner"],
        "leaseExpiresAt": float(row["lease_expires_at"] or 0.0),
        "attempt": int(row["attempt"] or 0),
        "maxRetries": int(row["max_retries"]) if row["max_retries"] is not None else 1,
        "reworkRound": int(row["rework_round"] or 0),
        "maxReworkRounds": int(row["max_rework_rounds"]) if row["max_rework_rounds"] is not None else 2,
        "lastErrorHash": row["last_error_hash"],
        "consecutiveSameErr": int(row["consecutive_same_err"] or 0),
        "outputSummary": row["output_summary"],
        "result": _jload(row["result_json"], dict),
        "error": row["error"],
        "createdAt": float(row["created_at"] or 0.0),
        "updatedAt": float(row["updated_at"] or 0.0),
        "startedAt": float(row["started_at"]) if row["started_at"] else None,
        "finishedAt": float(row["finished_at"]) if row["finished_at"] else None,
    }


def _row_to_blackboard(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "missionId": row["mission_id"],
        "nodeKey": row["node_key"],
        "author": row["author"],
        "entryType": row["entry_type"],
        "topic": row["topic"],
        "confidence": row["confidence"],
        "body": row["body"],
        "refs": _jload(row["refs_json"], list),
        "provenance": row["provenance"],
        "createdAt": float(row["created_at"] or 0.0),
    }


def _row_to_event(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "missionId": row["mission_id"],
        "nodeKey": row["node_key"],
        "eventType": row["event_type"],
        "actor": row["actor"],
        "detail": _jload(row["detail_json"], dict),
        "createdAt": float(row["created_at"] or 0.0),
    }


def create_mission(
    storage: Any,
    *,
    title: str,
    goal: str,
    project: str,
    nodes: list[dict[str, Any]],
    strategy: str = "hybrid_dag",
    created_by: str = "operator",
    budget: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    auto_start: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ensure_schema(storage)
    parsed_nodes, _ = validate_dag_nodes(nodes)
    mid = "msn_" + uuid.uuid4().hex[:10]
    now = time.time()
    init_status = "running" if auto_start else "queued"
    started_at = now if auto_start else None

    b_cfg = dict(budget or {})
    clean_budget = {
        "maxParallel": max(1, min(8, int(b_cfg.get("maxParallel", 4)))),
        "maxTotalDispatches": max(1, min(100, int(b_cfg.get("maxTotalDispatches", 24)))),
        "missionTimeoutSec": max(30, min(14400, int(b_cfg.get("missionTimeoutSec", 3600)))),
        "defaultLeaseSec": max(30, min(1800, int(b_cfg.get("defaultLeaseSec", 300)))),
    }
    p_cfg = dict(policy or {})
    clean_policy = {
        "autoFallback": bool(p_cfg.get("autoFallback", True)),
        "autoIntegrateWorktree": bool(p_cfg.get("autoIntegrateWorktree", True)),
        "autoResumeOnBoot": bool(p_cfg.get("autoResumeOnBoot", False)),
    }
    metrics = {"totalDispatches": 0, "autoRecoveries": 0, "reworkCount": 0}

    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """INSERT INTO autonomy_missions(
                       id, title, goal, project, status, strategy, created_by, generation,
                       budget_json, policy_json, metrics_json, summary, error,
                       created_at, updated_at, started_at, finished_at
                   ) VALUES(?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, '', '', ?, ?, ?, NULL)""",
                (
                    mid, str(title or mid)[:160], str(goal or title)[:8000],
                    str(project or "default")[:120], init_status, str(strategy or "hybrid_dag")[:40],
                    str(created_by or "operator")[:80], _jdump(clean_budget), _jdump(clean_policy),
                    _jdump(metrics), now, now, started_at,
                ),
            )
            for n in parsed_nodes:
                nid = "nd_" + uuid.uuid4().hex[:10]
                node_status = "ready" if (auto_start and not n["dependsOn"]) else "pending"
                storage.conn.execute(
                    """INSERT INTO autonomy_nodes(
                           id, mission_id, node_key, title, role, dispatch_mode,
                           harness, model, effort, permission_mode, isolation, priority,
                           depends_on_json, scope_json, verify_cmds_json, spec, review_policy_json,
                           status, max_retries, max_rework_rounds, created_at, updated_at
                       ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        nid, mid, n["key"], n["title"], n["role"], n["dispatchMode"],
                        n["harness"], n["model"], n["effort"], n["permissionMode"], n["isolation"], n["priority"],
                        _jdump(n["dependsOn"]), _jdump(n["scope"]), _jdump(n["verifyCmds"]), n["spec"],
                        _jdump(n["reviewPolicy"]), node_status, n["maxRetries"], n["maxReworkRounds"], now, now,
                    ),
                )
            storage.conn.execute(
                """INSERT INTO autonomy_events(mission_id, node_key, event_type, actor, detail_json, created_at)
                   VALUES(?, '', 'mission_created', ?, ?, ?)""",
                (mid, str(created_by or "operator")[:80], _jdump({"nodes": len(parsed_nodes), "autoStart": auto_start}), now),
            )
            m_row = storage.conn.execute("SELECT * FROM autonomy_missions WHERE id = ?", (mid,)).fetchone()
            n_rows = storage.conn.execute(
                "SELECT * FROM autonomy_nodes WHERE mission_id = ? ORDER BY created_at ASC", (mid,)
            ).fetchall()
    return _row_to_mission(m_row) or {}, [x for x in (_row_to_node(r) for r in n_rows) if x]


def get_mission(storage: Any, mission_id: str) -> dict[str, Any] | None:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM autonomy_missions WHERE id = ? LIMIT 1", (str(mission_id),)).fetchone()
    return _row_to_mission(row)


def list_missions(
    storage: Any,
    *,
    status: str = "",
    project: str = "",
    limit: int = 30,
    offset: int = 0,
    stable_order: bool = False,
    after_created_at: float | None = None,
    after_id: str = "",
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    clauses: list[str] = []
    args: list[Any] = []
    if status:
        clauses.append("status = ?")
        args.append(str(status).strip())
    if project:
        clauses.append("project = ?")
        args.append(str(project).strip())
    use_keyset = bool(stable_order and after_created_at is not None)
    if use_keyset:
        clauses.append("(created_at > ? OR (created_at = ? AND id > ?))")
        args.extend([float(after_created_at), float(after_created_at), str(after_id or "")])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    lim = max(1, min(500, int(limit or 30)))
    order_sql = "created_at ASC, id ASC" if stable_order else "updated_at DESC, id DESC"
    if use_keyset:
        args.append(lim)
        sql = f"SELECT * FROM autonomy_missions {where} ORDER BY {order_sql} LIMIT ?"
    else:
        off = max(0, int(offset or 0))
        args.extend([lim, off])
        sql = f"SELECT * FROM autonomy_missions {where} ORDER BY {order_sql} LIMIT ? OFFSET ?"
    with storage._db_lock:
        rows = storage.conn.execute(sql, args).fetchall()
    return [m for m in (_row_to_mission(r) for r in rows) if m]


def list_nodes(storage: Any, mission_id: str) -> list[dict[str, Any]]:
    ensure_schema(storage)
    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT * FROM autonomy_nodes WHERE mission_id = ? ORDER BY priority DESC, created_at ASC",
            (str(mission_id),),
        ).fetchall()
    return [n for n in (_row_to_node(r) for r in rows) if n]


def reopen_completed_node_atomic(
    storage: Any,
    *,
    node_id: str,
    error: str = "",
) -> dict[str, Any] | None:
    """Atomically reopen a completed node for rework in a single transaction."""
    ensure_schema(storage)
    now = time.time()
    nid = str(node_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
            if row is None or str(row["status"]) != "completed":
                storage.conn.rollback()
                return None
            cur_rw = int(row["rework_round"] or 0)
            max_rw = int(row["max_rework_rounds"]) if row["max_rework_rounds"] is not None else 2
            if cur_rw >= max_rw:
                storage.conn.rollback()
                return None
            storage.conn.execute(
                """UPDATE autonomy_nodes
                   SET status = 'ready', rework_round = ?, board_task_id = 0, error = ?,
                       last_error_hash = '', consecutive_same_err = 0, updated_at = ?
                   WHERE id = ? AND status = 'completed'""",
                (cur_rw + 1, str(error)[:500], now, nid),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated)


def get_node(storage: Any, node_id: str) -> dict[str, Any] | None:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (str(node_id),)).fetchone()
    return _row_to_node(row)


def get_node_by_key(storage: Any, mission_id: str, node_key: str) -> dict[str, Any] | None:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM autonomy_nodes WHERE mission_id = ? AND node_key = ? LIMIT 1",
            (str(mission_id), str(node_key)),
        ).fetchone()
    return _row_to_node(row)


def transition_mission(
    storage: Any,
    mission_id: str,
    *,
    status: str | None = None,
    summary: str | None = None,
    error: str | None = None,
    metrics: dict[str, Any] | None = None,
    bump_generation: bool = False,
) -> dict[str, Any]:
    ensure_schema(storage)
    now = time.time()
    mid = str(mission_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute("SELECT * FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
            if row is None:
                storage.conn.rollback()
                raise ValueError(f"mission {mid} 不存在")
            cur_st = str(row["status"])
            sets = ["updated_at = ?"]
            args: list[Any] = [now]
            if status is not None:
                nxt = str(status).strip()
                legal = LEGAL_MISSION_TRANSITIONS.get(cur_st, frozenset())
                if nxt not in legal:
                    storage.conn.rollback()
                    raise ValueError(f"illegal_mission_transition: {cur_st} -> {nxt}")
                sets.append("status = ?")
                args.append(nxt)
                if nxt == "running" and not row["started_at"]:
                    sets.append("started_at = ?")
                    args.append(now)
                if nxt in TERMINAL_MISSION_STATUSES:
                    sets.append("finished_at = ?")
                    args.append(now)
            if summary is not None:
                sets.append("summary = ?")
                args.append(str(summary)[:4000])
            if error is not None:
                sets.append("error = ?")
                args.append(str(error)[:1000])
            if metrics is not None:
                sets.append("metrics_json = ?")
                args.append(_jdump(metrics))
            if bump_generation:
                sets.append("generation = COALESCE(generation, 1) + 1")
            args.append(mid)
            storage.conn.execute(f"UPDATE autonomy_missions SET {', '.join(sets)} WHERE id = ?", args)
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_mission(updated) or {}


def insert_node(storage: Any, mission_id: str, node_spec: dict[str, Any]) -> dict[str, Any]:
    """Atomically validate against existing mission DAG and insert a new node mid-flight."""
    ensure_schema(storage)
    mid = str(mission_id)
    now = time.time()
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            m_row = storage.conn.execute("SELECT status FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
            if m_row is None:
                storage.conn.rollback()
                raise ValueError(f"mission {mid} 不存在")
            if str(m_row["status"]) in TERMINAL_MISSION_STATUSES:
                storage.conn.rollback()
                raise ValueError(f"mission {mid} 已终结 ({m_row['status']})，不能新增节点")
            existing_rows = storage.conn.execute(
                "SELECT node_key, status FROM autonomy_nodes WHERE mission_id = ?", (mid,)
            ).fetchall()
            existing_keys = {str(r["node_key"]) for r in existing_rows}
            done_keys = {str(r["node_key"]) for r in existing_rows if str(r["status"]) in ("completed", "skipped")}
            parsed, _ = validate_dag_nodes([node_spec], existing_keys=existing_keys)
            n = parsed[0]
            deps_met = all(d in done_keys for d in n["dependsOn"])
            init_st = "ready" if (m_row["status"] == "running" and deps_met) else "pending"
            nid = "nd_" + uuid.uuid4().hex[:10]
            storage.conn.execute(
                """INSERT INTO autonomy_nodes(
                       id, mission_id, node_key, title, role, dispatch_mode,
                       harness, model, effort, permission_mode, isolation, priority,
                       depends_on_json, scope_json, verify_cmds_json, spec, review_policy_json,
                       status, max_retries, max_rework_rounds, created_at, updated_at
                   ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    nid, mid, n["key"], n["title"], n["role"], n["dispatchMode"],
                    n["harness"], n["model"], n["effort"], n["permissionMode"], n["isolation"], n["priority"],
                    _jdump(n["dependsOn"]), _jdump(n["scope"]), _jdump(n["verifyCmds"]), n["spec"],
                    _jdump(n["reviewPolicy"]), init_st, n["maxRetries"], n["maxReworkRounds"], now, now,
                ),
            )
            storage.conn.execute("UPDATE autonomy_missions SET updated_at = ? WHERE id = ?", (now, mid))
            storage.conn.commit()
            row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(row) or {}


def update_node(
    storage: Any,
    node_id: str,
    *,
    expected_fence_token: int | None = None,
    **fields: Any,
) -> dict[str, Any]:
    ensure_schema(storage)
    allowed = {
        "status", "assigned_agent", "board_task_id", "dispatch_id", "worktree_path",
        "gate_request_id", "fence_token", "lease_owner", "lease_expires_at",
        "attempt", "rework_round", "last_error_hash", "consecutive_same_err",
        "output_summary", "result_json", "error", "started_at", "finished_at",
    }
    now = time.time()
    nid = str(node_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
            if row is None:
                storage.conn.rollback()
                raise ValueError(f"node {nid} 不存在")
            if expected_fence_token is not None and int(row["fence_token"] or 0) != int(expected_fence_token):
                storage.conn.rollback()
                raise PermissionError(
                    f"stale_fence_token: expected={int(row['fence_token'] or 0)} got={int(expected_fence_token)}"
                )
            if "status" in fields:
                cur_st = str(row["status"])
                nxt_st = str(fields["status"])
                legal = LEGAL_NODE_TRANSITIONS.get(cur_st, frozenset())
                if nxt_st not in legal:
                    storage.conn.rollback()
                    raise ValueError(f"illegal_node_transition: {cur_st} -> {nxt_st}")
                if nxt_st == "completed" and str(row["role"] or "") == "review":
                    dep_keys = _jload(row["depends_on_json"], list)
                    dep_snap = _jload(row["review_policy_json"], dict).get("_reviewedDepSnapshot") or {}
                    if dep_keys:
                        ph = ",".join("?" for _ in dep_keys)
                        dep_rows = storage.conn.execute(
                            f"SELECT node_key, role, status, fence_token, attempt, rework_round FROM autonomy_nodes WHERE mission_id = ? AND node_key IN ({ph})",
                            [str(row["mission_id"]), *dep_keys],
                        ).fetchall()
                        reopened = any(
                            str(dr["role"] or "") == "implement" and str(dr["status"] or "") not in ("completed", "skipped")
                            for dr in dep_rows
                        )
                        if reopened:
                            storage.conn.rollback()
                            raise PermissionError("stale_review_reopened")
                        by_k = {str(dr["node_key"]): dr for dr in dep_rows}
                        for dk, snap_info in dep_snap.items():
                            dr = by_k.get(dk)
                            if dr is None or (
                                int(dr["fence_token"] or 0),
                                int(dr["attempt"] or 0),
                                int(dr["rework_round"] or 0),
                            ) != (
                                int(snap_info.get("fenceToken") or 0),
                                int(snap_info.get("attempt") or 0),
                                int(snap_info.get("reworkRound") or 0),
                            ):
                                storage.conn.rollback()
                                raise PermissionError("stale_review_generation")
            sets = ["updated_at = ?"]
            args: list[Any] = [now]
            for k, v in fields.items():
                if k in allowed:
                    sets.append(f"{k} = ?")
                    args.append(v)
            args.append(nid)
            storage.conn.execute(f"UPDATE autonomy_nodes SET {', '.join(sets)} WHERE id = ?", args)
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated) or {}


def _build_review_dep_snapshot(
    conn: sqlite3.Connection,
    mission_id: str,
    role: str,
    dep_keys: list[str],
    review_policy: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    if role != "review" or not dep_keys:
        return True, review_policy
    ph = ",".join("?" for _ in dep_keys)
    dep_rows = conn.execute(
        f"SELECT node_key, role, status, fence_token, attempt, rework_round FROM autonomy_nodes WHERE mission_id = ? AND node_key IN ({ph})",
        [mission_id, *dep_keys],
    ).fetchall()
    snap: dict[str, dict[str, int]] = {}
    for dr in dep_rows:
        if str(dr["role"] or "") != "implement":
            continue
        if str(dr["status"] or "") not in ("completed", "skipped"):
            return False, review_policy
        snap[str(dr["node_key"])] = {
            "fenceToken": int(dr["fence_token"] or 0),
            "attempt": int(dr["attempt"] or 0),
            "reworkRound": int(dr["rework_round"] or 0),
        }
    pol_copy = dict(review_policy or {})
    pol_copy["_reviewedDepSnapshot"] = snap
    return True, pol_copy


def claim_push_node_atomic(
    storage: Any,
    *,
    mission_id: str,
    node_id: str,
    expected_fence_token: int,
    agent_name: str,
) -> dict[str, Any] | None:
    """Atomically claim a ready push/auto node inside BEGIN IMMEDIATE, enforcing budgets & fence."""
    ensure_schema(storage)
    now = time.time()
    mid = str(mission_id)
    nid = str(node_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            m_row = storage.conn.execute("SELECT * FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
            if m_row is None or str(m_row["status"]) != "running":
                storage.conn.rollback()
                return None
            budget = _jload(m_row["budget_json"], dict)
            metrics = _jload(m_row["metrics_json"], dict)
            max_parallel = int(budget.get("maxParallel") or 4)
            max_total = int(budget.get("maxTotalDispatches") or 24)
            total_disp = int(metrics.get("totalDispatches") or 0)
            if total_disp >= max_total:
                storage.conn.rollback()
                return None
            active_cnt = int(
                storage.conn.execute(
                    "SELECT COUNT(*) FROM autonomy_nodes WHERE mission_id = ? AND status IN ('claimed', 'running', 'verifying', 'reviewing')",
                    (mid,),
                ).fetchone()[0]
            )
            if active_cnt >= max_parallel:
                storage.conn.rollback()
                return None
            n_row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? AND mission_id = ? LIMIT 1", (nid, mid)).fetchone()
            if n_row is None or str(n_row["status"]) != "ready" or str(n_row["dispatch_mode"]) not in ("push", "auto"):
                storage.conn.rollback()
                return None
            if int(n_row["fence_token"] or 0) != int(expected_fence_token):
                storage.conn.rollback()
                return None
            cand_node = _row_to_node(n_row)
            if cand_node and cand_node.get("isolation") == "shared" and cand_node.get("scope"):
                act_rows = storage.conn.execute(
                    "SELECT scope_json FROM autonomy_nodes WHERE mission_id = ? AND id != ? AND status IN ('claimed', 'running', 'verifying', 'reviewing')",
                    (mid, nid),
                ).fetchall()
                for ar in act_rows:
                    if scopes_overlap(cand_node["scope"], _jload(ar["scope_json"], list)):
                        storage.conn.rollback()
                        return None
            ok_rev, rev_pol = _build_review_dep_snapshot(
                storage.conn,
                mid,
                str(n_row["role"] or ""),
                _jload(n_row["depends_on_json"], list),
                _jload(n_row["review_policy_json"], dict),
            )
            if not ok_rev:
                storage.conn.rollback()
                return None

            new_fence = int(n_row["fence_token"] or 0) + 1
            new_attempt = int(n_row["attempt"] or 0) + 1
            cur_upd = storage.conn.execute(
                """UPDATE autonomy_nodes
                   SET status = 'running',
                       assigned_agent = ?,
                       fence_token = ?,
                       attempt = ?,
                       review_policy_json = ?,
                       started_at = COALESCE(started_at, ?),
                       updated_at = ?
                   WHERE id = ? AND status = 'ready' AND fence_token = ?""",
                (str(agent_name)[:80], new_fence, new_attempt, _jdump(rev_pol), now, now, nid, int(expected_fence_token)),
            )
            if int(cur_upd.rowcount or 0) <= 0:
                storage.conn.rollback()
                return None
            metrics["totalDispatches"] = total_disp + 1
            storage.conn.execute(
                "UPDATE autonomy_missions SET metrics_json = ?, updated_at = ? WHERE id = ?",
                (_jdump(metrics), now, mid),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated)


def begin_node_settling_atomic(
    storage: Any,
    *,
    mission_id: str,
    node_id: str,
    expected_fence_token: int,
    target_status: str = "verifying",
) -> dict[str, Any]:
    """Atomically lock a claimed/running node into verifying/reviewing before side-effects."""
    ensure_schema(storage)
    mid = str(mission_id)
    nid = str(node_id)
    tgt = "reviewing" if target_status == "reviewing" else "verifying"
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            now = time.time()
            m_row = storage.conn.execute("SELECT status FROM autonomy_missions WHERE id = ? LIMIT 1", (mid,)).fetchone()
            if m_row is None or str(m_row["status"]) != "running":
                storage.conn.rollback()
                raise PermissionError(f"mission_not_running: {m_row['status'] if m_row else 'missing'}")
            row = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? AND mission_id = ? LIMIT 1", (nid, mid)).fetchone()
            if row is None:
                storage.conn.rollback()
                raise ValueError(f"node {nid} 不存在")
            if int(row["fence_token"] or 0) != int(expected_fence_token):
                storage.conn.rollback()
                raise PermissionError(f"stale_fence_token: expected={int(row['fence_token'] or 0)} got={int(expected_fence_token)}")
            if str(row["status"]) not in ("claimed", "running"):
                storage.conn.rollback()
                raise PermissionError(f"already_settling_or_settled: status={row['status']}")
            if str(row["status"]) == "claimed":
                exp = float(row["lease_expires_at"] or 0.0)
                if exp > 0.0 and exp < now:
                    storage.conn.rollback()
                    raise PermissionError("lease_expired")
            storage.conn.execute(
                "UPDATE autonomy_nodes SET status = ?, lease_expires_at = 0.0, updated_at = ? WHERE id = ? AND fence_token = ?",
                (tgt, now, nid, int(expected_fence_token)),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated) or {}


def claim_ready_node_atomic(
    storage: Any,
    *,
    agent_name: str,
    mission_id: str = "",
    roles: list[str] | None = None,
    lease_sec: float = 300.0,
    can_schedule_fn: Callable[[dict[str, Any], list[dict[str, Any]]], bool] | None = None,
) -> dict[str, Any] | None:
    """Atomically claim the highest-priority conflict-free pull/auto ready node within budgets."""
    ensure_schema(storage)
    now = time.time()
    exp = now + max(30.0, min(1800.0, float(lease_sec or 300.0)))
    role_list = sorted({str(r).strip().lower() for r in (roles or []) if str(r).strip()})
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            clauses = [
                "n.status = 'ready'",
                "n.dispatch_mode IN ('pull', 'auto')",
                "m.status = 'running'",
            ]
            args: list[Any] = []
            if mission_id:
                clauses.append("n.mission_id = ?")
                args.append(str(mission_id))
            if role_list:
                ph = ",".join("?" for _ in role_list)
                clauses.append(f"n.role IN ({ph})")
                args.extend(role_list)
            rows = storage.conn.execute(
                f"""SELECT n.*, m.budget_json AS m_budget_json, m.metrics_json AS m_metrics_json
                    FROM autonomy_nodes n
                    JOIN autonomy_missions m ON m.id = n.mission_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY n.priority DESC, n.created_at ASC""",
                args,
            ).fetchall()

            active_by_mission: dict[str, list[dict[str, Any]]] = {}
            chosen: dict[str, Any] | None = None
            chosen_metrics: dict[str, Any] = {}
            chosen_rev_policy: dict[str, Any] = {}
            for r in rows:
                cand = _row_to_node(r)
                if not cand:
                    continue
                mid = cand["missionId"]
                m_budget = _jload(r["m_budget_json"], dict)
                m_metrics = _jload(r["m_metrics_json"], dict)
                max_parallel = int(m_budget.get("maxParallel") or 4)
                max_total = int(m_budget.get("maxTotalDispatches") or 24)
                if int(m_metrics.get("totalDispatches") or 0) >= max_total:
                    continue
                if mid not in active_by_mission:
                    act_rows = storage.conn.execute(
                        "SELECT * FROM autonomy_nodes WHERE mission_id = ? AND status IN ('claimed', 'running', 'verifying', 'reviewing')",
                        (mid,),
                    ).fetchall()
                    active_by_mission[mid] = [x for x in (_row_to_node(ar) for ar in act_rows) if x]
                if len(active_by_mission[mid]) >= max_parallel:
                    continue
                if any(scopes_overlap(cand["scope"], act["scope"]) for act in active_by_mission[mid]):
                    if cand["isolation"] == "shared":
                        continue
                ok_rev, rev_pol = _build_review_dep_snapshot(
                    storage.conn,
                    mid,
                    str(cand["role"] or ""),
                    list(cand.get("dependsOn") or []),
                    dict(cand.get("reviewPolicy") or {}),
                )
                if not ok_rev:
                    continue
                if can_schedule_fn is not None and not can_schedule_fn(cand, active_by_mission[mid]):
                    continue
                chosen = cand
                chosen_metrics = m_metrics
                chosen_rev_policy = rev_pol
                break

            if chosen is None:
                storage.conn.rollback()
                return None

            new_fence = int(chosen["fenceToken"]) + 1
            new_attempt = int(chosen["attempt"]) + 1
            cur_upd = storage.conn.execute(
                """UPDATE autonomy_nodes
                   SET status = 'claimed',
                       assigned_agent = ?,
                       lease_owner = ?,
                       lease_expires_at = ?,
                       fence_token = ?,
                       attempt = ?,
                       review_policy_json = ?,
                       started_at = COALESCE(started_at, ?),
                       updated_at = ?
                   WHERE id = ? AND status = 'ready' AND fence_token = ?""",
                (
                    str(agent_name)[:80], str(agent_name)[:80], exp,
                    new_fence, new_attempt, _jdump(chosen_rev_policy), now, now,
                    chosen["id"], int(chosen["fenceToken"]),
                ),
            )
            if int(cur_upd.rowcount or 0) <= 0:
                storage.conn.rollback()
                return None
            chosen_metrics["totalDispatches"] = int(chosen_metrics.get("totalDispatches") or 0) + 1
            storage.conn.execute(
                "UPDATE autonomy_missions SET metrics_json = ?, updated_at = ? WHERE id = ?",
                (_jdump(chosen_metrics), now, chosen["missionId"]),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (chosen["id"],)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated)


def heartbeat_lease_atomic(
    storage: Any,
    *,
    node_id: str,
    fence_token: int,
    lease_sec: float = 300.0,
) -> dict[str, Any]:
    ensure_schema(storage)
    nid = str(node_id)
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            now = time.time()
            exp = now + max(30.0, min(1800.0, float(lease_sec or 300.0)))
            row = storage.conn.execute(
                """SELECT n.*, m.status AS m_status
                   FROM autonomy_nodes n
                   JOIN autonomy_missions m ON m.id = n.mission_id
                   WHERE n.id = ? LIMIT 1""",
                (nid,),
            ).fetchone()
            if row is None:
                storage.conn.rollback()
                raise ValueError(f"node {nid} 不存在")
            if str(row["m_status"]) != "running":
                storage.conn.rollback()
                raise PermissionError(f"mission_not_running: {row['m_status']}")
            if int(row["fence_token"] or 0) != int(fence_token):
                storage.conn.rollback()
                raise PermissionError("stale_fence_token")
            if row["status"] not in ("claimed", "running"):
                storage.conn.rollback()
                raise ValueError(f"节点状态 {row['status']} 不支持续租")
            cur_exp = float(row["lease_expires_at"] or 0.0)
            if cur_exp > 0.0 and cur_exp <= now:
                storage.conn.rollback()
                raise PermissionError("lease_expired")
            storage.conn.execute(
                "UPDATE autonomy_nodes SET lease_expires_at = ?, updated_at = ? WHERE id = ? AND fence_token = ?",
                (exp, now, nid, int(fence_token)),
            )
            storage.conn.commit()
            updated = storage.conn.execute("SELECT * FROM autonomy_nodes WHERE id = ? LIMIT 1", (nid,)).fetchone()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return _row_to_node(updated) or {}


def reclaim_expired_leases(storage: Any, *, now: float | None = None) -> list[dict[str, Any]]:
    """Reclaim expired pull leases back to ready (or failed when attempts exhausted)."""
    ensure_schema(storage)
    ts = time.time() if now is None else float(now)
    reclaimed: list[dict[str, Any]] = []
    with storage._db_lock:
        storage.conn.execute("BEGIN IMMEDIATE")
        try:
            rows = storage.conn.execute(
                """SELECT * FROM autonomy_nodes
                   WHERE status = 'claimed' AND lease_expires_at > 0 AND lease_expires_at < ?
                   LIMIT 50""",
                (ts,),
            ).fetchall()
            for r in rows:
                nid = str(r["id"])
                attempt = int(r["attempt"] or 0)
                max_r = int(r["max_retries"]) if r["max_retries"] is not None else 1
                next_st = "ready" if attempt <= max_r else "failed"
                err = "" if next_st == "ready" else "pull worker lease expired and retries exhausted"
                storage.conn.execute(
                    """UPDATE autonomy_nodes
                       SET status = ?, lease_owner = '', lease_expires_at = 0.0,
                           fence_token = fence_token + 1, error = ?, updated_at = ?
                       WHERE id = ? AND status = 'claimed'""",
                    (next_st, err, ts, nid),
                )
                reclaimed.append({
                    "nodeId": nid,
                    "missionId": str(r["mission_id"]),
                    "nodeKey": str(r["node_key"]),
                    "newStatus": next_st,
                    "expiredOwner": str(r["lease_owner"] or ""),
                })
            storage.conn.commit()
        except BaseException:
            try:
                storage.conn.rollback()
            except Exception:
                pass
            raise
    return reclaimed


def append_blackboard(
    storage: Any,
    *,
    mission_id: str,
    node_key: str = "",
    author: str = "operator",
    entry_type: str = "finding",
    topic: str = "",
    confidence: str = "verified",
    body: str = "",
    refs: list[str] | None = None,
    provenance: str = "agent",
) -> dict[str, Any]:
    ensure_schema(storage)
    etype = str(entry_type or "finding").strip().lower()
    if etype not in ("finding", "decision", "artifact", "steering", "question", "verify_failure", "review_feedback"):
        etype = "finding"
    clean_body = redact_secrets(str(body or "").strip())[:8000]
    if not clean_body:
        raise ValueError("blackboard body 不能为空")
    clean_topic = redact_secrets(str(topic or etype).strip())[:160]
    clean_refs = [str(r).strip()[:240] for r in (refs or []) if str(r or "").strip()][:20]
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            cur = storage.conn.execute(
                """INSERT INTO autonomy_blackboard(
                       mission_id, node_key, author, entry_type, topic, confidence,
                       body, refs_json, provenance, created_at
                   ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(mission_id), str(node_key)[:64], str(author or "operator")[:80],
                    etype, clean_topic, str(confidence or "verified")[:32],
                    clean_body, _jdump(clean_refs), str(provenance or "agent")[:32], now,
                ),
            )
            row = storage.conn.execute(
                "SELECT * FROM autonomy_blackboard WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
    return _row_to_blackboard(row) or {}


def query_blackboard(
    storage: Any,
    mission_id: str,
    *,
    entry_type: str = "",
    before_id: int = 0,
    limit: int = 40,
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    clauses = ["mission_id = ?"]
    args: list[Any] = [str(mission_id)]
    if entry_type:
        clauses.append("entry_type = ?")
        args.append(str(entry_type).strip())
    if int(before_id or 0) > 0:
        clauses.append("id < ?")
        args.append(int(before_id))
    args.append(max(1, min(100, int(limit or 40))))
    with storage._db_lock:
        rows = storage.conn.execute(
            f"SELECT * FROM autonomy_blackboard WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            args,
        ).fetchall()
    return [x for x in (_row_to_blackboard(r) for r in rows) if x]


def append_event(
    storage: Any,
    *,
    mission_id: str,
    event_type: str,
    node_key: str = "",
    actor: str = "autonomy",
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            cur = storage.conn.execute(
                """INSERT INTO autonomy_events(mission_id, node_key, event_type, actor, detail_json, created_at)
                   VALUES(?, ?, ?, ?, ?, ?)""",
                (str(mission_id), str(node_key)[:64], str(event_type)[:64], str(actor)[:80], _jdump(detail or {}), now),
            )
            row = storage.conn.execute("SELECT * FROM autonomy_events WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_event(row) or {}


def query_events(
    storage: Any,
    mission_id: str,
    *,
    before_id: int = 0,
    limit: int = 50,
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    clauses = ["mission_id = ?"]
    args: list[Any] = [str(mission_id)]
    if int(before_id or 0) > 0:
        clauses.append("id < ?")
        args.append(int(before_id))
    args.append(max(1, min(200, int(limit or 50))))
    with storage._db_lock:
        rows = storage.conn.execute(
            f"SELECT * FROM autonomy_events WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            args,
        ).fetchall()
    return [x for x in (_row_to_event(r) for r in rows) if x]


def compute_error_hash(text: str) -> str:
    norm = re.sub(r"\b\d+\b", "#", str(text or "").strip().lower())
    norm = re.sub(r"\s+", " ", norm)[:500]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
