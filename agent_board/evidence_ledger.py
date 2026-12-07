"""Verification provenance ledger (gateway_verified vs self_reported) and 3-stage workflow."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from . import security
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
    created_at REAL NOT NULL,
    chain_seq INTEGER NOT NULL DEFAULT 0,
    prev_hash TEXT NOT NULL DEFAULT '',
    entry_hash TEXT NOT NULL DEFAULT '',
    signature TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_task_verif_task ON task_verifications(task_id, id DESC);

CREATE TABLE IF NOT EXISTS evidence_chain_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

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


def _read_chain_key(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        raw = path.read_bytes()
    except OSError:
        return ""
    if not raw or len(raw) > 256:
        return ""
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return ""
    if len(text) < 32 or any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        return ""
    return text


def _chain_key_path(storage: Any) -> Path:
    state_dir = Path(getattr(storage, "dir", "") or Path(getattr(storage, "db_path", ".")).parent)
    return state_dir / "evidence-chain-key"


def _load_existing_chain_key(storage: Any) -> str:
    return _read_chain_key(_chain_key_path(storage))


def _load_or_create_chain_key(storage: Any) -> str:
    """Load or create the local HMAC key for the evidence chain.

    The key lives in the private state directory, not in the database. This is
    tamper evidence for accidental corruption and casual log editing, not an
    audit-grade boundary: someone with write access to the same state directory
    can rotate or recompute the chain. SECURITY.md states that boundary.
    """
    path = _chain_key_path(storage)
    existing = _read_chain_key(path)
    if existing:
        return existing
    if path.exists() or path.is_symlink():
        raise ValueError("evidence-chain-key exists but is empty, malformed, or unsafe")

    key = secrets.token_urlsafe(36)
    if security.create_private_text_once(path, key + "\n", encoding="ascii"):
        return key
    existing = _read_chain_key(path)
    if not existing:
        raise ValueError("evidence-chain-key appeared during initialization but is unreadable")
    return existing


def _row_value(row: Any, name: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    try:
        return row[name]
    except (IndexError, KeyError):
        return default


def _canonical_entry(row: Any, seq: int, prev_hash: str) -> bytes:
    payload = {
        "chainVersion": 1,
        "seq": int(seq),
        "prevHash": str(prev_hash or ""),
        "taskId": int(_row_value(row, "task_id", 0) or 0),
        "executionId": str(_row_value(row, "execution_id") or ""),
        "provenance": str(_row_value(row, "provenance") or ""),
        "command": str(_row_value(row, "command") or ""),
        "cwd": str(_row_value(row, "cwd") or ""),
        "passed": bool(_row_value(row, "passed", 0)),
        "exitCode": _row_value(row, "exit_code", None),
        "durationMs": int(_row_value(row, "duration_ms", 0) or 0),
        "gitHead": str(_row_value(row, "git_head") or ""),
        "summary": str(_row_value(row, "summary") or ""),
        "outputTail": str(_row_value(row, "output_tail") or ""),
        "actor": str(_row_value(row, "actor") or ""),
        "createdAtUnix": float(_row_value(row, "created_at", 0) or 0),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _chain_parts(row: Any, seq: int, prev_hash: str, key: str) -> tuple[str, str]:
    entry_hash = hashlib.sha256(_canonical_entry(row, seq, prev_hash)).hexdigest()
    signature = hmac.new(key.encode("ascii"), entry_hash.encode("ascii"), hashlib.sha256).hexdigest()
    return entry_hash, signature


def _verification_columns(storage: Any) -> set[str]:
    return {str(r[1]) for r in storage.conn.execute("PRAGMA table_info(task_verifications)").fetchall()}


def _rows_have_valid_chain(rows: list[Any], key: str) -> bool:
    prev_hash = ""
    for expected_seq, row in enumerate(rows, 1):
        seq = int(row["chain_seq"] or 0)
        stored_prev = str(row["prev_hash"] or "")
        stored_hash = str(row["entry_hash"] or "")
        stored_sig = str(row["signature"] or "")
        calc_hash, calc_sig = _chain_parts(row, seq, stored_prev, key)
        if not hmac.compare_digest(calc_hash, stored_hash) or not hmac.compare_digest(calc_sig, stored_sig):
            return False
        if seq != expected_seq or stored_prev != prev_hash:
            return False
        prev_hash = stored_hash
    return True


def _write_chain_head(conn: Any, seq: int, head: str) -> None:
    conn.execute(
        """
        INSERT INTO evidence_chain_meta(key, value) VALUES('head', ?), ('count', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(head or ""), str(int(seq or 0))),
    )


