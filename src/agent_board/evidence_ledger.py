"""Verification provenance ledger (gateway_verified vs self_reported) and 3-stage workflow."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from .storage_utils import _iso, _json_dumps, _json_loads

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
VALID_STAGES = ("implement", "independent_review", "rework", "accepted")

_SECRET_PATTERNS = (
    re.compile(r"(sk-[A-Za-z0-9_-]{12,})"),
    re.compile(r"(gh[pousr]_[A-Za-z0-9]{16,})"),
    re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"),
    re.compile(r"((?:api[_-]?key|token|secret|password)\s*[=:]\s*)([^\s,;'\"]+)", re.IGNORECASE),
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS task_verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    execution_id TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL,
    command TEXT NOT NULL DEFAULT '',
    cwd TEXT NOT NULL DEFAULT '',
    passed INTEGER NOT NULL DEFAULT 0,
    exit_code INTEGER,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    git_head TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    output_tail TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_verif_task ON task_verifications(task_id, id DESC);

CREATE TABLE IF NOT EXISTS task_workflows (
    task_id INTEGER PRIMARY KEY,
    template TEXT NOT NULL DEFAULT 'implement-review-rework',
    stage TEXT NOT NULL DEFAULT 'implement',
    author TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '',
    rework_assignee TEXT NOT NULL DEFAULT '',
    round_no INTEGER NOT NULL DEFAULT 1,
    findings_json TEXT NOT NULL DEFAULT '[]',
    history_json TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL
);
"""


def _redact(text: str) -> str:
    out = str(text or "")
    for idx, pat in enumerate(_SECRET_PATTERNS):
        if idx == 3:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def ensure_schema(storage: Any) -> None:
    if storage is None or getattr(storage, "_evidence_ledger_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_evidence_ledger_schema_ready", False):
            return
        with storage.conn:
            storage.conn.executescript(_SCHEMA_SQL)
        storage._evidence_ledger_schema_ready = True


def _row_to_verification(row) -> dict[str, Any]:
    prov = str(row["provenance"] or "self_reported")
    return {
        "id": int(row["id"]),
        "taskId": int(row["task_id"]),
        "executionId": row["execution_id"],
        "provenance": prov,
        "trustedByGateway": prov == "gateway_verified",
        "command": row["command"],
        "cwd": row["cwd"],
        "passed": bool(row["passed"]),
        "exitCode": row["exit_code"],
        "durationMs": int(row["duration_ms"] or 0),
        "gitHead": row["git_head"],
        "summary": row["summary"],
        "outputTail": row["output_tail"],
        "actor": row["actor"],
        "createdAt": _iso(row["created_at"]),
    }


def _row_to_workflow(row, task_id: int) -> dict[str, Any]:
    if row is None:
        return {
            "taskId": int(task_id),
            "template": "implement-review-rework",
            "stage": "implement",
            "author": "",
            "reviewer": "",
            "reworkAssignee": "",
            "roundNo": 1,
            "findings": [],
            "history": [],
            "updatedAt": None,
        }
    return {
        "taskId": int(row["task_id"]),
        "template": row["template"],
        "stage": row["stage"],
        "author": row["author"],
        "reviewer": row["reviewer"],
        "reworkAssignee": row["rework_assignee"],
        "roundNo": int(row["round_no"] or 1),
        "findings": _json_loads(row["findings_json"], []),
        "history": _json_loads(row["history_json"], []),
        "updatedAt": _iso(row["updated_at"]),
    }


