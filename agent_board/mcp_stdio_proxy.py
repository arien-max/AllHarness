"""Stdio-to-Streamable-HTTP MCP proxy for AllHarness Gateway (stdlib only).

Features:
- Thread-safe HTTP/1.1 Keep-Alive connection pool with TCP_NODELAY
- Transparent gzip response decompression
- Ordered handshake (`initialize` / `notifications/initialized`) + concurrent post-init pipeline
- Automatic session re-initialization on HTTP 404 (gateway restart) and backoff retry on transient errors
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import http.client
import json
import os
from pathlib import Path
import queue
import socket
import ssl
import sys
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    import zstandard as _zstd  # type: ignore
except Exception:
    _zstd = None

DEFAULT_URL = "http://127.0.0.1:8790/_board/mcp"
_ACCEPT_ENCODING = "zstd, gzip" if _zstd is not None else "gzip"
HTTP_TIMEOUT = 120
MAX_PROXY_BODY = 16 * 1024 * 1024

_SAFE_METHODS = frozenset({
    "ping", "tools/list", "resources/list", "resources/templates/list",
    "resources/read", "prompts/list", "prompts/get", "completion/complete",
})


def _append_preset_param(url: str, preset: str | None) -> str:
    p = str(preset or "").strip()
    if not p or not url:
        return url
    sp = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(sp.query, keep_blank_values=True) if k != "preset"]
    q.append(("preset", p))
    return urlunsplit((sp.scheme, sp.netloc, sp.path, urlencode(q), sp.fragment))


def _resolve_connection(args) -> tuple[str, dict[str, str]]:
    """Resolve (mcp_url, base_headers), auto-discovering standalone port from --workspace."""
    headers: dict[str, str] = {}
    url = (getattr(args, "url", None) or "").strip()
    preset = (getattr(args, "preset", None) or "").strip()
    if getattr(args, "agent", None):
        headers["X-Agent-Name"] = str(args.agent).strip()

    if getattr(args, "token_file", None):
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
        if not token:
            raise ValueError("Token file is empty")
        headers["Authorization"] = f"Bearer {token}"
        return _append_preset_param(url or DEFAULT_URL, preset), headers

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
            return _append_preset_param(url or DEFAULT_URL, preset), headers
        if runtime.get("project") and runtime.get("projectToken"):
            headers["X-AllHarness-Project"] = str(runtime["project"])
            headers["X-AllHarness-Project-Token"] = str(runtime["projectToken"])
            return _append_preset_param(url or DEFAULT_URL, preset), headers
        raise ValueError("Workspace runtime descriptor lacks valid credentials")

    env_token = (os.environ.get("ALLHARNESS_MCP_TOKEN") or "").strip()
    if env_token:
        headers["Authorization"] = f"Bearer {env_token}"
        return _append_preset_param(url or DEFAULT_URL, preset), headers

    raise ValueError("Provide ALLHARNESS_MCP_TOKEN, --token-file, or --workspace")


def _resolve_headers(args) -> dict[str, str]:
    _url, headers = _resolve_connection(args)
    return headers


class _HttpPool:
    """Thread-safe HTTP/1.1 Keep-Alive connection pool (stdlib only)."""

    def __init__(self, url: str, max_size: int = 16, timeout: float = HTTP_TIMEOUT) -> None:
        parsed = urlsplit(url)
        self.scheme = parsed.scheme.lower() or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        self.timeout = timeout
        self._pool: queue.LifoQueue[http.client.HTTPConnection] = queue.LifoQueue(maxsize=max_size)
        self._ssl_ctx = ssl.create_default_context() if self.scheme == "https" else None

    def _new_conn(self, timeout: float | None = None) -> http.client.HTTPConnection:
        to = self.timeout if timeout is None else timeout
        if self.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self.host, self.port, timeout=to, context=self._ssl_ctx
            )
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=to)
        return conn

    def _borrow(self) -> http.client.HTTPConnection:
        while True:
            try:
                conn = self._pool.get_nowait()
                if conn.sock is not None:
                    return conn
                try:
                    conn.close()
                except Exception:
                    pass
            except queue.Empty:
                return self._new_conn()

    def _return(self, conn: http.client.HTTPConnection, *, keep: bool) -> None:
        if not keep or conn.sock is None:
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def request(
        self,
        method: str,
        headers: dict[str, str],
        body: bytes | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        last_exc: Exception | None = None
        for attempt in range(2):
            conn = self._borrow() if timeout is None else self._new_conn(timeout=timeout)
            reusable = False
            try:
                conn.request(method, self.path, body=body, headers=headers)
                if conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                resp = conn.getresponse()
                status = int(resp.status)
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                raw = resp.read(MAX_PROXY_BODY + 1)
                conn_hdr = resp_headers.get("connection", "").lower()
                reusable = (timeout is None) and ("close" not in conn_hdr) and (len(raw) <= MAX_PROXY_BODY)
                cenc = resp_headers.get("content-encoding", "").lower()
                if cenc == "gzip" and raw:
                    try:
                        raw = gzip.decompress(raw)
                    except Exception:
                        pass
                elif cenc == "zstd" and raw and _zstd is not None:
                    try:
                        raw = _zstd.ZstdDecompressor().decompress(raw, max_output_size=MAX_PROXY_BODY)
                    except Exception:
                        pass
                return status, resp_headers, raw
            except (http.client.HTTPException, OSError, BrokenPipeError) as exc:
                last_exc = exc
                reusable = False
                if attempt == 0 and body is None or attempt == 0:
                    # Stale keep-alive socket; retry once on a fresh connection
                    try:
                        conn.close()
                    except Exception:
                        pass
                    continue
                raise
            finally:
                self._return(conn, keep=reusable)
        raise last_exc or OSError("HTTP request failed")

    def open_stream(self, headers: dict[str, str]):
        conn = self._new_conn(timeout=None)
        conn.request("GET", self.path, headers=headers)
        if conn.sock is not None:
            try:
                conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        resp = conn.getresponse()
        return conn, resp

    def close(self) -> None:
        while True:
            try:
                conn = self._pool.get_nowait()
                try:
                    conn.close()
                except Exception:
                    pass
            except queue.Empty:
                break


class StdioProxyClient:
    def __init__(self, url: str, base_headers: dict[str, str]):
        self.url = url
        self.base_headers = dict(base_headers)
        self._pool = _HttpPool(url)
        self.state_lock = threading.Lock()
        self._reinit_lock = threading.Lock()
        self.session_id = ""
        self.protocol_version = ""
        self.last_event_id = ""
        self.sse_started = False
        self._init_payload: bytes | None = None
        self._stop_event = threading.Event()

    def _headers(self, *, accept: str) -> dict[str, str]:
        with self.state_lock:
            sid = self.session_id
            proto = self.protocol_version
            last_eid = self.last_event_id
        hdrs = {
            **self.base_headers,
            "Accept": accept,
            "Accept-Encoding": _ACCEPT_ENCODING,
            "Connection": "keep-alive",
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
                conn = None
                try:
                    hdrs = self._headers(accept="text/event-stream")
                    hdrs["Accept-Encoding"] = "identity"
                    conn, resp = self._pool.open_stream(hdrs)
                    if resp.status != 200:
                        conn.close()
                        self._stop_event.wait(backoff)
                        backoff = min(backoff * 2.0, 15.0)
                        continue
                    backoff = 1.0
                    while not self._stop_event.is_set():
                        raw_line = resp.readline()
                        if not raw_line:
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
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass

        threading.Thread(target=_listen, name="allharness-mcp-sse", daemon=True).start()

    def close(self) -> None:
        self._stop_event.set()
        with self.state_lock:
            sid = self.session_id
            proto = self.protocol_version
            self.session_id = ""
        if sid:
            try:
                hdrs = {**self.base_headers, "Mcp-Session-Id": sid, "Connection": "close"}
                if proto:
                    hdrs["MCP-Protocol-Version"] = proto
                self._pool.request("DELETE", hdrs, timeout=3.0)
            except Exception:
                pass
        self._pool.close()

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

    @staticmethod
    def _is_retryable_msg(msg: Any) -> bool:
        if not isinstance(msg, dict):
            return False
        method = str(msg.get("method") or "")
        if method in _SAFE_METHODS:
            return True
        if method == "tools/call":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if meta.get("idempotencyKey") or args.get("idempotencyKey"):
                return True
        return False

    def _try_reinitialize(self, write_line) -> bool:
        with self._reinit_lock:
            if self._init_payload is None:
                return False
            hdrs = {
                **self.base_headers,
                "Accept": "application/json, text/event-stream",
                "Accept-Encoding": _ACCEPT_ENCODING,
                "Content-Type": "application/json",
                "Connection": "keep-alive",
            }
            try:
                status, resp_hdrs, body = self._pool.request("POST", hdrs, body=self._init_payload)
            except Exception:
                return False
            if status != 200:
                return False
            new_sid = resp_hdrs.get("mcp-session-id") or ""
            if not new_sid:
                return False
            proto = ""
            try:
                parsed = json.loads(body.decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
                    proto = str(parsed["result"].get("protocolVersion") or "")
            except Exception:
                pass
            with self.state_lock:
                self.session_id = new_sid
                if proto:
                    self.protocol_version = proto
                self.sse_started = False
            # Send notifications/initialized
            init_notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}).encode("utf-8")
            try:
                self._pool.request("POST", {**self._headers(accept="application/json"), "Content-Type": "application/json"}, body=init_notif)
            except Exception:
                pass
            self.start_sse_listener(write_line)
            return True

    def forward(self, line_bytes: bytes, write_line) -> bytes | None:
        try:
            msg = json.loads(line_bytes.decode("utf-8"))
        except Exception:
            return json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}).encode("utf-8")

        if isinstance(msg, dict) and msg.get("method") == "initialize":
            self._init_payload = line_bytes

        req_id = msg.get("id") if isinstance(msg, dict) and "id" in msg else None
        retryable = self._is_retryable_msg(msg)

        for attempt in range(3):
            hdrs = self._headers(accept="application/json, text/event-stream")
            hdrs["Content-Type"] = "application/json"
            send_body = line_bytes
            if len(line_bytes) > 2048:
                send_body = gzip.compress(line_bytes, compresslevel=1)
                hdrs["Content-Encoding"] = "gzip"
            try:
                status, resp_hdrs, body = self._pool.request("POST", hdrs, body=send_body)
            except Exception as exc:
                if attempt < 2 and retryable:
                    time.sleep(0.2 * (2 ** attempt))
                    continue
                if req_id is not None:
                    return json.dumps({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": f"Gateway connection error: {exc}"},
                    }).encode("utf-8")
                return None

            if status == 404:
                with self.state_lock:
                    had_session = bool(self.session_id)
                    self.session_id = ""
                if attempt == 0 and had_session and self._try_reinitialize(write_line):
                    continue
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
                        "error": {"code": -32000, "message": "Gateway HTTP 404"},
                    }).encode("utf-8")
                return None

            if status in (502, 503, 504) and attempt < 2 and retryable:
                time.sleep(0.2 * (2 ** attempt))
                continue

            if status >= 400:
                if req_id is not None:
                    return json.dumps({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": f"Gateway HTTP {status}"},
                    }).encode("utf-8")
                return None

            new_sid = resp_hdrs.get("mcp-session-id") or ""
            ctype = (resp_hdrs.get("content-type") or "").lower()
            break
        else:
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


def serve(client: StdioProxyClient, stdin, stdout, *, concurrency: int = 8) -> None:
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

    max_workers = max(1, min(int(concurrency or 8), 32))
    pool: ThreadPoolExecutor | None = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ah-stdio") if max_workers > 1 else None
    futures = []
    try:
        while raw_line := stdin.readline():
            stripped = raw_line.strip()
            if not stripped:
                continue
            # Keep handshake (before session_id or initialize/initialized) strictly ordered
            is_handshake = not client.session_id
            is_cancel = False
            try:
                peek = json.loads(stripped.decode("utf-8"))
                if isinstance(peek, dict):
                    m = peek.get("method")
                    if m in ("initialize", "notifications/initialized"):
                        is_handshake = True
                    elif m == "notifications/cancelled":
                        is_cancel = True
            except Exception:
                pass

            if is_handshake or pool is None:
                _process(stripped)
            elif is_cancel:
                # Prioritize cancellation immediately
                threading.Thread(target=_process, args=(stripped,), daemon=True).start()
            else:
                futures.append(pool.submit(_process, stripped))
                if len(futures) > 64:
                    futures = [f for f in futures if not f.done()]
        if pool is not None:
            for f in futures:
                try:
                    f.result()
                except Exception:
                    pass
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
        client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="", help=f"Gateway MCP endpoint (auto-discovered with --workspace, else {DEFAULT_URL})")
    parser.add_argument("--token-file", help="Path to a file containing an MCP bearer token")
    parser.add_argument("--workspace", help="Workspace directory to auto-pair with AllHarness")
    parser.add_argument("--agent", help="Optional X-Agent-Name override")
    parser.add_argument("--preset", choices=("claude", "computer", "lite", "dev", "all"), help="Optional toolset preset query param (e.g. computer)")
    parser.add_argument("--concurrency", type=int, default=8, help="Concurrent in-flight requests after initialize (default 8)")
    parser.add_argument("--sequential", action="store_true", help="Disable concurrency and forward strictly sequentially")
    args = parser.parse_args(argv)

    try:
        resolved_url, base_headers = _resolve_connection(args)
    except Exception as exc:
        sys.stderr.write(f"allharness-mcp-proxy: {exc}\n")
        return 2

    client = StdioProxyClient(resolved_url, base_headers)
    try:
        conc = 1 if args.sequential else args.concurrency
        serve(client, sys.stdin.buffer, sys.stdout.buffer, concurrency=conc)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
