"""60-second doctor & quickstart walkthrough for AllHarness.

Provides zero-config onboarding:
- ``run_doctor``: checks Python 3.11+, Git & ``merge-tree``, SQLite FTS5, installed
  AI CLIs, available sandbox backends, and cleanroom host-coupling status.
- ``run_quickstart``: runs ``doctor``, builds a live ``<=2k``-token 4D context pack
  on the workspace, simulates a dual-agent collision + anti-hallucination
  ``self_reported`` vs ``gateway_verified`` gate in an isolated temp board,
  and outputs copy-paste MCP & Zed ACP snippets.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

import os
from . import evidence_ledger, platform_compat, project_policy, repo_context, sandbox_runner

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CLI_CANDIDATES = ("claude", "codex", "opencode", "gemini", "devin", "aider", "gh")


def _check_git_version() -> dict[str, Any]:
    git_bin = shutil.which("git") or ""
    if not git_bin:
        return {"available": False, "version": "", "mergeTreeSupported": False}
    try:
        proc = subprocess.run(
            [git_bin, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        ver_line = (proc.stdout or "").strip()
        return {
            "available": proc.returncode == 0,
            "version": ver_line,
            "mergeTreeSupported": "2." in ver_line or "3." in ver_line,
        }
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "version": "", "mergeTreeSupported": False}


def _check_fts5() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _fts_probe USING fts5(body)")
        conn.close()
        return True
    except sqlite3.Error:
        return False


def run_doctor(workspace_root: str | Path = ".") -> dict[str, Any]:
    """Run comprehensive environment diagnostics for AllHarness."""
    ws = Path(workspace_root).resolve()
    py_ok = sys.version_info >= (3, 11)
    git_info = _check_git_version()
    fts5_ok = _check_fts5()
    cli_paths = {name: platform_compat.resolve_cli_binary(name) for name in _CLI_CANDIDATES}
    clis = {name: bool(path) for name, path in cli_paths.items()}
    sandboxes = sandbox_runner.detect_backends()
    policy = project_policy.serialize_policy(project_policy.load_project_policy(ws))
    return {
        "ok": py_ok and git_info["available"] and fts5_ok,
        "workspace": str(ws),
        "platform": {
            "os": os.name,
            "sysPlatform": sys.platform,
            "caseSensitiveFs": platform_compat.is_case_sensitive_fs(),
        },
        "python": {
            "version": sys.version.split()[0],
            "ok": py_ok,
        },
        "git": git_info,
        "sqliteFts5": fts5_ok,
        "detectedClis": [k for k, v in clis.items() if v],
        "cliMatrix": clis,
        "cliPaths": {k: v for k, v in cli_paths.items() if v},
        "sandboxBackends": sandboxes,
        "policy": policy,
    }


def run_quickstart(workspace_root: str | Path = ".") -> dict[str, Any]:
    """Run a <5s interactive quickstart demonstrating context packing, lock arbitration, and evidence gating."""
    t0 = time.monotonic()
    ws = Path(workspace_root).resolve()
    diag = run_doctor(ws)

    pack = repo_context.build_context_pack(ws, "main entry server router", budget_tokens=1500, files_only=True)

    # Isolated in-temp Board simulation: collision block + anti-hallucination gate
    with tempfile.TemporaryDirectory(prefix="ah-quickstart-", ignore_cleanup_errors=True) as tmp:
        from .store import Board
        board = Board(Path(tmp) / "board")
        try:
            c1 = board.claim(agent="claude-worker", title="Edit auth module", scope=["src/auth.py"])
            c2 = board.claim(agent="codex-worker", title="Also edit auth module", scope=["src/auth.py"])
            tid = int((c1.get("task") or {}).get("id") or 1)

            evidence_ledger.record_self_reported_verification(
                board.storage,
                task_id=tid,
                actor="claude-worker",
                command="pytest -q",
                passed=True,
                summary="self-reported pass",
            )
            blocked_accept = evidence_ledger.advance_workflow(
                board.storage,
                task_id=tid,
                stage="accepted",
                actor="claude-worker",
                author_hint="claude-worker",
                note="attempt self-accept without gateway_verified",
            )
            gw_ok = evidence_ledger.run_gateway_verification(
                board.storage,
                task_id=tid,
                actor="gateway",
                command=[sys.executable, "-c", "print('ok')"],
                cwd=Path(tmp),
                allowed_roots=[Path(tmp)],
            )
            evidence_ledger.advance_workflow(
                board.storage,
                task_id=tid,
                stage="independent_review",
                actor="claude-worker",
                author_hint="claude-worker",
                to_agent="codex-reviewer",
                note="ready for independent review",
            )
            accepted = evidence_ledger.advance_workflow(
                board.storage,
                task_id=tid,
                stage="accepted",
                actor="codex-reviewer",
                author_hint="claude-worker",
                note="verified diff and gateway_verified check",
            )
        finally:
            board.close_db()

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    snippets = {
        "claudeCodeMcp": f'claude mcp add --transport http allharness "http://127.0.0.1:8790/_board/mcp"',
        "zedAcpServer": {
            "agent_servers": {
                "AllHarness": {
                    "command": "allharness",
                    "args": ["acp-serve", "--workspace", str(ws)],
                }
            }
        },
        "stdioMcp": {
            "command": "allharness-mcp",
            "args": ["--agent", "my-agent", "--workspace", str(ws)],
        },
    }
    return {
        "ok": True,
        "elapsedMs": elapsed_ms,
        "doctor": diag,
        "contextPackSample": {
            "ok": pack.get("ok"),
            "estimatedTokens": pack.get("estimatedTokens"),
            "scannedFiles": (pack.get("stats") or {}).get("scannedFiles", 0),
            "suggestedScope": pack.get("suggestedScope", []),
        },
        "simulation": {
            "collisionBlocked": not bool(c2.get("ok")),
            "selfAcceptBlocked": not bool(blocked_accept.get("ok")),
            "gatewayVerifiedPassed": bool((gw_ok.get("verification") or {}).get("passed")),
            "distinctReviewerAccepted": bool(accepted.get("ok")),
        },
        "nextSnippets": snippets,
    }


def render_quickstart_markdown(report: dict[str, Any]) -> str:
    sim = report.get("simulation") or {}
    doc = report.get("doctor") or {}
    ctx = report.get("contextPackSample") or {}
    lines = [
        "# AllHarness Quickstart Report",
        f"- Python `{doc.get('python', {}).get('version')}` | Git: `{doc.get('git', {}).get('version')}` | FTS5: `{doc.get('sqliteFts5')}`",
        f"- Detected CLIs: {', '.join(doc.get('detectedClis') or []) or 'none'}",
        f"- Context Pack Sample: `{ctx.get('estimatedTokens', 0)}` tokens across `{ctx.get('scannedFiles', 0)}` files",
        "",
        "## Live Protocol Guarantees Verified",
        f"- Concurrent Same-File Collision Blocked: `{sim.get('collisionBlocked')}`",
        f"- Fake `self_reported` Self-Accept Blocked: `{sim.get('selfAcceptBlocked')}`",
        f"- Daemon `gateway_verified` Passed: `{sim.get('gatewayVerifiedPassed')}`",
        f"- Distinct-Reviewer `accepted` Gate Passed: `{sim.get('distinctReviewerAccepted')}`",
        "",
        "## Connect Your Editor / CLI",
        "```json",
        json.dumps((report.get("nextSnippets") or {}).get("zedAcpServer") or {}, ensure_ascii=False, indent=2),
        "```",
    ]
    return "\n".join(lines)
