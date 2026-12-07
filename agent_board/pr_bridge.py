"""Line-level diff review comments and evidence-backed PR bridge for AllHarness."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any

from . import evidence_ledger, worktree_mgr
from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SCHEMA_DONE: set[int] = set()
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")


def ensure_schema(storage: Any) -> None:
    key = id(storage)
    if key in _SCHEMA_DONE:
        return
    with storage._db_lock:
        storage.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS diff_review_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL DEFAULT 0,
                file_path TEXT NOT NULL,
                line_no INTEGER NOT NULL DEFAULT 0,
                side TEXT NOT NULL DEFAULT 'new',
                body TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT 'operator',
                resolved INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_diff_comments_task ON diff_review_comments(task_id, file_path, id);
            """
        )
        storage.conn.commit()
    _SCHEMA_DONE.add(key)


def parse_unified_diff(patch_text: str, *, max_files: int = 80, max_lines_per_file: int = 400) -> list[dict[str, Any]]:
    """Parse a unified git diff string into per-file collapsible hunks with line numbers."""
    files: list[dict[str, Any]] = []
    cur_file: dict[str, Any] | None = None
    cur_hunk: dict[str, Any] | None = None
    old_ln = 0
    new_ln = 0

    for raw in str(patch_text or "").splitlines():
        if raw.startswith("diff --git "):
            if len(files) >= max_files:
                break
            parts = raw.split(" b/", 1)
            path = parts[1].strip() if len(parts) == 2 else raw[11:].strip()
            cur_file = {"path": path, "added": 0, "deleted": 0, "hunks": [], "truncated": False}
            files.append(cur_file)
            cur_hunk = None
            continue
        if cur_file is None:
            continue
        if raw.startswith("+++ ") or raw.startswith("--- ") or raw.startswith("index ") or raw.startswith("new file ") or raw.startswith("deleted file "):
            continue
        m = _HUNK_RE.match(raw)
        if m:
            old_ln = int(m.group(1))
            new_ln = int(m.group(2))
            cur_hunk = {"header": raw, "lines": []}
            cur_file["hunks"].append(cur_hunk)
            continue
        if cur_hunk is None:
            continue
        total_lines = sum(len(h["lines"]) for h in cur_file["hunks"])
        if total_lines >= max_lines_per_file:
            cur_file["truncated"] = True
            continue
        if raw.startswith("+"):
            cur_file["added"] += 1
            cur_hunk["lines"].append({"type": "add", "oldLine": None, "newLine": new_ln, "text": raw[1:]})
            new_ln += 1
        elif raw.startswith("-"):
            cur_file["deleted"] += 1
            cur_hunk["lines"].append({"type": "del", "oldLine": old_ln, "newLine": None, "text": raw[1:]})
            old_ln += 1
        else:
            text = raw[1:] if raw.startswith(" ") else raw
            cur_hunk["lines"].append({"type": "ctx", "oldLine": old_ln, "newLine": new_ln, "text": text})
            old_ln += 1
            new_ln += 1
    return files


def list_comments(storage: Any, task_id: int, *, file_path: str = "") -> list[dict[str, Any]]:
    ensure_schema(storage)
    with storage._db_lock:
        if file_path:
            rows = storage.conn.execute(
                "SELECT * FROM diff_review_comments WHERE task_id=? AND file_path=? ORDER BY id ASC",
                (int(task_id), str(file_path)),
            ).fetchall()
        else:
            rows = storage.conn.execute(
                "SELECT * FROM diff_review_comments WHERE task_id=? ORDER BY id ASC",
                (int(task_id),),
            ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "taskId": int(r["task_id"]),
            "filePath": r["file_path"],
            "lineNo": int(r["line_no"]),
            "side": r["side"],
            "body": r["body"],
            "author": r["author"],
            "resolved": bool(r["resolved"]),
            "createdAt": r["created_at"],
        }
        for r in rows
    ]