def record_self_reported_verification(
    storage: Any,
    *,
    task_id: int,
    actor: str,
    command: str,
    passed: bool,
    summary: str = "",
    git_head: str = "",
    execution_id: str = "",
    output_tail: str = "",
) -> dict[str, Any]:
    ensure_schema(storage)
    cmd_text = _redact(str(command or "").strip())[:500]
    if not cmd_text:
        return {"ok": False, "error": "command is required"}
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            cur = storage.conn.execute(
                """
                INSERT INTO task_verifications(
                    task_id, execution_id, provenance, command, cwd, passed,
                    exit_code, duration_ms, git_head, summary, output_tail, actor, created_at
                ) VALUES(?, ?, 'self_reported', ?, '', ?, NULL, 0, ?, ?, ?, ?, ?)
                """,
                (
                    int(task_id),
                    str(execution_id or "")[:64],
                    cmd_text,
                    1 if passed else 0,
                    str(git_head or "")[:64],
                    _redact(str(summary or "").strip())[:1000],
                    _redact(str(output_tail or "").strip())[-4000:],
                    str(actor or "")[:64],
                    now,
                ),
            )
            row = storage.conn.execute(
                "SELECT * FROM task_verifications WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
    return {"ok": True, "verification": _row_to_verification(row)}


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _git_head(cwd: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip()[:32]
    except Exception:
        pass
    return ""


def run_gateway_verification(
    storage: Any,
    *,
    task_id: int,
    actor: str,
    command: list[str] | str,
    cwd: Path | str,
    allowed_roots: list[Path] | None = None,
    timeout_sec: int = 120,
    execution_id: str = "",
) -> dict[str, Any]:
    ensure_schema(storage)
    if isinstance(command, str):
        argv = shlex.split(command, posix=(os.name != "nt"))
        cmd_display = command.strip()
    else:
        argv = [str(x) for x in (command or []) if str(x)]
        cmd_display = " ".join(argv)
    if not argv:
        return {"ok": False, "error": "verification command is required"}

    work_dir = Path(cwd).expanduser().resolve()
    if not work_dir.is_dir():
        return {"ok": False, "error": f"cwd does not exist: {work_dir}"}
    if allowed_roots:
        if not any(_is_within_root(work_dir, Path(r)) for r in allowed_roots if r):
            return {"ok": False, "error": "cwd must reside inside the coordinated workspace or task worktree"}

    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            argv,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5, min(600, int(timeout_sec or 120))),
            creationflags=_CREATE_NO_WINDOW,
        )
        exit_code = int(proc.returncode)
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        out_s = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
        err_s = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
        combined = f"[timeout after {timeout_sec}s]\n{out_s}\n{err_s}".strip()
    except OSError as exc:
        return {"ok": False, "error": f"failed to execute command: {exc}"}

    duration_ms = int((time.monotonic() - t0) * 1000)
    passed = (exit_code == 0) and not timed_out
    tail = _redact(combined)[-4000:]
    head = _git_head(work_dir)
    summary = (
        f"gateway_verified {'PASS' if passed else 'FAIL'} (exit={exit_code}, {duration_ms}ms)"
        + (f" @ {head}" if head else "")
    )
    now = time.time()
    with storage._db_lock:
        with storage.conn:
            cur = storage.conn.execute(
                """
                INSERT INTO task_verifications(
                    task_id, execution_id, provenance, command, cwd, passed,
                    exit_code, duration_ms, git_head, summary, output_tail, actor, created_at
                ) VALUES(?, ?, 'gateway_verified', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(task_id),
                    str(execution_id or "")[:64],
                    _redact(cmd_display)[:500],
                    str(work_dir)[:500],
                    1 if passed else 0,
                    exit_code,
                    duration_ms,
                    head,
                    summary[:1000],
                    tail,
                    str(actor or "")[:64],
                    now,
                ),
            )
            row = storage.conn.execute(
                "SELECT * FROM task_verifications WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
    return {"ok": True, "verification": _row_to_verification(row)}


def list_verifications(storage: Any, task_id: int, limit: int = 20) -> list[dict[str, Any]]:
    ensure_schema(storage)
    cap = max(1, min(100, int(limit or 20)))
    with storage._db_lock:
        rows = storage.conn.execute(
            "SELECT * FROM task_verifications WHERE task_id = ? ORDER BY id DESC LIMIT ?",
            (int(task_id), cap),
        ).fetchall()
    return [_row_to_verification(r) for r in rows]


def verification_summary(storage: Any, task_id: int) -> dict[str, Any]:
    rows = list_verifications(storage, task_id, limit=50)
    gw = [r for r in rows if r["provenance"] == "gateway_verified"]
    sr = [r for r in rows if r["provenance"] != "gateway_verified"]
    return {
        "hasGatewayVerified": bool(gw),
        "gatewayVerifiedPassed": bool(gw and gw[0]["passed"]),
        "gatewayVerifiedCount": len(gw),
        "selfReportedCount": len(sr),
        "latestGatewayVerified": gw[0] if gw else None,
        "latestSelfReported": sr[0] if sr else None,
    }


def get_workflow(storage: Any, task_id: int) -> dict[str, Any]:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM task_workflows WHERE task_id = ?", (int(task_id),)
        ).fetchone()
    wf = _row_to_workflow(row, int(task_id))
    wf["verifications"] = verification_summary(storage, int(task_id))
    return wf


def advance_workflow(
    storage: Any,
    *,
    task_id: int,
    stage: str,
    actor: str,
    author_hint: str = "",
    to_agent: str = "",
    note: str = "",
    findings: list[str] | None = None,
    allow_same_reviewer: bool = False,
) -> dict[str, Any]:
    ensure_schema(storage)
    next_stage = str(stage or "").strip().lower()
    if next_stage not in VALID_STAGES:
        return {"ok": False, "error": f"invalid workflow stage {stage!r}; expected one of {VALID_STAGES}"}

    tid = int(task_id)
    now = time.time()
    clean_findings = [str(f).strip()[:400] for f in (findings or []) if str(f).strip()][:30]
    with storage._db_lock:
        row = storage.conn.execute(
            "SELECT * FROM task_workflows WHERE task_id = ?", (tid,)
        ).fetchone()
        cur = _row_to_workflow(row, tid)
        author = cur["author"] or str(author_hint or actor or "").strip()
        reviewer = cur["reviewer"]
        rework_assignee = cur["reworkAssignee"]
        round_no = int(cur["roundNo"] or 1)
        history = list(cur["history"] or [])
        target = str(to_agent or "").strip()

        if next_stage == "independent_review":
            chosen_reviewer = target or str(actor or "").strip()
            if chosen_reviewer and author and chosen_reviewer == author and not allow_same_reviewer:
                return {
                    "ok": False,
                    "error": "independent_review requires a reviewer distinct from the author (or pass allowSameReviewer=true)",
                }
            reviewer = chosen_reviewer or reviewer
        elif next_stage == "rework":
            round_no += 1
            if target:
                rework_assignee = target
            elif not rework_assignee and author:
                rework_assignee = author
        elif next_stage == "accepted":
            if target:
                reviewer = target
            elif not reviewer and actor:
                reviewer = str(actor)

        history.append({
            "at": _iso(now),
            "from": cur["stage"],
            "to": next_stage,
            "actor": str(actor or ""),
            "target": target,
            "note": str(note or "")[:400],
            "findingsCount": len(clean_findings),
        })
        history = history[-40:]
        with storage.conn:
            storage.conn.execute(
                """
                INSERT INTO task_workflows(
                    task_id, template, stage, author, reviewer, rework_assignee,
                    round_no, findings_json, history_json, updated_at
                ) VALUES(?, 'implement-review-rework', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    stage = excluded.stage,
                    author = excluded.author,
                    reviewer = excluded.reviewer,
                    rework_assignee = excluded.rework_assignee,
                    round_no = excluded.round_no,
                    findings_json = excluded.findings_json,
                    history_json = excluded.history_json,
                    updated_at = excluded.updated_at
                """,
                (
                    tid,
                    next_stage,
                    author[:80],
                    reviewer[:80],
                    rework_assignee[:80],
                    round_no,
                    _json_dumps(clean_findings if clean_findings else cur["findings"]),
                    _json_dumps(history),
                    now,
                ),
            )
        updated = storage.conn.execute(
            "SELECT * FROM task_workflows WHERE task_id = ?", (tid,)
        ).fetchone()
    wf = _row_to_workflow(updated, tid)
    wf["verifications"] = verification_summary(storage, tid)
    return {"ok": True, "workflow": wf}
