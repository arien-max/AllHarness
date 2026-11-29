"""Standalone smoke tests for the MeshBaton open-source repository."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_board import hub, pairing, server, store
from agent_board.store import Board


class MeshBatonStandaloneTest(unittest.TestCase):
    def test_workspace_claim_lock_handoff_and_done(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            ws = root / "sample-app"
            ws.mkdir()
            (ws / "src").mkdir()
            (ws / "src" / "auth.py").write_text("def login():\n    return True\n", encoding="utf-8")

            board = Board(root / "state", repo_root=ws)
            try:
                self.assertEqual(board.default_project, "sample-app")
                c1 = board.claim(agent="claude-code-fox", title="Fix login", scope=["src/auth.py"])
                self.assertTrue(c1["ok"], c1)
                tid = c1["task"]["id"]

                # Second agent claiming overlapping file is blocked with conflict details
                c2 = board.claim(agent="codex-otter", title="Refactor login", scope=["src/auth.py"])
                self.assertFalse(c2["ok"], c2)
                self.assertEqual(c2.get("decision"), "blocked")
                self.assertTrue(c2.get("conflicts"), "Expected overlap conflict alert on src/auth.py")

                done = board.close(tid, agent="claude-code-fox", result="done", note="Verified")
                self.assertTrue(done["ok"], done)
            finally:
                board.close_db()

    def test_standalone_cli_fallback_and_env_key(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            claim_cmd, done_cmd, _, _ = hub._cli_commands(root)
            self.assertIn("scopebaton claim", claim_cmd)
            self.assertIn("scopebaton done", done_cmd)

            with mock.patch.dict(os.environ, {"SCOPEBATON_KEY": "mb-test-key-123456", "FLOWOPS_MAINT_KEY": ""}, clear=False):
                tok = server.load_or_create_admin_token(root / "state")
                self.assertEqual(tok, "mb-test-key-123456")

            self.assertEqual(store._DEPS, {})

    def test_default_console_password_is_abc123(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            state_dir = root / "state"
            state_dir.mkdir()
            board = Board(state_dir, repo_root=root)
            try:
                pwd_path, created = pairing.bootstrap_standalone_console_password(state_dir, board)
                self.assertTrue(created)
                self.assertIsNotNone(pwd_path)
                self.assertEqual(pwd_path.read_text(encoding="ascii").strip(), "abc123")
            finally:
                board.close_db()


if __name__ == "__main__":
    unittest.main()