def _read_chain_head(conn: Any) -> dict[str, Any]:
    try:
        rows = conn.execute("SELECT key, value FROM evidence_chain_meta WHERE key IN ('head', 'count')").fetchall()
    except Exception:
        return {"head": "", "count": 0}
    data = {str(r["key"]): str(r["value"]) for r in rows}
    try:
        count = int(data.get("count") or 0)
    except (TypeError, ValueError):
        count = -1
    return {"head": data.get("head") or "", "count": count}


def _backfill_chain_locked(storage: Any, *, allow_legacy_backfill: bool) -> None:
    rows = storage.conn.execute("SELECT * FROM task_verifications ORDER BY id ASC").fetchall()
    if not rows:
        return
    missing = int(storage.conn.execute(
        "SELECT COUNT(*) FROM task_verifications WHERE entry_hash = '' OR chain_seq = 0"
    ).fetchone()[0])
    if not missing:
        # v0.2 chain rows written before the head anchor existed are anchored
        # once here, but only when their existing links and signatures verify.
        key = _load_existing_chain_key(storage)
        if key and not _read_chain_head(storage.conn)["head"] and _rows_have_valid_chain(rows, key):
            last = rows[-1]
            with storage.conn:
                _write_chain_head(storage.conn, int(last["chain_seq"] or len(rows)), str(last["entry_hash"] or ""))
        return
    if not allow_legacy_backfill:
        # Once chain columns exist, empty/zero chain fields are corruption or
        # tampering, not legacy rows. Never repair them silently on restart.
        return
    key = _load_or_create_chain_key(storage)
    with storage.conn:
        if not storage.conn.in_transaction:
            storage.conn.execute("BEGIN IMMEDIATE")
        prev_hash = ""
        for seq, row in enumerate(rows, 1):
            entry_hash, signature = _chain_parts(row, seq, prev_hash, key)
            storage.conn.execute(
                "UPDATE task_verifications SET chain_seq = ?, prev_hash = ?, entry_hash = ?, signature = ? WHERE id = ?",
                (seq, prev_hash, entry_hash, signature, int(row["id"])),
            )
            prev_hash = entry_hash
        _write_chain_head(storage.conn, len(rows), prev_hash)


def ensure_schema(storage: Any) -> None:
    if storage is None or getattr(storage, "_evidence_ledger_schema_ready", False):
        return
    with storage._db_lock:
        if getattr(storage, "_evidence_ledger_schema_ready", False):
            return
        pre_cols = _verification_columns(storage)
        had_chain_schema = {"chain_seq", "prev_hash", "entry_hash", "signature"} <= pre_cols
        with storage.conn:
            storage.conn.executescript(_SCHEMA_SQL)
            cols = _verification_columns(storage)
            for column, ddl in (
                ("chain_seq", "ALTER TABLE task_verifications ADD COLUMN chain_seq INTEGER NOT NULL DEFAULT 0"),
                ("prev_hash", "ALTER TABLE task_verifications ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''"),
                ("entry_hash", "ALTER TABLE task_verifications ADD COLUMN entry_hash TEXT NOT NULL DEFAULT ''"),
                ("signature", "ALTER TABLE task_verifications ADD COLUMN signature TEXT NOT NULL DEFAULT ''"),
            ):
                if column not in cols:
                    storage.conn.execute(ddl)
        _backfill_chain_locked(storage, allow_legacy_backfill=not had_chain_schema)
        with storage.conn:
            storage.conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_task_verif_chain_seq ON task_verifications(chain_seq) WHERE chain_seq > 0"
            )
        storage._evidence_ledger_schema_ready = True


