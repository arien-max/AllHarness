"""Tests for security boundaries, lock canonicalization, worktree isolation, CLI, and cross-platform launcher."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_board import api, cli, client_launcher, server, session_discovery, store, worktree_mgr
from agent_board.store import Board


class SecurityAndCrossPlatformTest(unittest.TestCase):
    def test_resolve_task_id_alias_rejects_mismatch(self):
        payload = {"id": 1, "taskId": 2}
        tid, err = api._resolve_task_id_alias(payload)
        self.assertIsNone(tid)
        self.assertIn("冲突", err)

        same = {"id": 5, "taskId": "5"}
        tid2, err2 = api._resolve_task_id_alias(same)
        self.assertEqual(tid2, 5)
        self.assertEqual(err2, "")

    def test_norm_scope_collapses_path_aliases_and_blocks_lock(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            (root / "src" / "sub").mkdir(parents=True)
            (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

            self.assertEqual(store.norm_scope(["src\\a.py"]), ["src/a.py"])
            self.assertEqual(store.norm_scope(["src/sub/../a.py"]), ["src/a.py"])
            self.assertEqual(store.norm_scope(["src/../../etc/passwd"]), [])

            board = Board(root / "state", repo_root=root)
            try:
                r1 = board.acquire(agent="claude-code-fox", title="Lock a.py", scope=["src/a.py"])
                self.assertTrue(r1["ok"], r1)
                r2 = board.acquire(agent="codex-otter", title="Alias lock", scope=["src/sub/../a.py"])
                self.assertEqual(r2.get("decision"), "queued", r2)
                self.assertTrue(any(b.get("id") == 1 for b in (r2.get("blockers") or [])), r2)
            finally:
                board.close_db()

    def test_state_dir_exclusive_lock_blocks_double_start(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            state_dir = Path(td) / "state"
            fh = server._acquire_state_dir_lock(state_dir)
            try:
                with self.assertRaises(OSError):
                    server._acquire_state_dir_lock(state_dir)
            finally:
                server._release_state_dir_lock(fh)
            fh2 = server._acquire_state_dir_lock(state_dir)
            server._release_state_dir_lock(fh2)

    def test_server_read_request_body_enforces_max_bytes(self):
        class _FakeHandler:
            headers = {"Content-Length": str(server.MAX_BODY_BYTES + 1)}
            rfile = io.BytesIO(b"")

        body, status, err = server._read_request_body(_FakeHandler())  # type: ignore[arg-type]
        self.assertIsNone(body)
        self.assertEqual(status, 413)
        self.assertIn("too large", err)

        class _NegHandler:
            headers = {"Content-Length": "-5"}
            rfile = io.BytesIO(b"")

        body2, status2, _ = server._read_request_body(_NegHandler())  # type: ignore[arg-type]
        self.assertIsNone(body2)
        self.assertEqual(status2, 400)

    def test_worktree_dry_run_merge_never_modifies_main_repo(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td) / "repo"
            root.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True, capture_output=True)
            (root / "app.py").write_text("v = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            wt = root / ".agents" / "worktrees" / "lane-1"
            wt.parent.mkdir(parents=True)
            subprocess.run(["git", "worktree", "add", "-b", "lane-1", str(wt), "main"], cwd=root, check=True, capture_output=True)
            (wt / "app.py").write_text("v = 2\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=wt, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "lane change"], cwd=wt, check=True, capture_output=True)

            res = worktree_mgr.integrate_worktree(root, wt, mode="merge", dry_run=True)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res.get("dryRun"))
            self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "v = 1\n")

    def test_cli_nonzero_exit_demo_and_doctor_json(self):
        rc_fail = cli._print_json_or_text({"ok": False, "error": "conflict"}, as_json=True)
        self.assertEqual(rc_fail, 1)
        rc_ok = cli._print_json_or_text({"ok": True}, as_json=True)
        self.assertEqual(rc_ok, 0)

        buf_demo = io.StringIO()
        with mock.patch("sys.stdout", buf_demo):
            rc_demo = cli.main(["demo"])
        self.assertEqual(rc_demo, 0)
        self.assertTrue(len(buf_demo.getvalue()) > 0)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = cli.main(["doctor", "--workspace", td, "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertTrue(data["ok"])
            self.assertIn("terminal", data)
            self.assertIn("clipboard", data)
            self.assertIn("sessionRoots", data)

    def test_posix_terminal_launcher_schema_and_clipboard_fallback(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            runs_dir = Path(td) / "runs"
            spec = {"id": "codex", "label": "Codex", "resolvedPath": "/usr/local/bin/codex", "supportsExec": True}

            # Mocked macOS Terminal.app launch
            with mock.patch.object(client_launcher, "_is_windows", return_value=False), \
                 mock.patch.object(client_launcher.sys, "platform", "darwin"), \
                 mock.patch.object(client_launcher, "copy_to_host_clipboard", return_value=True), \
                 mock.patch("agent_board.client_launcher.subprocess.Popen") as popen:
                popen.return_value.pid = 4321
                res = client_launcher.open_cli_terminal(spec, td, runs_dir, prompt="hello", mode="chat")
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["launched"])
                self.assertEqual(res["terminal"], "Terminal.app")
                self.assertTrue(res["scriptPath"].endswith(".command"))
                for key in ("ok", "launched", "pid", "terminal", "scriptPath", "promptFile", "clipboardCopied", "command", "message", "error"):
                    self.assertIn(key, res)

            # Mocked Linux GUI terminal launch
            with mock.patch.object(client_launcher, "_is_windows", return_value=False), \
                 mock.patch.object(client_launcher.sys, "platform", "linux"), \
                 mock.patch.object(client_launcher, "_detect_linux_terminal", return_value=("gnome-terminal", ["gnome-terminal", "--", "sh"])), \
                 mock.patch.object(client_launcher, "copy_to_host_clipboard", return_value=False), \
                 mock.patch("agent_board.client_launcher.subprocess.Popen") as popen:
                popen.return_value.pid = 5678
                res_linux = client_launcher.open_cli_terminal(spec, td, runs_dir, prompt="hello", mode="chat")
                self.assertTrue(res_linux["ok"], res_linux)
                self.assertTrue(res_linux["launched"])
                self.assertEqual(res_linux["terminal"], "gnome-terminal")
                self.assertTrue(res_linux["scriptPath"].endswith(".sh"))

            # Mocked headless Linux (no graphical terminal available)
            with mock.patch.object(client_launcher, "_is_windows", return_value=False), \
                 mock.patch.object(client_launcher.sys, "platform", "linux"), \
                 mock.patch.object(client_launcher, "_detect_linux_terminal", return_value=None), \
                 mock.patch.object(client_launcher, "copy_to_host_clipboard", return_value=False):
                res_headless = client_launcher.open_cli_terminal(spec, td, runs_dir, prompt="hello", mode="chat")
                self.assertFalse(res_headless["ok"])
                self.assertFalse(res_headless["launched"])
                self.assertTrue(res_headless["scriptPath"].endswith(".sh"))
                self.assertIn("error", res_headless)

            # Clipboard fallback: pbcopy times out -> xsel succeeds
            with mock.patch.object(client_launcher.os, "name", "posix"), \
                 mock.patch("agent_board.client_launcher.shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("pbcopy", "xsel") else None), \
                 mock.patch("agent_board.client_launcher.subprocess.run") as srun:
                srun.side_effect = [
                    subprocess.TimeoutExpired("pbcopy", 3),
                    mock.Mock(returncode=0),
                ]
                self.assertTrue(client_launcher.copy_to_host_clipboard("hello"))

    def test_platform_data_home_macos_and_linux(self):
        fake_home = Path("/tmp/test-home")
        self.assertEqual(
            session_discovery._platform_data_home(fake_home, is_nt=False, platform_name="darwin"),
            fake_home / "Library" / "Application Support",
        )
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}, clear=False):
            self.assertEqual(
                session_discovery._platform_data_home(fake_home, is_nt=False, platform_name="linux"),
                fake_home / ".config",
            )


if __name__ == "__main__":
    unittest.main()
