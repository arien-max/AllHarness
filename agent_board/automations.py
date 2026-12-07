"""Lightweight trusted scheduled automations with spread jitter & trustHash (P2-3).

Inspired by ``stablyai/orca`` (``src/shared/automations/automation-definition.ts``
& ``src/main/automations/automation-due-runs.ts``):
- Deterministic ``compute_spread_ms(job_id, max_spread_ms)`` jitter.
- ``trust_hash`` binds approved command + cwd; refuses execution if drifted.
- ``missed_run_policy`` (``'run_once_within_grace' | 'skip'``) and ``one_shot`` auto-disable.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from typing import Any
import uuid

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS automation_jobs (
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
);
CREATE INDEX IF NOT EXISTS idx_auto_jobs_due ON automation_jobs(enabled, next_run_at ASC);
CREATE TABLE IF NOT EXISTS automation_runs (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    detail TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    finished_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auto_runs_job ON automation_runs(job_id, started_at DESC);
"""


def ensure_schema(storage: Any) -> None:
    if storage is None or not hasattr(storage, "conn"):
        return
    with storage._db_lock:
        for stmt in _SCHEMA_SQL.split(";"):
            s = stmt.strip()
            if s:
                storage.conn.execute(s)
        storage.conn.commit()


def compute_spread_ms(job_id: str, max_spread_ms: int) -> int:
    cap = max(0, int(max_spread_ms or 0))
    if cap == 0:
        return 0
    digest = hashlib.sha256(str(job_id or "").encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val % (cap + 1)


def compute_trust_hash(command: str, cwd: str) -> str:
    norm_cwd = str(cwd or "").replace("\\", "/").rstrip("/").lower()
    raw = f"{str(command or '').strip()}\n{norm_cwd}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def create_job(
    storage: Any,
    *,
    name: str,
    command: str,
    cwd: str = ".",
    interval_sec: float = 300.0,
    schedule_expr: str = "",
    missed_run_policy: str = "run_once_within_grace",
    grace_sec: float = 300.0,
    max_spread_ms: int = 0,
    one_shot: bool = False,
    next_run_at: float | None = None,
) -> dict[str, Any]:
    ensure_schema(storage)
    jid = "auto_" + uuid.uuid4().hex[:10]
    now = time.time()
    nra = float(next_run_at) if next_run_at is not None else (now + max(1.0, float(interval_sec or 300.0)))
    th = compute_trust_hash(command, cwd)
    pol = missed_run_policy if missed_run_policy in ("run_once_within_grace", "skip") else "run_once_within_grace"
    expr = str(schedule_expr or f"every:{int(max(1, interval_sec))}s")[:80]
    with storage._db_lock:
        with storage.conn:
            storage.conn.execute(
                """INSERT INTO automation_jobs(
                       id, name, schedule_expr, command, cwd, trust_hash,
                       missed_run_policy, grace_sec, max_spread_ms, one_shot,
                       enabled, last_run_at, next_run_at, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0.0, ?, ?, ?)""",
                (
                    jid, str(name or jid)[:120], expr, str(command or "")[:2000],
                    str(cwd or ".")[:500], th, pol, float(grace_sec or 300.0),
                    max(0, int(max_spread_ms or 0)), 1 if one_shot else 0, nra, now, now,
                ),
            )
            row = storage.conn.execute("SELECT * FROM automation_jobs WHERE id = ?", (jid,)).fetchone()
    return dict(row) if row else {"id": jid}


def list_jobs(storage: Any, *, limit: int = 50) -> list[dict[str, Any]]:
    ensure_schema(storage)
    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT * FROM automation_jobs ORDER BY created_at DESC LIMIT ?",
            (max(1, min(200, int(limit or 50))),),
        ).fetchall()
    return [dict(r) for r in rows]


def _interval_from_expr(expr: str) -> float:
    s = str(expr or "").strip()
    if s.startswith("every:") and s.endswith("s"):
        try:
            return max(1.0, float(s[6:-1]))
        except ValueError:
            pass
    return 300.0


