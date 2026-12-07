"""Non-invasive Git tree snapshots per agent turn for AllHarness.

Uses a temporary ``GIT_INDEX_FILE`` + ``git write-tree`` so snapshots never touch
the developer's real Git index or stash stack. Supports diffing against the
current workspace and safe one-click revert (with automatic pre-revert backup).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

from .session_discovery import _redact_secrets
from . import worktree_mgr

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SCHEMA_DONE: set[int] = set()


def ensure_schema(storage: Any) -> None:
    key = id(storage)
    if key in _SCHEMA_DONE:
        return
    with storage._db_lock:
        storage.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS turn_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL DEFAULT 0,
                session_id TEXT NOT NULL DEFAULT '',
                turn_no INTEGER NOT NULL DEFAULT 0,
                label TEXT NOT NULL DEFAULT '',
                repo_root TEXT NOT NULL DEFAULT '',
                worktree_path TEXT NOT NULL DEFAULT '',
                base_head TEXT NOT NULL DEFAULT '',
                tree_sha TEXT NOT NULL,
                changed_files_json TEXT NOT NULL DEFAULT '[]',
                file_count INTEGER NOT NULL DEFAULT 0,
                actor TEXT NOT NULL DEFAULT '',
                reverted_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_turn_snapshots_task ON turn_snapshots(task_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_turn_snapshots_sess ON turn_snapshots(session_id, id DESC);
            """
        )
        storage.conn.commit()
    _SCHEMA_DONE.add(key)


def _git_env_cmd(cwd: Path, args: list[str], *, extra_env: dict[str, str] | None = None, timeout: int = 20) -> tuple[int, str, str]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(cwd), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=_CREATE_NO_WINDOW,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _is_git_dir(path: Path) -> bool:
    code, out, _ = _git_env_cmd(path, ["rev-parse", "--is-inside-work-tree"], timeout=6)
    return code == 0 and out.strip().lower() == "true"


_SCRATCH_INDEX_TTL_SEC = 14 * 86400.0
_SCRATCH_INDEX_MAX_FILES = 32


