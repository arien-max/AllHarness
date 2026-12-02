"""Tests for security boundaries, worktree isolation, CLI, and cross-platform launcher."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_board import cli, client_launcher, store, worktree_mgr
from agent_board.store import Board


class SecurityAndCrossPlatformTest(unittest.TestCase):
    def test_scope_claim_and_exclusive_lock_queueing(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            (root / "src" / "sub").mkdir(parents=True)
            (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

            self.assertEqual(store.norm_scope(["src\\a.py"]), ["src/a.py"])

            board = Board(root / "state", repo_root=root)
            try:
                r1 = board.acquire(agent="claude-code-fox", title="Lock a.py", scope=["src/a.py"])
                self.assertTrue(r1["ok"], r1)
                r2 = board.acquire(agent="codex-otter", title="Competing lock", scope=["src/a.py"])
                self.assertEqual(r2.get("decision"), "queued", r2)
                self.assertTrue(any(b.get("id") == 1 for b in (r2.get("blockers") or [])), r2)
            finally:
                board.close_db()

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

    def test_cli_demo_and_help(self):
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = cli.main(["demo"])
        self.assertEqual(rc, 0)
        self.assertTrue(len(buf.getvalue()) > 0)

    def test_terminal_launcher_and_clipboard_fallback(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            runs_dir = Path(td) / "runs"
            spec = {"id": "codex", "label": "Codex", "resolvedPath": "codex", "supportsExec": True}

            with mock.patch.object(client_launcher, "copy_to_host_clipboard", return_value=True), \
                 mock.patch("agent_board.client_launcher.subprocess.Popen") as popen:
                popen.return_value.pid = 4321
                res = client_launcher.open_cli_terminal(spec, td, runs_dir, prompt="hello", mode="chat")
                self.assertIn("promptFile", res)
                self.assertIn("command", res)
                self.assertTrue(res.get("clipboardCopied"))
                if res.get("ok"):
                    self.assertTrue(res.get("launched"))
                    for key in ("pid", "terminal", "scriptPath", "message"):
                        self.assertIn(key, res)
                else:
                    self.assertIn("error", res)

            # Clipboard fallback: mock subprocess.run & shutil.which succeeding on any OS
            with mock.patch("agent_board.client_launcher.shutil.which", return_value="/usr/bin/xclip"), \
                 mock.patch("agent_board.client_launcher.subprocess.run") as srun:
                srun.return_value = mock.Mock(returncode=0)
                self.assertTrue(client_launcher.copy_to_host_clipboard("hello"))


if __name__ == "__main__":
    unittest.main()