def _insert_verification_row(storage: Any, fields: dict[str, Any]) -> Any:
    key = _load_or_create_chain_key(storage)
    with storage._db_lock:
        with storage.conn:
            if not storage.conn.in_transaction:
                storage.conn.execute("BEGIN IMMEDIATE")
            last = storage.conn.execute(
                "SELECT chain_seq, entry_hash FROM task_verifications ORDER BY chain_seq DESC, id DESC LIMIT 1"
            ).fetchone()
            seq = int(last["chain_seq"] if last else 0) + 1
            prev_hash = str(last["entry_hash"] if last else "")
            entry_hash, signature = _chain_parts(fields, seq, prev_hash, key)
            cur = storage.conn.execute(
                """
                INSERT INTO task_verifications(
                    task_id, execution_id, provenance, command, cwd, passed,
                    exit_code, duration_ms, git_head, summary, output_tail, actor,
                    created_at, chain_seq, prev_hash, entry_hash, signature
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(fields.get("task_id") or 0),
                    str(fields.get("execution_id") or "")[:64],
                    str(fields.get("provenance") or "self_reported"),
                    str(fields.get("command") or ""),
                    str(fields.get("cwd") or ""),
                    1 if fields.get("passed") else 0,
                    fields.get("exit_code"),
                    int(fields.get("duration_ms") or 0),
                    str(fields.get("git_head") or "")[:64],
                    str(fields.get("summary") or "")[:1000],
                    str(fields.get("output_tail") or "")[-4000:],
                    str(fields.get("actor") or "")[:64],
                    float(fields.get("created_at") or time.time()),
                    seq,
                    prev_hash,
                    entry_hash,
                    signature,
                ),
            )
            _write_chain_head(storage.conn, seq, entry_hash)
            return storage.conn.execute(
                "SELECT * FROM task_verifications WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()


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
        "chain": {
            "scheme": "hmac-sha256-chain-v1",
            "seq": int(row["chain_seq"] or 0),
            "prevHash": row["prev_hash"] or "",
            "entryHash": row["entry_hash"] or "",
            "signature": row["signature"] or "",
        },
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
    row = _insert_verification_row(storage, {
        "task_id": int(task_id),
        "execution_id": str(execution_id or "")[:64],
        "provenance": "self_reported",
        "command": cmd_text,
        "cwd": "",
        "passed": bool(passed),
        "exit_code": None,
        "duration_ms": 0,
        "git_head": str(git_head or "")[:64],
        "summary": _redact(str(summary or "").strip())[:1000],
        "output_tail": _redact(str(output_tail or "").strip())[-4000:],
        "actor": str(actor or "")[:64],
        "created_at": time.time(),
    })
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


def _split_windows_command_line(text: str) -> list[str]:
    args: list[str] = []
    cur: list[str] = []
    in_quotes = False
    backslashes = 0
    token_started = False
    for ch in str(text or ""):
        if ch == "\\":
            backslashes += 1
            token_started = True
            continue
        if ch == '"':
            cur.append("\\" * (backslashes // 2))
            if backslashes % 2:
                cur.append('"')
            else:
                in_quotes = not in_quotes
            backslashes = 0
            token_started = True
            continue
        if ch in " \t" and not in_quotes:
            cur.append("\\" * backslashes)
            backslashes = 0
            if token_started or cur:
                args.append("".join(cur))
                cur = []
                token_started = False
            continue
        cur.append("\\" * backslashes)
        backslashes = 0
        cur.append(ch)
        token_started = True
    cur.append("\\" * backslashes)
    if token_started or cur:
        args.append("".join(cur))
    return args


def _split_command(command: str) -> list[str]:
    if os.name == "nt":
        return _split_windows_command_line(command)
    return shlex.split(command, posix=True)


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
    sandbox: str = "local",
    network_policy: str = "none",
    sanitize_env: bool = False,
) -> dict[str, Any]:
    ensure_schema(storage)
    if isinstance(command, str):
        argv = _split_command(command)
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

    sandbox_kind = str(sandbox or "local").strip().lower()
    if sandbox_kind != "local" or sanitize_env:
        from . import sandbox_runner
        sres = sandbox_runner.execute_sandboxed(
            argv,
            work_dir,
            backend=sandbox_kind,
            network=network_policy,
            timeout_sec=timeout_sec,
        )
        if not sres.get("ok"):
            return {"ok": False, "error": sres.get("error") or "sandbox execution failed"}
        exit_code = int(sres.get("exitCode", -1))
        timed_out = bool(sres.get("timedOut"))
        duration_ms = int(sres.get("durationMs") or 0)
        combined = str(sres.get("output") or "")
        passed = bool(sres.get("passed"))
        sandbox_tag = f" [sandbox={sres.get('backend', sandbox_kind)}]"
    else:
        t0 = time.monotonic()
        timed_out = False
        try:
            proc = subprocess.run(
                argv,
                cwd=str(work_dir),
                stdin=subprocess.DEVNULL,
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
        sandbox_tag = ""

    tail = _redact(combined)[-4000:]
    head = _git_head(work_dir)
    summary = (
        f"gateway_verified {'PASS' if passed else 'FAIL'} (exit={exit_code}, {duration_ms}ms){sandbox_tag}"
        + (f" @ {head}" if head else "")
    )
    row = _insert_verification_row(storage, {
        "task_id": int(task_id),
        "execution_id": str(execution_id or "")[:64],
        "provenance": "gateway_verified",
        "command": _redact(cmd_display)[:500],
        "cwd": str(work_dir)[:500],
        "passed": bool(passed),
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "git_head": head,
        "summary": summary[:1000],
        "output_tail": tail,
        "actor": str(actor or "")[:64],
        "created_at": time.time(),
    })
    return {"ok": True, "verification": _row_to_verification(row)}


def verify_chain(storage: Any, task_id: int | None = None) -> dict[str, Any]:
    """Verify hash links, HMAC signatures, and head anchor for the verification ledger.

    Even when ``task_id`` is supplied (partial project-scoped view), the server
    verifies full hash-chain continuity and anchor integrity so deleted rows
    within or across tasks are always detected without leaking other tasks' IDs.
    """
    ensure_schema(storage)
    partial = task_id is not None
    tid_filter = int(task_id) if partial else None
    all_rows = []
    last_seq = -1
    last_id = 0
    with storage._db_lock:
        while True:
            batch = storage.conn.execute(
                "SELECT * FROM task_verifications WHERE (chain_seq > ? OR (chain_seq = ? AND id > ?)) ORDER BY chain_seq ASC, id ASC LIMIT 2000",
                (last_seq, last_seq, last_id),
            ).fetchall()
            if not batch:
                break
            all_rows.extend(batch)
            last_seq = int(batch[-1]["chain_seq"] or 0)
            last_id = int(batch[-1]["id"] or 0)
            if len(batch) < 2000:
                break
        anchor = _read_chain_head(storage.conn)
    task_rows = [r for r in all_rows if int(r["task_id"]) == tid_filter] if partial else all_rows
    key_path = _chain_key_path(storage)
    key_present = key_path.exists() or key_path.is_symlink()
    key = _load_existing_chain_key(storage) if all_rows or key_present else ""
    if key_present and not key:
        raise ValueError("evidence-chain-key exists but is empty, malformed, or unsafe")

    first_mismatch: dict[str, Any] | None = None
    if all_rows and not key:
        r0 = task_rows[0] if task_rows else all_rows[0]
        first_mismatch = {
            "id": int(r0["id"]) if (not partial or int(r0["task_id"]) == tid_filter) else None,
            "taskId": int(r0["task_id"]) if (not partial or int(r0["task_id"]) == tid_filter) else None,
            "seq": int(r0["chain_seq"] or 0),
            "kind": "key_missing_or_malformed",
        }
    prev_hash = ""
    expected_seq = 1
    full_head = ""
    for row in all_rows if key else []:
        seq = int(row["chain_seq"] or 0)
        stored_prev = str(row["prev_hash"] or "")
        stored_hash = str(row["entry_hash"] or "")
        stored_sig = str(row["signature"] or "")
        calc_hash, calc_sig = _chain_parts(row, seq, stored_prev, key)
        mismatch = ""
        if not hmac.compare_digest(calc_hash, stored_hash):
            mismatch = "entry_hash"
        elif not hmac.compare_digest(calc_sig, stored_sig):
            mismatch = "signature"
        elif seq != expected_seq or stored_prev != prev_hash:
            mismatch = "chain_link"
        if mismatch and first_mismatch is None:
            same_task = (not partial) or (int(row["task_id"]) == tid_filter)
            first_mismatch = {
                "id": int(row["id"]) if same_task else None,
                "taskId": int(row["task_id"]) if same_task else None,
                "seq": seq,
                "kind": mismatch,
            }
        expected_seq += 1
        prev_hash = stored_hash
        full_head = stored_hash

    if first_mismatch is None:
        anchor_head = str(anchor.get("head") or "")
        anchor_count = int(anchor.get("count") or 0)
        if all_rows and not anchor_head:
            last = all_rows[-1]
            same_task = (not partial) or (int(last["task_id"]) == tid_filter)
            first_mismatch = {
                "id": int(last["id"]) if same_task else None,
                "taskId": int(last["task_id"]) if same_task else None,
                "seq": int(last["chain_seq"] or 0),
                "kind": "head_missing",
            }
        elif all_rows and (anchor_head != full_head or anchor_count != len(all_rows)):
            last = all_rows[-1]
            same_task = (not partial) or (int(last["task_id"]) == tid_filter)
            first_mismatch = {
                "id": int(last["id"]) if same_task else None,
                "taskId": int(last["task_id"]) if same_task else None,
                "seq": int(last["chain_seq"] or 0),
                "kind": "head_mismatch",
            }
        elif not all_rows and (anchor_head or anchor_count > 0):
            first_mismatch = {"id": None, "taskId": None, "seq": anchor_count, "kind": "chain_empty"}

    head = str(task_rows[-1]["entry_hash"] or "") if (partial and task_rows) else ("" if partial else full_head)
    return {
        "valid": first_mismatch is None,
        "checked": len(task_rows),
        "empty": len(task_rows) == 0,
        "partial": bool(partial),
        "scheme": "hmac-sha256-chain-v1",
        "head": head,
        "anchored": bool(str(anchor.get("head") or "")),
        "anchorCount": int(anchor.get("count") or 0),
        "firstMismatch": first_mismatch,
        "boundary": "tamper-evident local ledger; not audit-grade without external anchoring",
    }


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
            actor_name = str(actor or "").strip()
            if not allow_same_reviewer:
                if cur["stage"] not in ("independent_review", "rework") or not reviewer:
                    return {
                        "ok": False,
                        "error": "accepted requires passing through independent_review with a designated reviewer first (or pass allowSameReviewer=true)",
                    }
                if not actor_name or (author and actor_name == author):
                    return {
                        "ok": False,
                        "error": "accepted requires an independent reviewer distinct from the author (or pass allowSameReviewer=true)",
                    }
                if reviewer and actor_name != reviewer:
                    return {
                        "ok": False,
                        "error": f"accepted must be performed by designated reviewer {reviewer!r}, got {actor_name!r} (or pass allowSameReviewer=true)",
                    }
                vsum = verification_summary(storage, tid)
                if not vsum.get("gatewayVerifiedPassed"):
                    return {
                        "ok": False,
                        "error": "accepted requires at least one passing gateway_verified check on record (run `allharness verify` / `--verify-cmd` first, or pass allowSameReviewer=true)",
                    }
            if target:
                reviewer = target
            elif not reviewer and actor_name:
                reviewer = actor_name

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