def add_comment(
    board: Any,
    task_id: int,
    file_path: str,
    line_no: int,
    body: str,
    *,
    side: str = "new",
    author: str = "operator",
    sync_board: bool = True,
) -> dict[str, Any]:
    ensure_schema(board.storage)
    clean_body = _redact_secrets(str(body or "").strip())
    clean_file = str(file_path or "").strip().replace("\\", "/")
    if not clean_file or not clean_body:
        raise ValueError("filePath and body are required")
    side_norm = "old" if str(side).lower() == "old" else "new"
    now = time.time()
    with board.storage._db_lock:
        cur = board.storage.conn.execute(
            """
            INSERT INTO diff_review_comments(task_id, file_path, line_no, side, body, author, resolved, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (int(task_id), clean_file, int(line_no or 0), side_norm, clean_body, str(author or "operator"), now),
        )
        cid = int(cur.lastrowid)
        board.storage.conn.commit()
    if sync_board and task_id > 0 and hasattr(board, "say"):
        try:
            board.say(task_id, str(author or "operator"), f"[Diff {clean_file}:{int(line_no or 0)}] {clean_body}")
        except Exception:
            pass
    items = [c for c in list_comments(board.storage, task_id, file_path=clean_file) if c["id"] == cid]
    return {"ok": True, "comment": items[0] if items else {"id": cid}}


def resolve_comment(storage: Any, comment_id: int, resolved: bool = True) -> dict[str, Any]:
    ensure_schema(storage)
    with storage._db_lock:
        storage.conn.execute(
            "UPDATE diff_review_comments SET resolved=? WHERE id=?",
            (1 if resolved else 0, int(comment_id)),
        )
        storage.conn.commit()
    return {"ok": True, "id": int(comment_id), "resolved": bool(resolved)}


def detect_pr_cli() -> dict[str, Any]:
    """Detect installed gh / glab CLI without opening console windows."""
    out: dict[str, Any] = {}
    for tool in ("gh", "glab"):
        exe = shutil.which(tool) or ""
        ok = False
        ver = ""
        if exe:
            try:
                proc = subprocess.run(
                    [exe, "--version"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_CREATE_NO_WINDOW,
                    timeout=5,
                )
                ok = proc.returncode == 0
                ver = (proc.stdout or proc.stderr or "").strip().splitlines()[0][:80] if ok else ""
            except (OSError, subprocess.SubprocessError):
                ok = False
        out[tool] = {"available": ok, "path": exe, "version": ver}
    return out


def build_pr_report(board: Any, task_id: int, *, title: str = "") -> dict[str, Any]:
    """Assemble an evidence-backed Markdown PR description for ``task_id``."""
    task, _, _ = board.storage.get_task_full(int(task_id))
    if not task:
        return {"ok": False, "error": f"Task #{task_id} not found"}

    wt_path = str(task.get("worktree") or "").strip() or str(board.repo_root)
    diff_info = worktree_mgr.diff_worktree(board.repo_root, wt_path) if wt_path and Path(wt_path).exists() else {"ok": False}
    verifs = evidence_ledger.list_verifications(board.storage, task_id=int(task_id))
    chain = evidence_ledger.verify_chain(board.storage, task_id=int(task_id))
    wf = evidence_ledger.get_workflow(board.storage, int(task_id))
    comments = list_comments(board.storage, int(task_id))
    unresolved = [c for c in comments if not c["resolved"]]

    gw_pass = [v for v in verifs if v.get("provenance") == "gateway_verified" and v.get("passed")]
    gw_fail = [v for v in verifs if v.get("provenance") == "gateway_verified" and not v.get("passed")]
    self_rep = [v for v in verifs if v.get("provenance") != "gateway_verified"]

    pr_title = str(title or "").strip() or f"[AllHarness #{task_id}] {task.get('title') or 'Task changes'}"
    lines = [
        f"## Summary",
        f"- **Task**: #{task_id} — {task.get('title') or ''}",
        f"- **Author / Agent**: `{task.get('agent') or 'unknown'}` ({task.get('client') or 'cli'})",
        f"- **Scope**: {', '.join(f'`{s}`' for s in (task.get('scope') or [])) or '_none declared_'}",
    ]
    if diff_info.get("ok"):
        lines.append(f"- **Branch**: `{diff_info.get('branch') or 'HEAD'}` · **Changed Files**: {diff_info.get('fileCount', 0)}")
    lines.extend([
        "",
        "## Verification Evidence Chain (AllHarness)",
        f"- **Chain Integrity**: `{chain.get('status')}` (head `{str(chain.get('headHash') or '')[:12]}` · {chain.get('count', 0)} records)",
        f"- **Gateway-Verified Checks**: {len(gw_pass)} passed, {len(gw_fail)} failed",
        f"- **Self-Reported Checks**: {len(self_rep)}",
    ])
    for v in verifs[:8]:
        badge = "PASS" if v.get("passed") else "FAIL"
        prov = v.get("provenance")
        lines.append(f"  - [{badge}] `{prov}` `{v.get('command') or ''}` (git `{str(v.get('gitHead') or '')[:8]}`)")

    if wf:
        lines.extend([
            "",
            "## Independent Review Gate",
            f"- **Stage**: `{wf.get('stage')}` (round {wf.get('roundNo', 1)})",
            f"- **Author**: `{wf.get('author') or task.get('agent') or '-'}` · **Reviewer**: `{wf.get('reviewer') or '-'}`",
        ])
    if unresolved:
        lines.extend(["", f"## Open Diff Review Comments ({len(unresolved)})"])
        for c in unresolved[:10]:
            lines.append(f"- `{c['filePath']}:{c['lineNo']}` ({c['author']}): {c['body']}")

    lines.extend([
        "",
        "## Git-Native Provenance & CI Gate",
        f"- **Anchor Note**: `allharness provenance anchor {task_id}` -> `refs/notes/allharness`",
        "- **Offline CI Verify**: `allharness verify-pr --range origin/main..HEAD`",
    ])

    body_md = _redact_secrets("\n".join(lines).strip() + "\n")
    return {
        "ok": True,
        "title": pr_title,
        "body": body_md,
        "branch": diff_info.get("branch", ""),
        "worktreePath": wt_path,
        "cli": detect_pr_cli(),
        "evidenceSummary": {
            "chainStatus": chain.get("status"),
            "headHash": chain.get("headHash", ""),
            "gatewayVerifiedPassed": len(gw_pass),
            "gatewayVerifiedFailed": len(gw_fail),
            "selfReported": len(self_rep),
            "workflowStage": (wf or {}).get("stage", "implement"),
            "unresolvedComments": len(unresolved),
        },
    }


def create_pr(
    board: Any,
    task_id: int,
    *,
    title: str = "",
    base: str = "",
    draft: bool = False,
    push: bool = False,
    dry_run: bool = True,
    provider: str = "auto",
    actor: str = "operator",
) -> dict[str, Any]:
    """Preview or create a GitHub/GitLab PR with the AllHarness evidence report."""
    report = build_pr_report(board, task_id, title=title)
    if not report.get("ok"):
        return report

    cli_map = report["cli"]
    chosen = str(provider or "auto").strip().lower()
    if chosen == "auto":
        chosen = "gh" if cli_map.get("gh", {}).get("available") else ("glab" if cli_map.get("glab", {}).get("available") else "gh")

    cmd = [chosen, "pr" if chosen == "gh" else "mr", "create", "--title", report["title"]]
    if base:
        cmd.extend(["--base" if chosen == "gh" else "--target-branch", str(base)])
    if draft:
        cmd.append("--draft")

    if dry_run:
        return {**report, "dryRun": True, "provider": chosen, "command": " ".join(cmd)}

    if not cli_map.get(chosen, {}).get("available"):
        return {**report, "ok": False, "error": f"CLI '{chosen}' is not installed or not on PATH", "provider": chosen}

    wt = Path(report["worktreePath"] or board.repo_root)
    if push and report.get("branch"):
        p_push = subprocess.run(
            ["git", "-C", str(wt), "push", "-u", "origin", str(report["branch"])],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            timeout=60,
        )
        if p_push.returncode != 0:
            return {**report, "ok": False, "error": f"git push failed: {(p_push.stderr or p_push.stdout).strip()}"}

    fd, body_file = tempfile.mkstemp(prefix="ah-pr-", suffix=".md")
    os.close(fd)
    try:
        Path(body_file).write_text(report["body"], encoding="utf-8")
        run_cmd = [*cmd, "--body-file" if chosen == "gh" else "--description-file", body_file]
        proc = subprocess.run(
            run_cmd,
            cwd=str(wt),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            timeout=60,
        )
        if proc.returncode != 0:
            return {**report, "ok": False, "error": (proc.stderr or proc.stdout).strip() or f"{chosen} failed"}
        pr_url = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
        if pr_url and hasattr(board, "say"):
            try:
                board.say(int(task_id), actor, f"Opened PR with AllHarness evidence report: {pr_url}")
            except Exception:
                pass
        return {**report, "ok": True, "dryRun": False, "provider": chosen, "prUrl": pr_url}
    finally:
        try:
            os.unlink(body_file)
        except OSError:
            pass


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    from .api import _json

    if not is_local or auth.get("role") != "operator":
        return _json(403, {"ok": False, "error": "Diff review and PR bridge require local operator authority"})

    if route == "/_board/api/diff-comments" and method in ("GET", "HEAD"):
        tid = int(query.get("taskId", [0])[0] or 0) if str(query.get("taskId", [""])[0]).isdigit() else 0
        fp = str(query.get("filePath", [""])[0] or "")
        return _json(200, {"ok": True, "items": list_comments(board.storage, tid, file_path=fp)})

    if route == "/_board/api/pr/preview" and method in ("GET", "HEAD"):
        tid = int(query.get("taskId", [0])[0] or 0) if str(query.get("taskId", [""])[0]).isdigit() else 0
        if tid <= 0:
            return _json(400, {"ok": False, "error": "Missing taskId"})
        res = build_pr_report(board, tid, title=str(query.get("title", [""])[0] or ""))
        return _json(200 if res.get("ok") else 400, res)

    if method == "POST":
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            return _json(400, {"ok": False, "error": "Invalid JSON body"})
        if route == "/_board/api/diff-comments":
            try:
                res = add_comment(
                    board,
                    int(payload.get("taskId") or 0),
                    str(payload.get("filePath") or ""),
                    int(payload.get("lineNo") or 0),
                    str(payload.get("body") or ""),
                    side=str(payload.get("side") or "new"),
                    author=str(payload.get("author") or "operator"),
                )
                return _json(200, res)
            except ValueError as exc:
                return _json(400, {"ok": False, "error": str(exc)})
        if route == "/_board/api/diff-comments/resolve":
            cid = int(payload.get("id") or 0)
            if cid <= 0:
                return _json(400, {"ok": False, "error": "Missing comment id"})
            return _json(200, resolve_comment(board.storage, cid, bool(payload.get("resolved", True))))
        if route == "/_board/api/pr/create":
            tid = int(payload.get("taskId") or 0)
            if tid <= 0:
                return _json(400, {"ok": False, "error": "Missing taskId"})
            res = create_pr(
                board,
                tid,
                title=str(payload.get("title") or ""),
                base=str(payload.get("base") or ""),
                draft=bool(payload.get("draft")),
                push=bool(payload.get("push")),
                dry_run=bool(payload.get("dryRun", True)),
                provider=str(payload.get("provider") or "auto"),
                actor=str(payload.get("actor") or "operator"),
            )
            return _json(200 if res.get("ok") else 400, res)

    return _json(404, {"ok": False, "error": "Unknown diff-comments / pr endpoint"})
