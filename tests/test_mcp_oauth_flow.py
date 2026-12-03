"""Regression tests for the MCP OAuth browser callback and code exchange."""
from __future__ import annotations

import base64
import hashlib
import tempfile
import unittest
from pathlib import Path

from agent_board import mcp_oauth
from agent_board.store import Board


class McpOAuthFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.temp.name)
        self.board = Board(root / "state", repo_root=root)

    def tearDown(self) -> None:
        self.board.close_db()
        self.temp.cleanup()

    def test_authorize_page_allows_browser_callback_redirect_chain(self) -> None:
        client_id = mcp_oauth.get_store(self.board).credentials()["clientId"]
        status, headers, page = mcp_oauth.handle_route(
            method="GET", route="/_board/mcp/oauth/authorize",
            query={
                "client_id": [client_id],
                "redirect_uri": ["https://oauth-redirect.googleusercontent.com/callback"],
            },
            headers={"Host": "gateway.example.com"}, body=b"", is_local=False,
            board=self.board, cors_headers={},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("form-action", headers["Content-Security-Policy"])
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertIn(b'<form method="post" action="/_board/mcp/oauth/authorize">', page)

    def test_code_survives_restart_and_bad_verifier_can_retry(self) -> None:
        store = mcp_oauth.get_store(self.board)
        client_id = store.credentials()["clientId"]
        callback = "https://oauth-redirect.googleusercontent.com/callback"
        verifier = "restart-proof-verifier-1234567890-abcdefghijklmnopqrstuvwxyz"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        code = store.create_code(
            client_id=client_id, redirect_uri=callback, mcp_token="test-token",
            code_challenge=challenge, code_challenge_method="S256", scope="mcp:read",
        )
        restarted = mcp_oauth.OAuthStore(self.board.dir)
        rejected, _ = restarted.exchange_code(
            code=code, client_id=client_id, redirect_uri=callback, code_verifier="wrong",
        )
        self.assertIsNone(rejected)
        accepted, error = restarted.exchange_code(
            code=code, client_id=client_id, redirect_uri=callback, code_verifier=verifier,
        )
        self.assertEqual(error, "")
        self.assertEqual(accepted["access_token"], "test-token")
        self.assertIsNone(store.exchange_code(
            code=code, client_id=client_id, redirect_uri=callback, code_verifier=verifier,
        )[0])

    def test_dynamic_client_requires_registered_callback(self) -> None:
        store = mcp_oauth.get_store(self.board)
        client = store.register_dynamic_client({
            "redirect_uris": ["https://client.example.com/callback"],
        })
        self.assertTrue(store.redirect_uri_allowed(client["client_id"], "https://client.example.com/callback"))
        self.assertFalse(store.redirect_uri_allowed(client["client_id"], "https://other.example.com/callback"))
        with self.assertRaises(ValueError):
            store.register_dynamic_client({"redirect_uris": ["https://client.example.com/callback#fragment"]})


if __name__ == "__main__":
    unittest.main()
