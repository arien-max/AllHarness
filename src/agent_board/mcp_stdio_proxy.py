"""Stdio-to-Streamable-HTTP MCP proxy for AllHarness Gateway (stdlib only)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT_URL = "http://127.0.0.1:8787/_board/mcp"
HTTP_TIMEOUT = 120
MAX_PROXY_BODY = 16 * 1024 * 1024


def _resolve_connection(args) -> tuple[str, dict[str, str]]:
    """Resolve (mcp_url, base_headers), auto-discovering standalone port from --workspace."""
    headers: dict[str, str] = {}
    url = (getattr(args, "url", None) or "").strip()
    if getattr(args, "agent", None):
        headers["X-Agent-Name"] = str(args.agent).strip()

    if getattr(args, "token_file", None):
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError("Token file is empty")
        headers["Authorization"] = f"Bearer {token}"
        return url or DEFAULT_URL, headers

    if getattr(args, "workspace", None):
        tools_dir = str(Path(__file__).resolve().parents[1])
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from agent_board import pairing

        runtime = pairing.discover_local_runtime(args.workspace)
        if not runtime:
            raise ValueError("No running AllHarness instance or project token found for workspace")
        if not url and runtime.get("gateway"):
            url = str(runtime["gateway"]).rstrip("/") + "/_board/mcp"
        if runtime.get("token"):
            headers["Authorization"] = f"Bearer {runtime['token']}"
            return url or DEFAULT_URL, headers
        if runtime.get("project") and runtime.get("projectToken"):
            headers["X-FlowOps-Project"] = str(runtime["project"])
            headers["X-FlowOps-Project-Token"] = str(runtime["projectToken"])
            return url or DEFAULT_URL, headers
        raise ValueError("Workspace runtime descriptor lacks valid credentials")

    env_token = (os.environ.get("ALLHARNESS_MCP_TOKEN") or "").strip()
    if env_token:
        headers["Authorization"] = f"Bearer {env_token}"
        return url or DEFAULT_URL, headers

    raise ValueError("Provide ALLHARNESS_MCP_TOKEN, --token-file, or --workspace")


def _resolve_headers(args) -> dict[str, str]:
    _url, headers = _resolve_connection(args)
    return headers


class StdioProxyClient:
    def __init__(self, url: str, base_headers: dict[str, str]):
        self.url = url
        self.base_headers = dict(base_headers)
        self.opener = build_opener(ProxyHandler({}))
        self.state_lock = threading.Lock()
        self.session_id = ""
        self.protocol_version = ""
        self.last_event_id = ""
        self.sse_started = False
        self._stop_event = threading.Event()

    def _headers(self, *, accept: str) -> dict[str, str]:
        with self.state_lock:
            sid = self.session_id
            proto = self.protocol_version
            last_eid = self.last_event_id
        hdrs = {
            **self.base_headers,
            "Accept": accept,
        }
        if sid:
            hdrs["Mcp-Session-Id"] = sid
        if proto:
            hdrs["MCP-Protocol-Version"] = proto
        if last_eid and accept == "text/event-stream":
            hdrs["Last-Event-ID"] = last_eid
        return hdrs

    def start_sse_listener(self, write_line) -> None:
        with self.state_lock:
            if self.sse_started or not self.session_id or self._stop_event.is_set():
                return
            self.sse_started = True

        def _listen() -> None:
            backoff = 1.0
            while not self._stop_event.is_set():
                with self.state_lock:
                    sid = self.session_id
                if not sid:
                    break
                req = Request(self.url, headers=self._headers(accept="text/event-stream"), method="GET")
                try:
                    with self.opener.open(req, timeout=None) as resp:
                        backoff = 1.0
                        cur_eid = ""
                        for raw_line in resp:
                            if self._stop_event.is_set():
                                break
                            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                            if line.startswith("id:"):
                                cur_eid = line[3:].strip()
                                if cur_eid:
                                    with self.state_lock:
                                        self.last_event_id = cur_eid
                            elif line.startswith("data:"):
                                payload = line[5:].strip()
                                if payload.startswith("{") or payload.startswith("["):
                                    write_line(payload.encode("utf-8"))
                except Exception:
                    if self._stop_event.is_set():
                        break
                    self._stop_event.wait(backoff)
                    backoff = min(backoff * 2.0, 15.0)

        threading.Thread(target=_listen, name="allharness-mcp-sse", daemon=True).start()

    def close(self) -> None:
        self._stop_event.set()
        with self.state_lock:
            sid = self.session_id
            self.session_id = ""
        if sid:
            try:
                hdrs = {**self.base_headers, "Mcp-Session-Id": sid}
                with self.state_lock:
                    if self.protocol_version:
                        hdrs["MCP-Protocol-Version"] = self.protocol_version
                req = Request(self.url, headers=hdrs, method="DELETE")
                with self.opener.open(req, timeout=3):
                    pass
            except Exception:
                pass

    @staticmethod
    def _extract_sse_payloads(body: bytes) -> list[bytes]:
        out: list[bytes] = []
        for raw_line in body.splitlines():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload.startswith("{") or payload.startswith("["):
                    out.append(payload.encode("utf-8"))
        return out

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
                ctype = (resp.headers.get("Content-Type") or "").lower()
                body = resp.read(MAX_PROXY_BODY + 1)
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

        if len(body) > MAX_PROXY_BODY:
            if req_id is not None:
                return json.dumps({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": f"Gateway response exceeded {MAX_PROXY_BODY // (1024 * 1024)} MiB; narrow the query"},
                }).encode("utf-8")
            return None

        if status == 202 or not body.strip():
            return None

        if ctype.startswith("text/event-stream"):
            events = self._extract_sse_payloads(body)
            if not events:
                return None
            for ev in events[:-1]:
                write_line(ev)
            body = events[-1]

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

    # Requests are forwarded strictly in input order. Concurrent forwarding raced
    # the initialize handshake (later calls could arrive before the session id was
    # captured) and could reorder responses; MCP stdio clients are sequential by
    # design, so ordered forwarding costs nothing and keeps the contract correct.
    try:
        while raw_line := stdin.readline():
            stripped = raw_line.strip()
            if not stripped:
                continue
            _process(stripped)
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="", help=f"Gateway MCP endpoint (auto-discovered with --workspace, else {DEFAULT_URL})")
    parser.add_argument("--token-file", help="Path to a file containing an MCP bearer token")
    parser.add_argument("--workspace", help="Workspace directory to auto-pair with AllHarness")
    parser.add_argument("--agent", help="Optional X-Agent-Name override")
    args = parser.parse_args(argv)

    try:
        resolved_url, base_headers = _resolve_connection(args)
    except Exception as exc:
        sys.stderr.write(f"allharness-mcp-proxy: {exc}\n")
        return 2

    client = StdioProxyClient(resolved_url, base_headers)
    try:
        serve(client, sys.stdin.buffer, sys.stdout.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
