"""Stdio-to-Streamable-HTTP MCP proxy for ScopeBaton Gateway (stdlib only)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import threading
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_URL = "http://127.0.0.1:8787/_board/mcp"
HTTP_TIMEOUT = 120


def _resolve_headers(args) -> dict[str, str]:
    headers: dict[str, str] = {}
    if getattr(args, "agent", None):
        headers["X-Agent-Name"] = str(args.agent).strip()

    if getattr(args, "token_file", None):
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError("Token file is empty")
        headers["Authorization"] = f"Bearer {token}"
        return headers

    if getattr(args, "workspace", None):
        tools_dir = str(Path(__file__).resolve().parents[1])
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from agent_board import pairing

        runtime = pairing.discover_local_runtime(args.workspace)
        if not runtime:
            raise ValueError("No running ScopeBaton instance or project token found for workspace")
        if runtime.get("token"):
            headers["Authorization"] = f"Bearer {runtime['token']}"
            return headers
        if runtime.get("project") and runtime.get("projectToken"):
            headers["X-FlowOps-Project"] = str(runtime["project"])
            headers["X-FlowOps-Project-Token"] = str(runtime["projectToken"])
            return headers
        raise ValueError("Workspace runtime descriptor lacks valid credentials")

    env_token = (os.environ.get("SCOPEBATON_MCP_TOKEN") or "").strip()
    if env_token:
        headers["Authorization"] = f"Bearer {env_token}"
        return headers

    raise ValueError("Provide SCOPEBATON_MCP_TOKEN, --token-file, or --workspace")


class StdioProxyClient:
    def __init__(self, url: str, base_headers: dict[str, str]):
        self.url = url
        self.base_headers = dict(base_headers)
        self.opener = build_opener(ProxyHandler({}))
        self.state_lock = threading.Lock()
        self.session_id = ""
        self.protocol_version = ""
        self.sse_started = False

    def _headers(self, *, accept: str) -> dict[str, str]:
        with self.state_lock:
            sid = self.session_id
            proto = self.protocol_version
        hdrs = {
            **self.base_headers,
            "Accept": accept,
        }
        if sid:
            hdrs["Mcp-Session-Id"] = sid
        if proto:
            hdrs["MCP-Protocol-Version"] = proto
        return hdrs

    def start_sse_listener(self, write_line) -> None:
        with self.state_lock:
            if self.sse_started or not self.session_id:
                return
            self.sse_started = True

        def _listen() -> None:
            req = Request(self.url, headers=self._headers(accept="text/event-stream"), method="GET")
            try:
                with self.opener.open(req, timeout=None) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            payload = line[5:].strip()
                            if payload.startswith("{") or payload.startswith("["):
                                write_line(payload.encode("utf-8"))
            except Exception:
                pass

        threading.Thread(target=_listen, name="scopebaton-mcp-sse", daemon=True).start()

    def forward(self, line_bytes: bytes, write_line) -> bytes | None:
        try:
            msg = json.loads(line_bytes.decode("utf-8"))
        except Exception:
            return json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}).encode("utf-8")

        req_id = msg.get("id") if isinstance(msg, dict) and "id" in msg else None
        hdrs = self._headers(accept="application/json, text/event-stream")
        hdrs["Content-Type"] = "application/json"
        req = Request(self.url, data=line_bytes, headers=hdrs, method="POST")

        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT) as resp:
                status = getattr(resp, "status", 200)
                new_sid = resp.headers.get("Mcp-Session-Id") or ""
                body = resp.read()
        except HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 404:
                with self.state_lock:
                    had_session = bool(self.session_id)
                    self.session_id = ""
                if had_session and req_id is not None:
                    return json.dumps({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32001, "message": "MCP session expired or unknown; please re-initialize"},
                    }).encode("utf-8")
            if req_id is not None:
                return json.dumps({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"Gateway HTTP {code}"},
                }).encode("utf-8")
            return None
        except (OSError, URLError, ValueError) as exc:
            if req_id is not None:
                return json.dumps({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"Gateway connection error: {exc}"},
                }).encode("utf-8")
            return None

        if new_sid:
            with self.state_lock:
                self.session_id = new_sid

        if status == 202 or not body.strip():
            return None

        try:
            parsed = json.loads(body.decode("utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
                pv = parsed["result"].get("protocolVersion")
                if isinstance(pv, str) and pv:
                    with self.state_lock:
                        self.protocol_version = pv
            if new_sid:
                self.start_sse_listener(write_line)
        except Exception:
            pass
        return body.strip()


def serve(client: StdioProxyClient, stdin, stdout) -> None:
    out_lock = threading.Lock()

    def _write_line(raw: bytes) -> None:
        if not raw:
            return
        with out_lock:
            stdout.write(raw + b"\n")
            stdout.flush()

    def _process(line: bytes) -> None:
        resp = client.forward(line, _write_line)
        if resp is not None:
            _write_line(resp)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = []
        while raw_line := stdin.readline():
            stripped = raw_line.strip()
            if not stripped:
                continue
            futures.append(pool.submit(_process, stripped))
        for fut in futures:
            fut.result()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help=f"Gateway MCP endpoint (default: {DEFAULT_URL})")
    parser.add_argument("--token-file", help="Path to a file containing an MCP bearer token")
    parser.add_argument("--workspace", help="Workspace directory to auto-pair with ScopeBaton")
    parser.add_argument("--agent", help="Optional X-Agent-Name override")
    args = parser.parse_args(argv)

    try:
        base_headers = _resolve_headers(args)
    except Exception as exc:
        sys.stderr.write(f"scopebaton-mcp-proxy: {exc}\n")
        return 2

    client = StdioProxyClient(args.url, base_headers)
    try:
        serve(client, sys.stdin.buffer, sys.stdout.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