def evaluate_due_jobs(
    storage: Any,
    *,
    now: float | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Evaluate due automation jobs respecting missed_run_policy, trust_hash, and one_shot."""
    ensure_schema(storage)
    cur = time.time() if now is None else float(now)
    due: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    executed: list[dict[str, Any]] = []

    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT * FROM automation_jobs WHERE enabled = 1 AND next_run_at <= ? ORDER BY next_run_at ASC LIMIT 50",
            (cur,),
        ).fetchall()

    for r in rows:
        job = dict(r)
        lateness = cur - float(job["next_run_at"] or 0.0)
        grace = float(job["grace_sec"] or 300.0)
        interval = _interval_from_expr(job["schedule_expr"])
        expected_hash = compute_trust_hash(job["command"], job["cwd"])

        if job["trust_hash"] != expected_hash:
            with storage._db_lock, storage.conn:
                storage.conn.execute(
                    "UPDATE automation_jobs SET enabled = 0, updated_at = ? WHERE id = ?",
                    (cur, job["id"]),
                )
            skipped.append({"id": job["id"], "reason": "trust_hash_mismatch"})
            continue

        if lateness > grace and job["missed_run_policy"] == "skip":
            next_t = cur + interval + (compute_spread_ms(job["id"], int(job["max_spread_ms"] or 0)) / 1000.0)
            with storage._db_lock, storage.conn:
                storage.conn.execute(
                    "UPDATE automation_jobs SET next_run_at = ?, updated_at = ? WHERE id = ?",
                    (next_t, cur, job["id"]),
                )
            skipped.append({"id": job["id"], "reason": "missed_grace_window"})
            continue

        next_claim_t = cur + interval + (compute_spread_ms(job["id"], int(job["max_spread_ms"] or 0)) / 1000.0)
        if execute:
            with storage._db_lock, storage.conn:
                claim_cur = storage.conn.execute(
                    "UPDATE automation_jobs SET next_run_at = ?, updated_at = ? WHERE id = ? AND enabled = 1 AND next_run_at <= ?",
                    (next_claim_t, cur, job["id"], cur),
                )
                if int(claim_cur.rowcount or 0) <= 0:
                    skipped.append({"id": job["id"], "reason": "already_claimed"})
                    continue

        due.append(job)
        if execute:
            rid = "arun_" + uuid.uuid4().hex[:10]
            t0 = time.time()
            try:
                res = subprocess.run(
                    job["command"], shell=True, cwd=job["cwd"] or ".",
                    capture_output=True, text=True, timeout=30,
                    stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
                )
                status = "completed" if res.returncode == 0 else "failed"
                detail = ((res.stdout or "") + (res.stderr or "")).strip()[:400]
            except Exception as exc:
                status = "failed"
                detail = str(exc)[:400]
            t1 = time.time()
            new_enabled = 0 if int(job["one_shot"] or 0) else 1
            with storage._db_lock, storage.conn:
                storage.conn.execute(
                    "INSERT INTO automation_runs(id, job_id, status, detail, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (rid, job["id"], status, detail, t0, t1),
                )
                storage.conn.execute(
                    "UPDATE automation_jobs SET enabled = ?, last_run_at = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                    (new_enabled, t1, next_claim_t, t1, job["id"]),
                )
            executed.append({"runId": rid, "jobId": job["id"], "status": status})

    return {"ok": True, "due": due, "skipped": skipped, "executed": executed}


def _json_resp(status: int, obj: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(obj, ensure_ascii=False).encode("utf-8")


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    storage = board.storage
    try:
        if route == "/_board/api/automations" and method == "GET":
            if not auth or auth.get("role") not in ("operator", "viewer"):
                return _json_resp(403, {"ok": False, "error": "authenticated session required"})
            jobs = list_jobs(storage)
            if auth.get("role") != "operator":
                jobs = [{k: v for k, v in j.items() if k != "command"} for j in jobs]
            return _json_resp(200, {"ok": True, "jobs": jobs})
        if route == "/_board/api/automations" and method == "POST":
            if not (is_local and auth.get("role") == "operator"):
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            job = create_job(
                storage,
                name=str(data.get("name") or "automation"),
                command=str(data.get("command") or ""),
                cwd=str(data.get("cwd") or getattr(board, "repo_root", ".")),
                interval_sec=float(data.get("intervalSec") or 300.0),
                missed_run_policy=str(data.get("missedRunPolicy") or "run_once_within_grace"),
                grace_sec=float(data.get("graceSec") or 300.0),
                max_spread_ms=int(data.get("maxSpreadMs") or 0),
                one_shot=bool(data.get("oneShot")),
            )
            return _json_resp(201, {"ok": True, "job": job})
        if route == "/_board/api/automations/evaluate" and method == "POST":
            if not (is_local and auth.get("role") == "operator"):
                return _json_resp(403, {"ok": False, "error": "local operator required"})
            data = json.loads(body or b"{}") if body else {}
            if not isinstance(data, dict):
                return _json_resp(400, {"ok": False, "error": "JSON object required"})
            return _json_resp(200, evaluate_due_jobs(storage, execute=bool(data.get("execute"))))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return _json_resp(400, {"ok": False, "error": f"invalid automation parameter: {str(exc)[:180]}"})
    return None
