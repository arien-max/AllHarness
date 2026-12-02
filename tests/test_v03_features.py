"""Tests for AllHarness v0.3.0+ features: MCP remote dev, multi-agent collaboration, KB & context pack."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_board import (
    collaboration_avatars,
    collaboration_memory,
    collaboration_store,
    kb_engine,
    mcp_dev,
    mcp_http,
    mcp_oauth,
    mcp_server,
    mcp_settings,
    repo_context,
)
from agent_board.store import Board


class AllHarnessV03FeaturesTest(unittest.TestCase):
    def test_mcp_tool_catalog_includes_remote_dev_and_context_pack(self):
        stdio_names = set(mcp_server._TOOLS.keys())
        for expected in (
            "allharness_context_pack",
            "allharness_kb_brief",
            "allharness_kb_search",
            "allharness_evidence_verify",
        ):
            self.assertIn(expected, stdio_names)

        toolsets, _ = mcp_http._parse_toolsets("")
        http_names = {t["name"] for t in mcp_http._cached_tools_list("operator", toolsets, False)}
        for expected in ("context_pack", "fs_list", "fs_read", "fs_search", "fs_edit", "git_log", "project_info"):
            self.assertIn(expected, http_names)

    def test_mcp_settings_and_oauth_store(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            board = Board(root / "state", repo_root=root)
            try:
                cfg_store = mcp_settings.get_store(board)
                cfg = cfg_store.get()
                self.assertIsInstance(cfg, dict)

                oauth_store = mcp_oauth.get_store(board)
                creds = oauth_store.credentials()
                self.assertIn("clientId", creds)
                self.assertIn("clientSecret", creds)
            finally:
                board.close_db()

    def test_mcp_dev_redacts_secrets(self):
        fake_sk = "sk-" + "1234567890abcdefghijklmnop"
        fake_ghp = "ghp_" + "1234567890abcdefghijklmnop"
        sample = f"OPENAI_API_KEY={fake_sk} token={fake_ghp}"
        redacted = mcp_dev.redact_secrets_text(sample)
        self.assertNotIn("1234567890abcdefghijklmnop", redacted)

    def test_multi_agent_collaboration_store_and_avatars(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            board = Board(root / "state", repo_root=root)
            try:
                cstore = collaboration_store.CollaborationStore(board.storage)
                room = cstore.save("rooms", {
                    "title": "Auth Refactor Room",
                    "project": "sample-app",
                    "goal": "Refactor OAuth2 flow with independent review",
                })
                self.assertTrue(room["id"])
                rooms = cstore.list("rooms")
                self.assertEqual(len(rooms), 1)
            finally:
                board.close_db()

            catalog = collaboration_avatars.avatar_catalog_public()
            self.assertGreater(len(catalog), 0)
            matched = collaboration_avatars.match_best_avatar(name="Security Reviewer", role="reviewer", prompt="security review and audit")
            self.assertIsInstance(matched, dict)

            mem = collaboration_memory.default_room_memory(room["id"])
            self.assertIn("coreFacts", mem)
            self.assertIn("decisions", mem)

    def test_repo_context_pack_respects_budget_and_kb_redaction(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            ws = Path(td) / "demo-repo"
            ws.mkdir()
            (ws / "src").mkdir()
            (ws / "src" / "auth.py").write_text(
                "def refresh_token(user_id: str) -> str:\n    return 'tok-' + user_id\n",
                encoding="utf-8",
            )
            pack = repo_context.build_context_pack(ws, "refresh token", budget_tokens=1200)
            self.assertTrue(pack["ok"], pack)
            self.assertLessEqual(pack["estimatedTokens"], 1200)
            self.assertIn("auth.py", pack["markdown"])

            fake_ghp = "ghp_" + "abcdefghijklmnopqrstuvwxyz123456"
            clean = kb_engine.redact_text(f"secret={fake_ghp}")
            self.assertNotIn("abcdefghijklmnopqrstuvwxyz", clean)


if __name__ == "__main__":
    unittest.main()
