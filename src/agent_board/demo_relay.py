"""Self-contained 3-Harness Collaboration Relay Demo (Claude Code -> Codex -> OpenCode)."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

if __package__:
    from . import api as board_api
    from . import pairing, server
    from .store import Board
else:
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import api as board_api  # noqa: E402
    from agent_board import pairing, server  # noqa: E402
    from agent_board.store import Board  # noqa: E402

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        creationflags=_CREATE_NO_WINDOW,
    )


def _api(gateway: str, token: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-Maintenance-Key": token, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(gateway + path, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=15.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, json.loads(body or "{}")


def _start_server(state_dir: Path, workspace: Path, token: str):
    board_api.TOKEN = token
    board_api.SECURITY_LOG = state_dir / "security.log"
    board = Board(state_dir=state_dir, repo_root=workspace)
    srv = server.server_class_for_host("127.0.0.1")(("127.0.0.1", 0), server.make_handler(board))
    port = int(srv.server_address[1])
    gw = f"http://127.0.0.1:{port}"
    board.gateway_url = gw
    board.hub.gateway_url = gw
    pairing.write_runtime_descriptor(state_dir, gateway_url=gw, host="127.0.0.1", port=port, workspace=workspace)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return board, srv, gw


def run_demo() -> dict[str, Any]:
    """Run the 3-harness collaboration relay, conflict, fencing, restart & SSE replay demo."""
    t0 = time.monotonic()
    old_token = board_api.TOKEN
    old_sec_log = board_api.SECURITY_LOG

    with tempfile.TemporaryDirectory(prefix="allharness-demo-", ignore_cleanup_errors=True) as td:
        root = Path(td)
        workspace = root / "demo-repo"
        state_dir = root / "private-state"
        workspace.mkdir()
        (workspace / "src").mkdir()
        calc = workspace / "src" / "calculator.py"
        test_calc = workspace / "test_calculator.py"
        calc.write_text("def add(a, b):\n    return a - b  # intentional bug\n", encoding="utf-8")
        test_calc.write_text(
            "import unittest\nfrom src.calculator import add\n\n"
            "class CalcTest(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n",
            encoding="utf-8",
        )
        _git(workspace, "init")
        _git(workspace, "config", "user.email", "demo@allharness.local")
        _git(workspace, "config", "user.name", "AllHarness Demo")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-m", "chore: initial buggy calculator")

        token = server.load_or_create_admin_token(state_dir)
        board, srv, gw = _start_server(state_dir, workspace, token)
        try:
            # 1. Auto-pair from workspace & Claude Code claims + acquires lock
            paired = pairing.discover_local_runtime(workspace)
            assert paired.get("gateway") == gw and paired.get("token") == token, paired

            st, acq1 = _api(gw, token, "POST", "/_board/api/v1/acquire", {
                "agent": "claude-code-1",
                "title": "Fix add() in calculator.py",
                "scope": ["src/calculator.py"],
                "harness": "claude-code",
            })
            assert st == 200 and acq1.get("decision") == "granted", acq1
            task_id = int(acq1["task"]["id"])

            # 2. Mid-flight file conflict: OpenCode attempts to acquire the same file -> queued
            st, acq2 = _api(gw, token, "POST", "/_board/api/v1/acquire", {
                "agent": "opencode-1",
                "title": "Also edit calculator.py",
                "scope": ["src/calculator.py"],
                "harness": "opencode",
            })
            assert st == 200 and acq2.get("decision") == "queued", acq2
            queued_task_id = int(acq2["task"]["id"])
            _api(gw, token, "POST", "/_board/api/v1/release", {"id": queued_task_id, "agent": "opencode-1", "note": "yielded"})

            # 3. Claude Code fixes half-way (off-by-one remains), runs gateway_verified test (FAIL) & records self-report
            calc.write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
            st, ver_fail = _api(gw, token, "POST", "/_board/api/v1/verify", {
                "id": task_id,
                "agent": "claude-code-1",
                "mode": "gateway",
                "command": [sys.executable, "-m", "unittest", "test_calculator.py"],
            })
            assert st == 200 and ver_fail["verification"]["provenance"] == "gateway_verified"
            assert ver_fail["verification"]["passed"] is False

            # 4. Handoff to Codex for independent review
            st, handoff1 = _api(gw, token, "POST", "/_board/api/v1/handoff", {
                "id": task_id,
                "agent": "claude-code-1",
                "to": "codex-reviewer",
                "stage": "independent_review",
                "note": "Implemented initial fix; test_add still failing, please review.",
            })
            assert st == 200 and handoff1["workflow"]["stage"] == "independent_review", handoff1
            handoff_sec = round(time.monotonic() - t0, 3)

            # 5. Execution idempotency + fencing + gateway restart + SSE replay
            st, b1 = _api(gw, token, "POST", "/_board/api/v1/executions/begin", {
                "taskId": task_id, "action": "review", "harness": "codex", "agent": "codex-reviewer", "idempotencyKey": "rev-1",
            })
            st2, b1_dup = _api(gw, token, "POST", "/_board/api/v1/executions/begin", {
                "taskId": task_id, "action": "review", "harness": "codex", "agent": "codex-reviewer", "idempotencyKey": "rev-1",
            })
            assert st == 200 and st2 == 200 and b1_dup.get("deduplicated") is True
            exec1 = b1["attempt"]["executionId"]

            st, b2 = _api(gw, token, "POST", "/_board/api/v1/executions/begin", {
                "taskId": task_id, "action": "review", "harness": "codex", "agent": "codex-reviewer", "idempotencyKey": "rev-2",
            })
            assert st == 200
            exec2 = b2["attempt"]["executionId"]

            # Late commit from exec1 must be fenced with HTTP 409
            st_late, late_res = _api(gw, token, "POST", "/_board/api/v1/executions/commit", {
                "executionId": exec1, "status": "completed",
            })
            assert st_late == 409 and late_res.get("fenced") is True and late_res.get("code") == "STALE_EXECUTION", late_res

            # Create an interrupted resumable chat session before restart
            chat = board.storage.create_chat_session(task_id=task_id, harness="codex", cwd=str(workspace), title="review")
            board.storage.update_chat_session(chat["id"], status="running", acp_session_id="thread-codex-demo")
            rev_before_restart = int(board.revision)

            # Restart standalone gateway against same state_dir
            srv.shutdown()
            srv.server_close()
            board.close_db()

            board, srv, gw = _start_server(state_dir, workspace, token)
            st, rec = _api(gw, token, "GET", "/_board/api/v1/recovery")
            assert st == 200 and rec["counts"]["resumable"] >= 1, rec

            # Emit one post-restart event and verify SSE replay from rev_before_restart - 1
            _api(gw, token, "POST", "/_board/api/v1/comment", {
                "id": task_id, "agent": "codex-reviewer", "text": "Post-restart SSE replay anchor",
            })
            conn = http.client.HTTPConnection("127.0.0.1", int(gw.rsplit(":", 1)[1]), timeout=5)
            conn.request("GET", "/_board/api/events", headers={
                "X-Maintenance-Key": token,
                "Last-Event-ID": str(max(1, rev_before_restart - 1)),
            })
            resp = conn.getresponse()
            assert resp.status == 200
            chunk = b""
            for _ in range(12):
                line = resp.fp.readline()
                if not line:
                    break
                chunk += line
                if b"event: snapshot" in chunk:
                    break
            conn.close()
            sse_text = chunk.decode("utf-8", "replace")
            assert "event: replay" in sse_text and "id:" in sse_text, sse_text

            # Commit exec2 cleanly
            st_c2, _ = _api(gw, token, "POST", "/_board/api/v1/executions/commit", {
                "executionId": exec2, "status": "completed",
            })
            assert st_c2 == 200

            # 6. Codex sends task to OpenCode for rework with finding
            st, handoff2 = _api(gw, token, "POST", "/_board/api/v1/handoff", {
                "id": task_id,
                "agent": "codex-reviewer",
                "to": "opencode-fixer",
                "stage": "rework",
                "note": "Remove + 1 in add()",
                "findings": ["src/calculator.py:2 returns a + b + 1 instead of a + b"],
            })
            assert st == 200 and handoff2["workflow"]["stage"] == "rework", handoff2

            # 7. OpenCode fixes calculator.py, runs gateway_verified test (PASS), Codex accepts & closes
            calc.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            st, ver_pass = _api(gw, token, "POST", "/_board/api/v1/verify", {
                "id": task_id,
                "agent": "opencode-fixer",
                "mode": "gateway",
                "command": [sys.executable, "-m", "unittest", "test_calculator.py"],
            })
            assert st == 200 and ver_pass["verification"]["passed"] is True

            st, wf_acc = _api(gw, token, "POST", "/_board/api/v1/workflow", {
                "id": task_id,
                "agent": "codex-reviewer",
                "stage": "accepted",
                "note": "Verified gateway_verified PASS",
            })
            assert st == 200 and wf_acc["workflow"]["stage"] == "accepted"
            assert wf_acc["workflow"]["verifications"]["gatewayVerifiedPassed"] is True

            st, rel = _api(gw, token, "POST", "/_board/api/v1/release", {
                "id": task_id, "agent": "claude-code-1", "note": "Accepted by codex-reviewer",
            })
            assert st == 200

            return {
                "ok": True,
                "harnesses": ["claude-code", "codex", "opencode"],
                "timeToFirstHandoffSec": handoff_sec,
                "manualContextCopies": 0,
                "conflictHandled": True,
                "duplicateRequestDeduplicated": True,
                "lateExecutionFenced": True,
                "restartRecoveryVerified": True,
                "sseReplayVerified": True,
                "gatewayVerifiedPass": True,
                "finalStage": wf_acc["workflow"]["stage"],
                "totalDurationSec": round(time.monotonic() - t0, 3),
            }
        finally:
            try:
                pairing.remove_runtime_descriptor(state_dir, workspace=workspace)
            except Exception:
                pass
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
            try:
                board.close_db()
            except Exception:
                pass
            board_api.TOKEN = old_token
            board_api.SECURITY_LOG = old_sec_log


if __name__ == "__main__":
    result = run_demo()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("ok") else 1)
