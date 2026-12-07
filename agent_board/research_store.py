"""Dedicated SQLite WAL store for Autonomous Research sessions, hypothesis trees,
experiments, artifact blackboard index, human steering queue, and debates.

Decoupled from collaboration_objects so high-frequency tree/experiment updates
never rewrite giant monolithic run JSON blobs or contend on coarse locks.
"""
from __future__ import annotations

import json
import math
import time
import uuid
from typing import Any

from .session_discovery import _redact_secrets

RESEARCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_sessions (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    objective TEXT NOT NULL,
    autonomy_level TEXT NOT NULL DEFAULT 'L2',
    status TEXT NOT NULL DEFAULT 'idle',
    current_epoch INTEGER NOT NULL DEFAULT 0,
    total_attempts INTEGER NOT NULL DEFAULT 0,
    best_node_id TEXT NOT NULL DEFAULT '',
    dataset_spec_json TEXT NOT NULL DEFAULT '{}',
    oos_lock_json TEXT NOT NULL DEFAULT '{}',
    budgets_json TEXT NOT NULL DEFAULT '{}',
    sandbox_grant_json TEXT NOT NULL DEFAULT '{}',
    meta_summary TEXT NOT NULL DEFAULT '',
    milestone_brief_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rsess_room ON research_sessions(room_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS research_nodes (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    parent_id TEXT NOT NULL DEFAULT '',
    forked_from_id TEXT NOT NULL DEFAULT '',
    epoch INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    mechanism TEXT NOT NULL DEFAULT '',
    research_role TEXT NOT NULL DEFAULT 'hypothesis_generator',
    status TEXT NOT NULL DEFAULT 'proposed',
    elo_score REAL NOT NULL DEFAULT 1200.0,
    ucb_score REAL NOT NULL DEFAULT 0.0,
    user_boost REAL NOT NULL DEFAULT 0.0,
    visit_count INTEGER NOT NULL DEFAULT 0,
    stall_count INTEGER NOT NULL DEFAULT 0,
    last_error_fp TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    pareto_rank INTEGER NOT NULL DEFAULT 0,
    dead_end_reason TEXT NOT NULL DEFAULT '',
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rnode_sess ON research_nodes(session_id, epoch, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_rnode_status ON research_nodes(session_id, status);

CREATE TABLE IF NOT EXISTS research_experiments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL DEFAULT 1,
    expert_id TEXT NOT NULL DEFAULT '',
    code_sha256 TEXT NOT NULL DEFAULT '',
    dataset_hash TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    guardrail_json TEXT NOT NULL DEFAULT '{}',
    evidence_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    is_oos INTEGER NOT NULL DEFAULT 0,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    error_text TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rexp_node ON research_experiments(node_id, attempt_no DESC);
CREATE INDEX IF NOT EXISTS idx_rexp_sess ON research_experiments(session_id, created_at DESC);

CREATE TABLE IF NOT EXISTS research_artifacts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    node_id TEXT NOT NULL DEFAULT '',
    experiment_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    uri TEXT NOT NULL,
    rel_path TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rart_sess ON research_artifacts(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rart_node ON research_artifacts(node_id, created_at DESC);

CREATE TABLE IF NOT EXISTS research_steering (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_node_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    actor TEXT NOT NULL DEFAULT 'operator',
    created_at REAL NOT NULL,
    applied_at REAL
);
CREATE INDEX IF NOT EXISTS idx_rsteer_sess ON research_steering(session_id, status, created_at ASC);

CREATE TABLE IF NOT EXISTS research_debates (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    epoch INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL,
    node_a_id TEXT NOT NULL DEFAULT '',
    node_b_id TEXT NOT NULL DEFAULT '',
    winner_id TEXT NOT NULL DEFAULT '',
    elo_delta REAL NOT NULL DEFAULT 0.0,
    critique_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rdeb_sess ON research_debates(session_id, epoch DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS research_jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'step',
    status TEXT NOT NULL DEFAULT 'queued',
    phase TEXT NOT NULL DEFAULT 'queued',
    progress_done INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    current_node_id TEXT NOT NULL DEFAULT '',
    detail_text TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_rjob_sess ON research_jobs(session_id, started_at DESC);
"""

VALID_AUTONOMY = ("L1", "L2", "L3", "L4")
VALID_NODE_STATUS = ("proposed", "debated", "running", "verified", "insufficient_evidence", "falsified", "pruned", "oos_verified")
VALID_STEER_KIND = ("inject", "boost", "prune", "fork", "seed", "approve_oos", "set_autonomy", "pause", "resume")


def _sanitize_json_numbers(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json_numbers(v) for v in obj]
    return obj


def _jdump(obj: Any) -> str:
    clean = _sanitize_json_numbers(obj if obj is not None else {})
    return _redact_secrets(json.dumps(clean, ensure_ascii=False, allow_nan=False))


def _jload(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return {} if default is None else default
    try:
        return json.loads(raw)
    except Exception:
        return {} if default is None else default


def ensure_schema(storage: Any) -> None:
    if getattr(storage, "_research_schema_ready", False):
        return
    with storage._db_lock, storage.conn:
        storage.conn.executescript(RESEARCH_SCHEMA_SQL)
    setattr(storage, "_research_schema_ready", True)


class ResearchStore:
    """Thread-safe SQLite store for autonomous multi-agent scientific research."""

    def __init__(self, storage: Any) -> None:
        self.storage = storage
        ensure_schema(storage)

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    def _row_to_session(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "roomId": row[1],
            "projectKey": row[2],
            "title": row[3],
            "objective": row[4],
            "autonomyLevel": row[5],
            "status": row[6],
            "currentEpoch": int(row[7] or 0),
            "totalAttempts": int(row[8] or 0),
            "bestNodeId": row[9] or "",
            "datasetSpec": _jload(row[10], {}),
            "oosLock": _jload(row[11], {}),
            "budgets": _jload(row[12], {}),
            "sandboxGrant": _jload(row[13], {}),
            "metaSummary": row[14] or "",
            "milestoneBrief": _jload(row[15], {}),
            "createdAt": float(row[16] or 0.0),
            "updatedAt": float(row[17] or 0.0),
        }

    def create_session(self, data: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        sid = str(data.get("id") or f"rs_{uuid.uuid4().hex[:12]}")
        autonomy = str(data.get("autonomyLevel") or "L2").upper()
        if autonomy not in VALID_AUTONOMY:
            autonomy = "L2"
        rec = (
            sid,
            str(data.get("roomId") or ""),
            str(data.get("projectKey") or ""),
            _redact_secrets(str(data.get("title") or "自主科研课题"))[:140],
            _redact_secrets(str(data.get("objective") or ""))[:8000],
            autonomy,
            str(data.get("status") or "idle"),
            int(data.get("currentEpoch") or 0),
            int(data.get("totalAttempts") or 0),
            str(data.get("bestNodeId") or ""),
            _jdump(data.get("datasetSpec") or {}),
            _jdump(data.get("oosLock") or {}),
            _jdump(data.get("budgets") or {}),
            _jdump(data.get("sandboxGrant") or {}),
            _redact_secrets(str(data.get("metaSummary") or ""))[:4000],
            _jdump(data.get("milestoneBrief") or {}),
            now,
            now,
        )
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_sessions (
                    id, room_id, project_key, title, objective, autonomy_level, status,
                    current_epoch, total_attempts, best_node_id, dataset_spec_json,
                    oos_lock_json, budgets_json, sandbox_grant_json, meta_summary,
                    milestone_brief_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
        return self.get_session(sid) or {}

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                """SELECT id, room_id, project_key, title, objective, autonomy_level, status,
                          current_epoch, total_attempts, best_node_id, dataset_spec_json,
                          oos_lock_json, budgets_json, sandbox_grant_json, meta_summary,
                          milestone_brief_json, created_at, updated_at
                   FROM research_sessions WHERE id=?""",
                (str(session_id or ""),),
            ).fetchone()
        return self._row_to_session(row) if row else None

    def list_sessions(self, room_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(200, int(limit)))
        with self.storage._db_lock:
            if room_id:
                rows = self.storage.conn.execute(
                    """SELECT id, room_id, project_key, title, objective, autonomy_level, status,
                              current_epoch, total_attempts, best_node_id, dataset_spec_json,
                              oos_lock_json, budgets_json, sandbox_grant_json, meta_summary,
                              milestone_brief_json, created_at, updated_at
                       FROM research_sessions WHERE room_id=? ORDER BY updated_at DESC LIMIT ?""",
                    (str(room_id), capped),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    """SELECT id, room_id, project_key, title, objective, autonomy_level, status,
                              current_epoch, total_attempts, best_node_id, dataset_spec_json,
                              oos_lock_json, budgets_json, sandbox_grant_json, meta_summary,
                              milestone_brief_json, created_at, updated_at
                       FROM research_sessions ORDER BY updated_at DESC LIMIT ?""",
                    (capped,),
                ).fetchall()
        return [self._row_to_session(r) for r in rows]

    def update_session(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        col_map = {
            "title": ("title", lambda v: _redact_secrets(str(v))[:140]),
            "objective": ("objective", lambda v: _redact_secrets(str(v))[:8000]),
            "autonomyLevel": ("autonomy_level", lambda v: str(v).upper() if str(v).upper() in VALID_AUTONOMY else "L2"),
            "status": ("status", lambda v: str(v)[:32]),
            "currentEpoch": ("current_epoch", lambda v: max(0, int(v))),
            "totalAttempts": ("total_attempts", lambda v: max(0, int(v))),
            "bestNodeId": ("best_node_id", lambda v: str(v or "")[:80]),
            "datasetSpec": ("dataset_spec_json", _jdump),
            "oosLock": ("oos_lock_json", _jdump),
            "budgets": ("budgets_json", _jdump),
            "sandboxGrant": ("sandbox_grant_json", _jdump),
            "metaSummary": ("meta_summary", lambda v: _redact_secrets(str(v or ""))[:4000]),
            "milestoneBrief": ("milestone_brief_json", _jdump),
        }
        sets: list[str] = []
        args: list[Any] = []
        for k, val in fields.items():
            if k in col_map:
                col, conv = col_map[k]
                sets.append(f"{col}=?")
                args.append(conv(val))
        if not sets:
            return self.get_session(session_id)
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(str(session_id))
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                f"UPDATE research_sessions SET {', '.join(sets)} WHERE id=?",
                args,
            )
        return self.get_session(session_id)

    def increment_attempts(self, session_id: str, delta: int = 1) -> int:
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                "UPDATE research_sessions SET total_attempts=total_attempts+?, updated_at=? WHERE id=?",
                (max(1, int(delta)), time.time(), str(session_id)),
            )
            row = self.storage.conn.execute(
                "SELECT total_attempts FROM research_sessions WHERE id=?",
                (str(session_id),),
            ).fetchone()
        return int(row[0]) if row else 0

    # ------------------------------------------------------------------
    # Hypothesis Tree Nodes
    # ------------------------------------------------------------------
    def _row_to_node(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "parentId": row[2] or "",
            "forkedFromId": row[3] or "",
            "epoch": int(row[4] or 0),
            "title": row[5],
            "hypothesis": row[6],
            "mechanism": row[7] or "",
            "researchRole": row[8] or "hypothesis_generator",
            "status": row[9] or "proposed",
            "eloScore": round(float(row[10] if row[10] is not None else 1200.0), 2),
            "ucbScore": round(float(row[11] or 0.0), 4),
            "userBoost": round(float(row[12] or 0.0), 3),
            "visitCount": int(row[13] or 0),
            "stallCount": int(row[14] or 0),
            "lastErrorFp": row[15] or "",
            "metrics": _jload(row[16], {}),
            "paretoRank": int(row[17] or 0),
            "deadEndReason": row[18] or "",
            "checkpoint": _jload(row[19], {}),
            "createdAt": float(row[20] or 0.0),
            "updatedAt": float(row[21] or 0.0),
        }

    def create_node(self, data: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        nid = str(data.get("id") or f"hn_{uuid.uuid4().hex[:10]}")
        status = str(data.get("status") or "proposed")
        if status not in VALID_NODE_STATUS:
            status = "proposed"
        rec = (
            nid,
            str(data.get("sessionId") or ""),
            str(data.get("parentId") or ""),
            str(data.get("forkedFromId") or ""),
            int(data.get("epoch") or 0),
            _redact_secrets(str(data.get("title") or "未命名假说"))[:160],
            _redact_secrets(str(data.get("hypothesis") or ""))[:4000],
            _redact_secrets(str(data.get("mechanism") or ""))[:2000],
            str(data.get("researchRole") or "hypothesis_generator")[:48],
            status,
            float(data.get("eloScore") if data.get("eloScore") is not None else 1200.0),
            float(data.get("ucbScore") or 0.0),
            float(data.get("userBoost") or 0.0),
            int(data.get("visitCount") or 0),
            int(data.get("stallCount") or 0),
            str(data.get("lastErrorFp") or "")[:64],
            _jdump(data.get("metrics") or {}),
            int(data.get("paretoRank") or 0),
            _redact_secrets(str(data.get("deadEndReason") or ""))[:600],
            _jdump(data.get("checkpoint") or {}),
            now,
            now,
        )
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_nodes (
                    id, session_id, parent_id, forked_from_id, epoch, title, hypothesis,
                    mechanism, research_role, status, elo_score, ucb_score, user_boost,
                    visit_count, stall_count, last_error_fp, metrics_json, pareto_rank,
                    dead_end_reason, checkpoint_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
        return self.get_node(nid) or {}

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                """SELECT id, session_id, parent_id, forked_from_id, epoch, title, hypothesis,
                          mechanism, research_role, status, elo_score, ucb_score, user_boost,
                          visit_count, stall_count, last_error_fp, metrics_json, pareto_rank,
                          dead_end_reason, checkpoint_json, created_at, updated_at
                   FROM research_nodes WHERE id=?""",
                (str(node_id or ""),),
            ).fetchone()
        return self._row_to_node(row) if row else None

    def list_nodes(self, session_id: str, status: str = "", limit: int = 300) -> list[dict[str, Any]]:
        capped = max(1, min(500, int(limit)))
        with self.storage._db_lock:
            if status:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, parent_id, forked_from_id, epoch, title, hypothesis,
                              mechanism, research_role, status, elo_score, ucb_score, user_boost,
                              visit_count, stall_count, last_error_fp, metrics_json, pareto_rank,
                              dead_end_reason, checkpoint_json, created_at, updated_at
                       FROM research_nodes WHERE session_id=? AND status=?
                       ORDER BY epoch ASC, created_at ASC LIMIT ?""",
                    (str(session_id), str(status), capped),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, parent_id, forked_from_id, epoch, title, hypothesis,
                              mechanism, research_role, status, elo_score, ucb_score, user_boost,
                              visit_count, stall_count, last_error_fp, metrics_json, pareto_rank,
                              dead_end_reason, checkpoint_json, created_at, updated_at
                       FROM research_nodes WHERE session_id=?
                       ORDER BY epoch ASC, created_at ASC LIMIT ?""",
                    (str(session_id), capped),
                ).fetchall()
        return [self._row_to_node(r) for r in rows]

    def update_node(self, node_id: str, **fields: Any) -> dict[str, Any] | None:
        col_map = {
            "title": ("title", lambda v: _redact_secrets(str(v))[:160]),
            "hypothesis": ("hypothesis", lambda v: _redact_secrets(str(v))[:4000]),
            "mechanism": ("mechanism", lambda v: _redact_secrets(str(v))[:2000]),
            "status": ("status", lambda v: str(v) if str(v) in VALID_NODE_STATUS else "proposed"),
            "eloScore": ("elo_score", float),
            "ucbScore": ("ucb_score", float),
            "userBoost": ("user_boost", float),
            "visitCount": ("visit_count", int),
            "stallCount": ("stall_count", int),
            "lastErrorFp": ("last_error_fp", lambda v: str(v or "")[:64]),
            "metrics": ("metrics_json", _jdump),
            "paretoRank": ("pareto_rank", int),
            "deadEndReason": ("dead_end_reason", lambda v: _redact_secrets(str(v or ""))[:600]),
            "checkpoint": ("checkpoint_json", _jdump),
        }
        sets: list[str] = []
        args: list[Any] = []
        for k, val in fields.items():
            if k in col_map:
                col, conv = col_map[k]
                sets.append(f"{col}=?")
                args.append(conv(val))
        if not sets:
            return self.get_node(node_id)
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(str(node_id))
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                f"UPDATE research_nodes SET {', '.join(sets)} WHERE id=?",
                args,
            )
        return self.get_node(node_id)

    def list_dead_ends(self, session_id: str, limit: int = 30) -> list[dict[str, Any]]:
        nodes = self.list_nodes(session_id, limit=500)
        dead = [n for n in nodes if n["status"] in ("falsified", "pruned") and n.get("deadEndReason")]
        dead.sort(key=lambda x: x.get("updatedAt", 0.0), reverse=True)
        return dead[: max(1, min(100, int(limit)))]

    # ------------------------------------------------------------------
    # Experiments
    # ------------------------------------------------------------------
    def _row_to_experiment(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "nodeId": row[2],
            "attemptNo": int(row[3] or 1),
            "expertId": row[4] or "",
            "codeSha256": row[5] or "",
            "datasetHash": row[6] or "",
            "params": _jload(row[7], {}),
            "metrics": _jload(row[8], {}),
            "guardrail": _jload(row[9], {}),
            "evidenceHash": row[10] or "",
            "status": row[11] or "running",
            "isOos": bool(row[12]),
            "durationSec": round(float(row[13] or 0.0), 3),
            "error": row[14] or "",
            "createdAt": float(row[15] or 0.0),
        }

    def record_experiment(self, data: dict[str, Any]) -> dict[str, Any]:
        eid = str(data.get("id") or f"exp_{uuid.uuid4().hex[:10]}")
        now = time.time()
        rec = (
            eid,
            str(data.get("sessionId") or ""),
            str(data.get("nodeId") or ""),
            max(1, int(data.get("attemptNo") or 1)),
            str(data.get("expertId") or "")[:80],
            str(data.get("codeSha256") or "")[:64],
            str(data.get("datasetHash") or "")[:64],
            _jdump(data.get("params") or {}),
            _jdump(data.get("metrics") or {}),
            _jdump(data.get("guardrail") or {}),
            str(data.get("evidenceHash") or "")[:64],
            str(data.get("status") or "completed")[:32],
            1 if data.get("isOos") else 0,
            float(data.get("durationSec") or 0.0),
            _redact_secrets(str(data.get("error") or ""))[:1200],
            now,
        )
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_experiments (
                    id, session_id, node_id, attempt_no, expert_id, code_sha256,
                    dataset_hash, params_json, metrics_json, guardrail_json,
                    evidence_hash, status, is_oos, duration_sec, error_text, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
            row = self.storage.conn.execute(
                """SELECT id, session_id, node_id, attempt_no, expert_id, code_sha256,
                          dataset_hash, params_json, metrics_json, guardrail_json,
                          evidence_hash, status, is_oos, duration_sec, error_text, created_at
                   FROM research_experiments WHERE id=?""",
                (eid,),
            ).fetchone()
        return self._row_to_experiment(row) if row else {}

    def list_experiments(self, session_id: str, node_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        capped = max(1, min(300, int(limit)))
        with self.storage._db_lock:
            if node_id:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, node_id, attempt_no, expert_id, code_sha256,
                              dataset_hash, params_json, metrics_json, guardrail_json,
                              evidence_hash, status, is_oos, duration_sec, error_text, created_at
                       FROM research_experiments WHERE session_id=? AND node_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (str(session_id), str(node_id), capped),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, node_id, attempt_no, expert_id, code_sha256,
                              dataset_hash, params_json, metrics_json, guardrail_json,
                              evidence_hash, status, is_oos, duration_sec, error_text, created_at
                       FROM research_experiments WHERE session_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (str(session_id), capped),
                ).fetchall()
        return [self._row_to_experiment(r) for r in rows]

    # ------------------------------------------------------------------
    # Artifacts (Blackboard Pointer Index)
    # ------------------------------------------------------------------
    def _row_to_artifact(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "nodeId": row[2] or "",
            "experimentId": row[3] or "",
            "kind": row[4],
            "uri": row[5],
            "relPath": row[6] or "",
            "title": row[7] or "",
            "summary": row[8] or "",
            "sha256": row[9] or "",
            "sizeBytes": int(row[10] or 0),
            "meta": _jload(row[11], {}),
            "createdAt": float(row[12] or 0.0),
        }

    def save_artifact(self, data: dict[str, Any]) -> dict[str, Any]:
        aid = str(data.get("id") or f"art_{uuid.uuid4().hex[:10]}")
        sid = str(data.get("sessionId") or "")
        uri = str(data.get("uri") or f"artifact://{sid}/{aid}")
        now = time.time()
        rec = (
            aid,
            sid,
            str(data.get("nodeId") or ""),
            str(data.get("experimentId") or ""),
            str(data.get("kind") or "text")[:48],
            uri[:240],
            str(data.get("relPath") or "")[:300],
            _redact_secrets(str(data.get("title") or aid))[:160],
            _redact_secrets(str(data.get("summary") or ""))[:800],
            str(data.get("sha256") or "")[:64],
            max(0, int(data.get("sizeBytes") or 0)),
            _jdump(data.get("meta") or {}),
            now,
        )
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_artifacts (
                    id, session_id, node_id, experiment_id, kind, uri, rel_path,
                    title, summary, sha256, size_bytes, meta_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
            row = self.storage.conn.execute(
                """SELECT id, session_id, node_id, experiment_id, kind, uri, rel_path,
                          title, summary, sha256, size_bytes, meta_json, created_at
                   FROM research_artifacts WHERE id=?""",
                (aid,),
            ).fetchone()
        return self._row_to_artifact(row) if row else {}

    def get_artifact(self, artifact_id_or_uri: str) -> dict[str, Any] | None:
        key = str(artifact_id_or_uri or "").strip()
        if not key:
            return None
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                """SELECT id, session_id, node_id, experiment_id, kind, uri, rel_path,
                          title, summary, sha256, size_bytes, meta_json, created_at
                   FROM research_artifacts WHERE id=? OR uri=? LIMIT 1""",
                (key, key),
            ).fetchone()
        return self._row_to_artifact(row) if row else None

    def list_artifacts(self, session_id: str, node_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        capped = max(1, min(300, int(limit)))
        with self.storage._db_lock:
            if node_id:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, node_id, experiment_id, kind, uri, rel_path,
                              title, summary, sha256, size_bytes, meta_json, created_at
                       FROM research_artifacts WHERE session_id=? AND node_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (str(session_id), str(node_id), capped),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, node_id, experiment_id, kind, uri, rel_path,
                              title, summary, sha256, size_bytes, meta_json, created_at
                       FROM research_artifacts WHERE session_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (str(session_id), capped),
                ).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    # ------------------------------------------------------------------
    # Human Steering Queue
    # ------------------------------------------------------------------
    def _row_to_steering(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "kind": row[2],
            "targetNodeId": row[3] or "",
            "payload": _jload(row[4], {}),
            "status": row[5],
            "actor": row[6] or "operator",
            "createdAt": float(row[7] or 0.0),
            "appliedAt": float(row[8]) if row[8] is not None else None,
        }

    def enqueue_steering(
        self,
        session_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        target_node_id: str = "",
        actor: str = "operator",
    ) -> dict[str, Any]:
        kind = str(kind or "").strip().lower()
        if kind not in VALID_STEER_KIND:
            raise ValueError(f"不支持的引导指令类型: {kind}")
        st_id = f"st_{uuid.uuid4().hex[:10]}"
        now = time.time()
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_steering (
                    id, session_id, kind, target_node_id, payload_json, status, actor, created_at
                ) VALUES (?,?,?,?,?,?,?,?)""",
                (st_id, str(session_id), kind, str(target_node_id or ""), _jdump(payload or {}), "pending", str(actor or "operator")[:64], now),
            )
            row = self.storage.conn.execute(
                """SELECT id, session_id, kind, target_node_id, payload_json, status, actor, created_at, applied_at
                   FROM research_steering WHERE id=?""",
                (st_id,),
            ).fetchone()
        return self._row_to_steering(row) if row else {}

    def list_steering(self, session_id: str, pending_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        capped = max(1, min(300, int(limit)))
        with self.storage._db_lock:
            if pending_only:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, kind, target_node_id, payload_json, status, actor, created_at, applied_at
                       FROM research_steering WHERE session_id=? AND status='pending'
                       ORDER BY created_at ASC LIMIT ?""",
                    (str(session_id), capped),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    """SELECT id, session_id, kind, target_node_id, payload_json, status, actor, created_at, applied_at
                       FROM research_steering WHERE session_id=?
                       ORDER BY created_at DESC LIMIT ?""",
                    (str(session_id), capped),
                ).fetchall()
        return [self._row_to_steering(r) for r in rows]

    def mark_steering_applied(self, steering_id: str) -> None:
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                "UPDATE research_steering SET status='applied', applied_at=? WHERE id=?",
                (time.time(), str(steering_id)),
            )

    # ------------------------------------------------------------------
    # Debates / Tournaments / Meta-Reviews
    # ------------------------------------------------------------------
    def _row_to_debate(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "epoch": int(row[2] or 0),
            "kind": row[3],
            "nodeAId": row[4] or "",
            "nodeBId": row[5] or "",
            "winnerId": row[6] or "",
            "eloDelta": round(float(row[7] or 0.0), 2),
            "critique": _jload(row[8], {}),
            "createdAt": float(row[9] or 0.0),
        }

    def record_debate(self, data: dict[str, Any]) -> dict[str, Any]:
        did = str(data.get("id") or f"deb_{uuid.uuid4().hex[:10]}")
        now = time.time()
        rec = (
            did,
            str(data.get("sessionId") or ""),
            int(data.get("epoch") or 0),
            str(data.get("kind") or "tournament")[:32],
            str(data.get("nodeAId") or ""),
            str(data.get("nodeBId") or ""),
            str(data.get("winnerId") or ""),
            float(data.get("eloDelta") or 0.0),
            _jdump(data.get("critique") or {}),
            now,
        )
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_debates (
                    id, session_id, epoch, kind, node_a_id, node_b_id, winner_id, elo_delta, critique_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                rec,
            )
            row = self.storage.conn.execute(
                """SELECT id, session_id, epoch, kind, node_a_id, node_b_id, winner_id, elo_delta, critique_json, created_at
                   FROM research_debates WHERE id=?""",
                (did,),
            ).fetchone()
        return self._row_to_debate(row) if row else {}

    def list_debates(self, session_id: str, limit: int = 80) -> list[dict[str, Any]]:
        capped = max(1, min(300, int(limit)))
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                """SELECT id, session_id, epoch, kind, node_a_id, node_b_id, winner_id, elo_delta, critique_json, created_at
                   FROM research_debates WHERE session_id=? ORDER BY created_at DESC LIMIT ?""",
                (str(session_id), capped),
            ).fetchall()
        return [self._row_to_debate(r) for r in rows]

    # ------------------------------------------------------------------
    # Async Jobs
    # ------------------------------------------------------------------
    def _row_to_job(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": row[0],
            "sessionId": row[1],
            "mode": row[2],
            "status": row[3],
            "phase": row[4],
            "progressDone": int(row[5] or 0),
            "progressTotal": int(row[6] or 0),
            "currentNodeId": row[7] or "",
            "detail": row[8] or "",
            "error": row[9] or "",
            "result": _jload(row[10], {}),
            "startedAt": float(row[11] or 0.0),
            "updatedAt": float(row[12] or 0.0),
            "finishedAt": float(row[13]) if row[13] is not None else None,
        }

    def create_job(self, session_id: str, mode: str = "step", detail: str = "") -> dict[str, Any]:
        jid = f"rjob_{uuid.uuid4().hex[:10]}"
        now = time.time()
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                """INSERT INTO research_jobs (
                    id, session_id, mode, status, phase, progress_done, progress_total,
                    current_node_id, detail_text, error_text, result_json, started_at, updated_at
                ) VALUES (?,?,?,?,?,0,0,'',?,'', '{}', ?, ?)""",
                (jid, str(session_id), str(mode or "step")[:24], "running", "queued", _redact_secrets(str(detail or ""))[:300], now, now),
            )
            row = self.storage.conn.execute(
                """SELECT id, session_id, mode, status, phase, progress_done, progress_total,
                          current_node_id, detail_text, error_text, result_json, started_at, updated_at, finished_at
                   FROM research_jobs WHERE id=?""",
                (jid,),
            ).fetchone()
        return self._row_to_job(row) if row else {}

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                """SELECT id, session_id, mode, status, phase, progress_done, progress_total,
                          current_node_id, detail_text, error_text, result_json, started_at, updated_at, finished_at
                   FROM research_jobs WHERE id=?""",
                (str(job_id or ""),),
            ).fetchone()
        return self._row_to_job(row) if row else None

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        col_map = {
            "status": ("status", lambda v: str(v)[:24]),
            "phase": ("phase", lambda v: str(v)[:48]),
            "progressDone": ("progress_done", lambda v: max(0, int(v))),
            "progressTotal": ("progress_total", lambda v: max(0, int(v))),
            "currentNodeId": ("current_node_id", lambda v: str(v or "")[:80]),
            "detail": ("detail_text", lambda v: _redact_secrets(str(v or ""))[:400]),
            "error": ("error_text", lambda v: _redact_secrets(str(v or ""))[:800]),
            "result": ("result_json", _jdump),
            "finishedAt": ("finished_at", lambda v: float(v) if v is not None else None),
        }
        sets: list[str] = []
        args: list[Any] = []
        for k, val in fields.items():
            if k in col_map:
                col, conv = col_map[k]
                sets.append(f"{col}=?")
                args.append(conv(val))
        if not sets:
            return self.get_job(job_id)
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(str(job_id))
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(f"UPDATE research_jobs SET {', '.join(sets)} WHERE id=?", args)
        return self.get_job(job_id)

    def active_job_for_session(self, session_id: str) -> dict[str, Any] | None:
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                """SELECT id, session_id, mode, status, phase, progress_done, progress_total,
                          current_node_id, detail_text, error_text, result_json, started_at, updated_at, finished_at
                   FROM research_jobs WHERE session_id=? AND status IN ('queued','running')
                   ORDER BY started_at DESC LIMIT 1""",
                (str(session_id or ""),),
            ).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        capped = max(1, min(100, int(limit)))
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                """SELECT id, session_id, mode, status, phase, progress_done, progress_total,
                          current_node_id, detail_text, error_text, result_json, started_at, updated_at, finished_at
                   FROM research_jobs WHERE session_id=? ORDER BY started_at DESC LIMIT ?""",
                (str(session_id), capped),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def recover_orphaned_jobs(self) -> int:
        now = time.time()
        with self.storage._db_lock, self.storage.conn:
            cur = self.storage.conn.execute(
                """UPDATE research_jobs
                   SET status='interrupted', error_text='网关重启导致后台作业中断，可重新触发继续', updated_at=?, finished_at=?
                   WHERE status IN ('queued','running')""",
                (now, now),
            )
            self.storage.conn.execute(
                "UPDATE research_sessions SET status='interrupted', updated_at=? WHERE status='running'",
                (now,),
            )
            return int(cur.rowcount or 0)