def _resolve_scratch_index_path(wt: Path) -> Path | None:
    """Resolve persistent per-worktree scratch index under <gitCommonDir>/ah-checkpoint-indexes/."""
    code, out, _ = _git_env_cmd(wt, ["rev-parse", "--git-common-dir"], timeout=6)
    if code != 0 or not out.strip():
        return None
    common = Path(out.strip())
    if not common.is_absolute():
        common = (wt / common).resolve()
    idx_dir = common / "ah-checkpoint-indexes"
    try:
        idx_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        existing = sorted(
            (p for p in idx_dir.glob("*.idx") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for i, p in enumerate(existing):
            try:
                if i >= _SCRATCH_INDEX_MAX_FILES or (now - p.stat().st_mtime) > _SCRATCH_INDEX_TTL_SEC:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        return None
    import hashlib as _hashlib
    key = _hashlib.sha1(str(wt).lower().encode("utf-8", errors="ignore")).hexdigest()[:16]
    return idx_dir / f"{key}.idx"


def _seed_scratch_index_if_missing(wt: Path, scratch_idx: Path) -> None:
    if scratch_idx.is_file():
        return
    real_idx_code, real_idx_out, _ = _git_env_cmd(wt, ["rev-parse", "--git-path", "index"], timeout=6)
    if real_idx_code == 0 and real_idx_out.strip():
        real_idx_path = Path(real_idx_out.strip())
        if not real_idx_path.is_absolute():
            real_idx_path = wt / real_idx_path
        if real_idx_path.is_file():
            try:
                scratch_idx.write_bytes(real_idx_path.read_bytes())
            except OSError:
                pass


def capture_snapshot(
    storage: Any,
    repo_root: str | Path,
    worktree_path: str | Path = "",
    *,
    task_id: int = 0,
    session_id: str = "",
    turn_no: int = 0,
    label: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """Capture a full working-tree snapshot via Clean-HEAD fast path or persistent scratch Git index."""
    ensure_schema(storage)
    root = Path(repo_root).resolve()
    wt = Path(worktree_path).resolve() if str(worktree_path or "").strip() else root
    if not wt.is_dir() or not _is_git_dir(wt):
        return {"ok": False, "error": f"Not a valid Git working tree: {wt}"}

    code_h, out_h, _ = _git_env_cmd(wt, ["rev-parse", "HEAD"], timeout=8)
    base_head = out_h.strip() if code_h == 0 else ""

    _, out_st, _ = _git_env_cmd(wt, ["status", "--porcelain"], timeout=10)
    changed = [ln[3:].strip() for ln in out_st.splitlines() if len(ln) > 3]

    fast_path = ""
    tree_sha = ""
    if not changed and base_head:
        c_ht, out_ht, _ = _git_env_cmd(wt, ["rev-parse", f"{base_head}^{{tree}}"], timeout=8)
        if c_ht == 0 and out_ht.strip():
            tree_sha = out_ht.strip()
            fast_path = "clean-head"

    if not tree_sha:
        scratch_idx = _resolve_scratch_index_path(wt)
        ephemeral = scratch_idx is None
        if ephemeral:
            tmp_fd, tmp_name = tempfile.mkstemp(prefix="ah-idx-", suffix=".tmp")
            os.close(tmp_fd)
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            scratch_idx = Path(tmp_name)
        assert scratch_idx is not None
        _seed_scratch_index_if_missing(wt, scratch_idx)
        try:
            idx_env = {"GIT_INDEX_FILE": str(scratch_idx)}
            c_add, _, e_add = _git_env_cmd(wt, ["add", "-A"], extra_env=idx_env, timeout=25)
            if c_add != 0:
                err_low = e_add.lower()
                if ".lock" in err_low or "unable to create" in err_low:
                    return {"ok": False, "code": "git_index_locked", "error": f"git add -A blocked by lock file: {e_add.strip()}"}
                return {"ok": False, "error": f"git add -A failed: {e_add.strip()}"}
            c_tree, out_tree, e_tree = _git_env_cmd(wt, ["write-tree"], extra_env=idx_env, timeout=15)
            if c_tree != 0 or not out_tree.strip():
                return {"ok": False, "error": f"git write-tree failed: {e_tree.strip()}"}
            tree_sha = out_tree.strip()
            fast_path = "ephemeral-index" if ephemeral else "scratch-index"
        finally:
            if ephemeral:
                try:
                    scratch_idx.unlink(missing_ok=True)
                except OSError:
                    pass

    now = time.time()
    with storage._db_lock:
        if turn_no <= 0 and task_id > 0:
            row = storage.conn.execute(
                "SELECT COALESCE(MAX(turn_no), 0) FROM turn_snapshots WHERE task_id=?",
                (int(task_id),),
            ).fetchone()
            turn_no = int((row[0] if row else 0) or 0) + 1
        cur = storage.conn.execute(
            """
            INSERT INTO turn_snapshots(
                task_id, session_id, turn_no, label, repo_root, worktree_path,
                base_head, tree_sha, changed_files_json, file_count, actor, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(task_id or 0),
                str(session_id or ""),
                int(turn_no or 1),
                str(label or f"Turn #{turn_no or 1}")[:160],
                str(root),
                str(wt),
                base_head,
                tree_sha,
                json.dumps(changed[:200], ensure_ascii=False),
                len(changed),
                str(actor or ""),
                now,
            ),
        )
        snap_id = int(cur.lastrowid)
        storage.conn.commit()

    return {
        "ok": True,
        "fastPath": fast_path,
        "snapshot": get_snapshot(storage, snap_id),
    }


def _row_to_dict(row: Any) -> dict[str, Any]:
    if not row:
        return {}
    d = dict(row)
    try:
        files = json.loads(d.pop("changed_files_json", "[]") or "[]")
    except Exception:
        files = []
    return {
        "id": int(d["id"]),
        "taskId": int(d["task_id"]),
        "sessionId": d["session_id"],
        "turnNo": int(d["turn_no"]),
        "label": d["label"],
        "repoRoot": d["repo_root"],
        "worktreePath": d["worktree_path"],
        "baseHead": d["base_head"],
        "treeSha": d["tree_sha"],
        "changedFiles": files,
        "fileCount": int(d["file_count"]),
        "actor": d["actor"],
        "revertedAt": d["reverted_at"],
        "createdAt": d["created_at"],
    }


def get_snapshot(storage: Any, snapshot_id: int) -> dict[str, Any] | None:
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM turn_snapshots WHERE id=?", (int(snapshot_id),)).fetchone()
    return _row_to_dict(row) if row else None


def list_snapshots(
    storage: Any,
    *,
    task_id: int = 0,
    session_id: str = "",
    limit: int = 40,
) -> list[dict[str, Any]]:
    ensure_schema(storage)
    lim = max(1, min(200, int(limit or 40)))
    clauses: list[str] = []
    params: list[Any] = []
    if task_id > 0:
        clauses.append("task_id=?")
        params.append(int(task_id))
    if session_id:
        clauses.append("session_id=?")
        params.append(str(session_id))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM turn_snapshots {where} ORDER BY id DESC LIMIT ?"
    params.append(lim)
    with storage._db_lock:
        rows = storage.conn.execute(sql, tuple(params)).fetchall()
    return [_row_to_dict(r) for r in rows]


def diff_snapshot(storage: Any, snapshot_id: int) -> dict[str, Any]:
    snap = get_snapshot(storage, snapshot_id)
    if not snap:
        return {"ok": False, "error": f"Snapshot #{snapshot_id} not found"}
    wt = Path(snap["worktreePath"])
    if not wt.is_dir():
        return {"ok": False, "error": f"Worktree path missing: {wt}"}

    tmp_fd, tmp_idx = tempfile.mkstemp(prefix="ah-diff-", suffix=".tmp")
    os.close(tmp_fd)
    try:
        os.unlink(tmp_idx)
    except OSError:
        pass
    try:
        idx_env = {"GIT_INDEX_FILE": tmp_idx}
        _git_env_cmd(wt, ["add", "-A"], extra_env=idx_env, timeout=20)
        c_cur, cur_tree, _ = _git_env_cmd(wt, ["write-tree"], extra_env=idx_env, timeout=15)
        if c_cur != 0 or not cur_tree.strip():
            return {"ok": False, "error": "Unable to inspect current working tree"}
        _, numstat, _ = _git_env_cmd(wt, ["diff", "--numstat", snap["treeSha"], cur_tree.strip()], timeout=15)
        _, patch, _ = _git_env_cmd(wt, ["diff", snap["treeSha"], cur_tree.strip()], timeout=15)
    finally:
        try:
            os.unlink(tmp_idx)
        except OSError:
            pass

    redacted = _redact_secrets(patch)
    truncated = len(redacted) > 24_000
    if truncated:
        redacted = redacted[:24_000] + "\n... [diff truncated] ..."
    return {
        "ok": True,
        "snapshot": snap,
        "numstat": numstat.strip(),
        "patchPreview": redacted,
        "truncated": truncated,
    }


def is_restore_isolated(
    storage: Any,
    worktree_path: str | Path,
    *,
    repo_root: str | Path = "",
    task_id: int = 0,
    session_id: str = "",
    active_tasks: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Check whether any other active chat or task shares the target worktree."""
    target_norm = str(Path(worktree_path).resolve()).replace("\\", "/").rstrip("/").lower()
    repo_norm = str(Path(repo_root).resolve()).replace("\\", "/").rstrip("/").lower() if repo_root else ""
    conflicts: list[dict[str, Any]] = []

    if storage is not None and hasattr(storage, "conn"):
        try:
            with storage._db_lock:
                rows = storage.conn.execute(
                    "SELECT id, task_id, acp_session_id, cwd, status FROM chat_sessions WHERE status IN ('booting', 'ready', 'running', 'waiting')"
                ).fetchall()
            for r in rows:
                cwd_norm = str(Path(r["cwd"]).resolve()).replace("\\", "/").rstrip("/").lower() if r["cwd"] else ""
                if cwd_norm != target_norm:
                    continue
                if session_id and str(r["acp_session_id"] or "") == str(session_id):
                    continue
                if int(task_id or 0) > 0 and int(r["task_id"] or 0) == int(task_id):
                    continue
                conflicts.append({"kind": "chat_session", "id": int(r["id"]), "taskId": int(r["task_id"] or 0)})
        except Exception:
            pass

    for t in active_tasks or ():
        if not isinstance(t, dict):
            continue
        if str(t.get("status") or "") not in ("active", "waiting", "running", "queued"):
            continue
        if int(task_id or 0) > 0 and int(t.get("id") or 0) == int(task_id):
            continue
        t_wt = str(t.get("worktree") or "").strip()
        if t_wt:
            t_norm = str(Path(t_wt).resolve()).replace("\\", "/").rstrip("/").lower()
            if t_norm == target_norm:
                conflicts.append({"kind": "task", "id": int(t.get("id") or 0), "agent": str(t.get("agent") or "")})
        elif repo_norm and target_norm == repo_norm:
            conflicts.append({"kind": "task", "id": int(t.get("id") or 0), "agent": str(t.get("agent") or "")})

    return (len(conflicts) == 0), conflicts


def revert_snapshot(
    storage: Any,
    snapshot_id: int,
    *,
    actor: str = "operator",
    force: bool = False,
    active_tasks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    snap = get_snapshot(storage, snapshot_id)
    if not snap:
        return {"ok": False, "error": f"Snapshot #{snapshot_id} not found"}
    wt = Path(snap["worktreePath"]).resolve()
    root = Path(snap["repoRoot"]).resolve()
    if not wt.is_dir() or not _is_git_dir(wt):
        return {"ok": False, "error": f"Worktree path invalid: {wt}"}

    if not force:
        isolated, conflicts = is_restore_isolated(
            storage,
            wt,
            repo_root=root,
            task_id=int(snap.get("taskId") or 0),
            session_id=str(snap.get("sessionId") or ""),
            active_tasks=active_tasks,
        )
        if not isolated:
            return {
                "ok": False,
                "code": "shared_workspace",
                "conversationRewindOnly": True,
                "sharedWith": conflicts,
                "error": "工作区正被其他活跃会话或任务共享，已拒绝覆盖文件（仅允许对话回滚或传 force=True）",
            }

    backup = capture_snapshot(
        storage,
        root,
        wt,
        task_id=snap["taskId"],
        session_id=snap["sessionId"],
        label=f"pre-revert-backup (before #{snapshot_id})",
        actor=actor,
    )

    with worktree_mgr.git_repo_lock(root):
        _, tree_ls, _ = _git_env_cmd(wt, ["ls-tree", "-r", "--name-only", snap["treeSha"]], timeout=15)
        target_files = {ln.strip() for ln in tree_ls.splitlines() if ln.strip()}
        _, untracked_out, _ = _git_env_cmd(wt, ["ls-files", "--others", "--exclude-standard"], timeout=15)
        for rel in untracked_out.splitlines():
            rel_s = rel.strip()
            if not rel_s or rel_s in target_files:
                continue
            cand = (wt / rel_s).resolve()
            try:
                cand.relative_to(wt)
            except ValueError:
                continue
            if ".git" in cand.parts:
                continue
            if cand.is_file():
                try:
                    cand.unlink()
                except OSError:
                    pass

        c_rst, _, e_rst = _git_env_cmd(wt, ["read-tree", "--reset", "-u", snap["treeSha"]], timeout=25)
        if c_rst != 0:
            return {"ok": False, "error": f"git read-tree --reset -u failed: {e_rst.strip()}", "backup": backup.get("snapshot")}

    now = time.time()
    with storage._db_lock:
        storage.conn.execute("UPDATE turn_snapshots SET reverted_at=? WHERE id=?", (now, int(snapshot_id)))
        storage.conn.commit()
    return {
        "ok": True,
        "reverted": get_snapshot(storage, snapshot_id),
        "backup": backup.get("snapshot"),
    }


def maybe_capture_for_chat(manager: Any, chat: dict | None, *, text: str = "", actor: str = "") -> None:
    """Best-effort hook invoked by AcpChatManager before dispatching a turn."""
    try:
        if not isinstance(chat, dict):
            return
        tid = int(chat.get("taskId") or 0)
        cwd = str(chat.get("cwd") or getattr(getattr(manager, "runner", None), "repo_root", "") or "").strip()
        repo_root = str(getattr(getattr(manager, "runner", None), "repo_root", cwd) or cwd)
        if not cwd:
            return
        label = (str(text or "").strip().splitlines()[0] if text else "Agent turn")[:80]
        capture_snapshot(
            manager.storage,
            repo_root,
            cwd,
            task_id=tid,
            session_id=str(chat.get("id") or ""),
            label=label,
            actor=actor or "operator",
        )
    except Exception:
        pass


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    from .api import _json

    if not is_local or auth.get("role") != "operator":
        return _json(403, {"ok": False, "error": "Snapshot operations require local operator authority"})

    if route == "/_board/api/snapshots" and method in ("GET", "HEAD"):
        tid = int(query.get("taskId", [0])[0] or 0) if str(query.get("taskId", [""])[0]).isdigit() else 0
        sid = str(query.get("sessionId", [""])[0] or "")
        raw_lim = str(query.get("limit", ["40"])[0] or "40")
        limit = int(raw_lim) if raw_lim.isdigit() else 40
        return _json(200, {"ok": True, "items": list_snapshots(board.storage, task_id=tid, session_id=sid, limit=limit)})

    if route == "/_board/api/snapshots/diff" and method in ("GET", "HEAD"):
        snap_id = int(query.get("id", [0])[0] or 0) if str(query.get("id", [""])[0]).isdigit() else 0
        if snap_id <= 0:
            return _json(400, {"ok": False, "error": "Missing snapshot id"})
        res = diff_snapshot(board.storage, snap_id)
        return _json(200 if res.get("ok") else 400, res)

    if method == "POST":
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            return _json(400, {"ok": False, "error": "Invalid JSON body"})
        if route == "/_board/api/snapshots/capture":
            tid = int(payload.get("taskId") or 0) if str(payload.get("taskId") or "").isdigit() else 0
            wt = str(payload.get("worktreePath") or payload.get("path") or "").strip()
            if not wt and tid > 0:
                row, _, _ = board.storage.get_task_full(tid)
                wt = str((row or {}).get("worktree") or "").strip()
            res = capture_snapshot(
                board.storage,
                board.repo_root,
                wt or board.repo_root,
                task_id=tid,
                session_id=str(payload.get("sessionId") or ""),
                label=str(payload.get("label") or ""),
                actor=str(payload.get("actor") or "operator"),
            )
            return _json(200 if res.get("ok") else 400, res)
        if route == "/_board/api/snapshots/revert":
            raw_sid = payload.get("id") or payload.get("snapshotId") or 0
            try:
                snap_id = int(raw_sid)
            except (TypeError, ValueError):
                return _json(400, {"ok": False, "error": "Invalid snapshot id"})
            if snap_id <= 0:
                return _json(400, {"ok": False, "error": "Missing snapshot id"})
            active_tasks_snap: list[dict[str, Any]] = []
            try:
                with board.lock:
                    active_tasks_snap = [dict(t) for t in (board.state.get("tasks") or ()) if isinstance(t, dict)]
            except Exception:
                active_tasks_snap = []
            res = revert_snapshot(
                board.storage,
                snap_id,
                actor=str(payload.get("actor") or "operator"),
                force=bool(payload.get("force")),
                active_tasks=active_tasks_snap,
            )
            return _json(200 if res.get("ok") else (409 if res.get("code") == "shared_workspace" else 400), res)

    return _json(404, {"ok": False, "error": "Unknown snapshots endpoint"})
