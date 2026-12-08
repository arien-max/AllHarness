#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone open-source HTTP/SSE server for AllHarness Cockpit (stdlib only).

Usage:
    python tools/agent_board/server.py --host 127.0.0.1 --port 8790 --state-dir var/board
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import socket
import stat
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if __package__:
    from . import api as board_api
    from . import env_compat
    from . import extensions
    from . import gateway_control
    from . import http_fast
    from . import page as board_page
    from . import pairing
    from . import security
    from .store import Board
    try:
        from . import mcp_http as board_mcp
    except Exception:
        board_mcp = None
else:  # direct source-tree script execution
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import api as board_api  # noqa: E402
    from agent_board import env_compat  # noqa: E402
    from agent_board import extensions  # noqa: E402
    from agent_board import gateway_control  # noqa: E402
    from agent_board import http_fast  # noqa: E402
    from agent_board import page as board_page  # noqa: E402
    from agent_board import pairing  # noqa: E402
    from agent_board import security  # noqa: E402
    from agent_board.store import Board  # noqa: E402
    try:
        from agent_board import mcp_http as board_mcp  # noqa: E402
    except Exception:
        board_mcp = None


def _maybe_gzip(payload: bytes, headers: dict, accept: str = "") -> tuple[bytes, dict]:
    return http_fast.fast_gzip(payload, headers, accept, min_bytes=1024, level=1)


def make_handler(board: Board, managed=None, *, boot_id: str = "", started_at: float | None = None):
    class StandaloneBoardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 65

        def setup(self) -> None:
            super().setup()
            http_fast.enable_tcp_nodelay(self.connection)

        def address_string(self) -> str:
            return str(self.client_address[0])

        def log_message(self, *_):
            pass

        def _send(self, status: int, headers: dict, payload: bytes) -> None:
            self.send_response(status)
            if not self.close_connection and not any(k.lower() == "connection" for k in headers):
                self.send_header("Connection", "keep-alive")
                self.send_header("Keep-Alive", "timeout=60, max=1000")
            for k, v in headers.items():
                self.send_header(k, v)
            if not any(k.lower() == "content-length" for k in headers):
                self.send_header("Content-Length", str(len(payload or b"")))
            self.end_headers()
            if self.command != "HEAD" and payload:
                self.wfile.write(payload)

        def _send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(
                status,
                {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(body))},
                body,
            )

        def _handle(self) -> None:
            parsed = urlsplit(self.path)
            route = parsed.path.rstrip("/") or "/"
            if route == "/":
                self._send(302, {"Location": "/_board", "Content-Length": "0"}, b"")
                return

            if self.command in ("GET", "HEAD") and route == "/_gateway/health":
                eff_boot_id = boot_id or gateway_control.current_boot_id()
                eff_started = float(started_at if started_at is not None else gateway_control.current_started_at())
                health_body = json.dumps({
                    "ok": True,
                    "pid": os.getpid(),
                    "bootId": eff_boot_id,
                    "uptimeSec": round(max(0.0, time.time() - eff_started), 2),
                    "threads": threading.active_count(),
                    "httpPool": getattr(self.server, "pool_stats", lambda: {})(),
                    "boardLoaded": True,
                    "queueLoaded": False,
                }, ensure_ascii=False).encode("utf-8")
                self._send(
                    200,
                    {
                        "Content-Type": "application/json; charset=utf-8",
                        "Cache-Control": "no-store",
                        "Content-Length": str(len(health_body)),
                    },
                    health_body,
                )
                return

            if route == "/_deploy" or route.startswith("/_deploy/"):
                try:
                    from deploy_queue import api as deploy_api
                    from deploy_queue import managed as managed_mod
                except Exception:
                    self._send_json(503, {"ok": False, "error": "deploy module unavailable"})
                    return
                mgr = managed or managed_mod.get_managed_manager(board=board)
                if self.command == "GET" and route.startswith("/_deploy/events/"):
                    key = route[len("/_deploy/events/"):].strip()
                    if not key:
                        self._send_json(400, {"ok": False, "error": "缺少 projectKey"})
                        return
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.send_header("X-Accel-Buffering", "no")
                    self.end_headers()
                    slot_ctx = self.server.acquire_sse_stream_slot() if hasattr(self.server, "acquire_sse_stream_slot") else None
                    if slot_ctx is not None:
                        with slot_ctx:
                            mgr.stream_sse(self.wfile, key)
                    else:
                        mgr.stream_sse(self.wfile, key)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    length = 0
                body = self.rfile.read(length) if length else b""
                is_local = security.direct_local_authority(self.client_address[0], self.headers)
                try:
                    status, hdrs, payload = deploy_api.dispatch(
                        self.command, self.path, self.headers, body, is_local, None,
                        board=board, managed=mgr,
                    )
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"deploy error: {type(exc).__name__}"})
                    return
                if self.command != "HEAD":
                    status, hdrs, payload = http_fast.finalize_http_response(
                        self.command, status, hdrs, payload, self.headers,
                    )
                self._send(status, hdrs, payload)
                return

            if self.command == "GET" and route in ("/_board/api/events", "/_board/api/stream"):
                query = parse_qs(parsed.query)
                direct = security.direct_local_authority(self.client_address[0], self.headers)
                ticket_ok = False
                raw_ticket = str((query.get("ticket") or [""])[0] or "").strip()
                if raw_ticket and board is not None and hasattr(board, "storage"):
                    if __package__:
                        from . import pairing
                    else:
                        from agent_board import pairing  # noqa: E402
                    t_res = security.verify_stream_ticket(
                        board_api._session_key(board),
                        raw_ticket,
                        expected_use="events",
                        consume_jti_fn=lambda j, p, e: pairing.consume_ticket_jti(board.storage, j, p, e),
                    )
                    ticket_ok = bool(t_res.get("ok"))
                if not ticket_ok and not board_api.can_read(self.headers, query, is_local=direct):
                    err = json.dumps({"ok": False, "error": "需要访问钥匙或解锁会话"}, ensure_ascii=False).encode()
                    self._send(403, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
                    return
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                since_raw = (self.headers.get("Last-Event-ID") or (query.get("sinceRev") or query.get("sinceSeq") or [""])[0] or "").strip()
                try:
                    since_val = max(0, int(since_raw)) if since_raw else 0
                except (TypeError, ValueError):
                    since_val = 0
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                sse_auth = board_api.auth_context(self.headers, direct, True, query, board=board)
                allow_collab = bool(direct and sse_auth.get("role") == "operator")
                slot_ctx = self.server.acquire_sse_stream_slot() if hasattr(self.server, "acquire_sse_stream_slot") else None
                if route == "/_board/api/stream":
                    raw_chs = [c.strip() for v in (query.get("channel") or []) for c in str(v).split(",") if c.strip()]
                    if __package__:
                        from .stream_bus import stream_channel_sse
                    else:
                        from agent_board.stream_bus import stream_channel_sse  # noqa: E402
                    if slot_ctx is not None:
                        with slot_ctx:
                            stream_channel_sse(self.wfile, board, channels=set(raw_chs) if raw_chs else None, since_seq=since_val, allow_collab=allow_collab)
                    else:
                        stream_channel_sse(self.wfile, board, channels=set(raw_chs) if raw_chs else None, since_seq=since_val, allow_collab=allow_collab)
                else:
                    if slot_ctx is not None:
                        with slot_ctx:
                            board_api.stream_sse(self.wfile, board, since_rev=since_val, allow_collab=allow_collab)
                    else:
                        board_api.stream_sse(self.wfile, board, since_rev=since_val, allow_collab=allow_collab)
                return

            if self.command == "POST" and route in ("/_board/api/chat/compress/stream", "/_board/api/context/compress/stream"):
                query = parse_qs(parsed.query)
                is_local = security.direct_local_authority(self.client_address[0], self.headers)
                auth = board_api.auth_context(self.headers, is_local, True, query, board=board)
                if not is_local or auth.get("role") != "operator":
                    err = json.dumps({"ok": False, "error": "上下文压缩需要本机 operator 权限"}, ensure_ascii=False).encode()
                    self._send(403, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    length = 0
                body = self.rfile.read(length) if length else b""
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                if route == "/_board/api/context/compress/stream":
                    board_api.stream_bind_compress(self.wfile, board, body)
                else:
                    board_api.stream_compress(self.wfile, board, body)
                return

            if self.command in ("GET", "HEAD") and route.startswith("/_board/assets/") and hasattr(board_page, "serve_asset"):
                served = board_page.serve_asset(
                    route,
                    accept_encoding=self.headers.get("Accept-Encoding") or "",
                    if_none_match=self.headers.get("If-None-Match") or "",
                )
                if served is not None:
                    self._send(*served)
                    return

            if self.command in ("GET", "HEAD") and route in ("/_board", "/_board/index.html"):
                direct = security.direct_local_authority(self.client_address[0], self.headers)
                ticket, _role = board_api.browser_ticket(self.headers, direct)
                accept_enc = self.headers.get("Accept-Encoding") or ""
                inm = self.headers.get("If-None-Match") or ""
                if not ticket:
                    extra = {"Pragma": "no-cache"}
                    if board_api.cookie_session_value(self.headers):
                        extra["Set-Cookie"] = board_api.clear_session_cookie()
                    st, hdrs, payload = board_page.render_locked_http(accept_enc, inm, extra_headers=extra)
                else:
                    extra = {"Pragma": "no-cache", "Set-Cookie": board_api.session_cookie(ticket)}
                    st, hdrs, payload = board_page.render_http(ticket, accept_enc, inm, extra_headers=extra)
                self._send(st, hdrs, payload)
                return

            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                length = 0
            body = self.rfile.read(length) if length else b""
            is_local = security.direct_local_authority(self.client_address[0], self.headers)

            if route == "/_board/mcp" or route.startswith("/_board/mcp/"):
                if board_mcp is None:
                    self._send_json(503, {"ok": False, "error": "MCP 服务未加载"})
                    return
                try:
                    board_mcp.serve(
                        self,
                        method=self.command,
                        route=route,
                        query=parse_qs(parsed.query),
                        body=body,
                        is_local=is_local,
                        board=board,
                        queue=None,
                        deploy_dispatch=None,
                    )
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": f"mcp error: {type(exc).__name__}"})
                return

            try:
                status, hdrs, payload = board_api.dispatch(self.command, self.path, self.headers, body, is_local, board)
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"board error: {type(exc).__name__}"})
                return
            status, hdrs, payload = http_fast.finalize_http_response(
                self.command, status, hdrs, payload, self.headers,
            )
            self._send(status, hdrs, payload)

        def do_GET(self): self._handle()
        def do_POST(self): self._handle()
        def do_PUT(self): self._handle()
        def do_PATCH(self): self._handle()
        def do_DELETE(self): self._handle()
        def do_HEAD(self): self._handle()
        def do_OPTIONS(self): self._handle()

    return StandaloneBoardHandler


class StandaloneServer(http_fast.BoundedDaemonPoolMixin, ThreadingHTTPServer):
    request_queue_size = 256
    allow_reuse_address = True
    daemon_threads = True


def loopback_bind_host(value: str) -> str:
    """Resolve the standalone bind host, accepting only loopback IP literals.

    `localhost` is canonicalized to 127.0.0.1. Other hostnames are rejected so
    a DNS/hosts-file change cannot silently turn the admin plane into a LAN service.
    IPv6 loopback (::1) is supported by selecting an AF_INET6 server below.
    """
    text = str(value or "").strip()
    if text.lower() == "localhost":
        return "127.0.0.1"
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        addr = ipaddress.ip_address(text)
    except ValueError as exc:
        raise ValueError("standalone host must be a loopback IP literal (127/8 or ::1); hostnames other than localhost are rejected") from exc
    mapped = getattr(addr, "ipv4_mapped", None) or addr
    if not mapped.is_loopback:
        raise ValueError("standalone host must be loopback (127/8 or ::1)")
    return str(mapped)


def server_class_for_host(host: str):
    family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
    return type("LoopbackStandaloneServer", (StandaloneServer,), {"address_family": family})


def machine_token_problem(value: str, *, min_length: int = 32) -> str:
    """Classify machine-token problems without exposing the token value."""
    text = str(value or "")
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        return "malformed"
    if not text or any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        return "malformed"
    if len(text) < min_length or len(set(text)) < 8 or text.lower() in {
        "abc123", "admin", "password", "changeme", "change-me", env_compat.LEGACY_SKILL_SLUG.split("-", 1)[0], "allharness",
    }:
        return "weak"
    return ""


def validate_admin_token(value: str, source: str = "token", *, min_length: int = 32) -> str:
    """Validate an operator token without ever logging its value."""
    text = str(value or "")
    problem = machine_token_problem(text, min_length=min_length)
    if problem == "malformed":
        raise ValueError(f"{source} must be non-empty printable ASCII without whitespace/control characters")
    if problem == "weak":
        raise ValueError(f"{source} must be at least {min_length} printable ASCII characters with adequate diversity")
    return text


def _write_new_machine_token(token_path: Path) -> str:
    token = secrets.token_urlsafe(36)
    if security.create_private_text_once(token_path, token + "\n", encoding="ascii"):
        return token
    return _read_existing_admin_token(token_path)


def _read_existing_admin_token(token_path: Path) -> str:
    if token_path.is_symlink():
        raise ValueError("admin-token must not be a symlink")
    try:
        raw = token_path.read_text(encoding="ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("admin-token must contain ASCII text") from exc
    return validate_admin_token(raw.strip("\r\n"), "admin-token")


def prepare_private_state_dir(state_dir: Path) -> None:
    """Create a new state dir privately; never chmod an arbitrary existing dir."""
    state_dir = Path(state_dir)
    if state_dir.is_symlink():
        raise ValueError("state directory must not be a symlink")
    existed = state_dir.exists()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "posix":
        return
    mode = stat.S_IMODE(state_dir.stat().st_mode)
    if existed:
        if mode & 0o077:
            raise ValueError(
                "existing state directory is accessible by group/other users; "
                "choose a new private state directory or tighten its ownership/permissions yourself"
            )
        return
    try:
        os.chmod(state_dir, 0o700)
    except OSError as exc:
        raise ValueError(f"could not set private permissions on new state directory: {exc}") from exc


def load_or_create_admin_token(state_dir: Path, cli_key: str = "") -> str:
    """CLI key > FLOWOPS_MAINT_KEY > persistent per-state random token.

    Existing tokens are only read and validated: they are never truncated or
    rotated automatically. Creation uses O_CREAT|O_EXCL so a race or symlink
    cannot clobber an attacker-chosen file. POSIX state dirs use mode 0700 and
    token files mode 0600; on Windows protection comes from the user profile ACL.
    """
    state_dir = Path(state_dir)
    prepare_private_state_dir(state_dir)
    if cli_key:
        return validate_admin_token(cli_key, "CLI --key")
    for env_name in ("ALLHARNESS_KEY", "SCOPEBATON_KEY", "FLOWOPS_MAINT_KEY"):
        env_key = os.environ.get(env_name) or ""
        if env_key:
            min_length = 16 if env_name in ("ALLHARNESS_KEY", "SCOPEBATON_KEY") else 32
            return validate_admin_token(env_key, env_name, min_length=min_length)

    token_path = state_dir / "admin-token"
    if token_path.exists() or token_path.is_symlink():
        if token_path.is_symlink():
            raise ValueError("admin-token must not be a symlink")
        try:
            raw = token_path.read_text(encoding="ascii").strip("\r\n")
        except UnicodeDecodeError as exc:
            raise ValueError("admin-token must contain ASCII text") from exc
        problem = machine_token_problem(raw)
        if problem == "weak":
            # Persistent machine tokens are gateway-managed secrets. Weak legacy
            # values are rotated in place instead of preserving a known-bypass.
            token = secrets.token_urlsafe(36)
            security.write_private_text(token_path, token + "\n", encoding="ascii")
            return token
        if problem:
            raise ValueError("admin-token must contain printable ASCII without whitespace/control characters")
        if os.name == "posix":
            try:
                os.chmod(token_path, 0o600)
            except OSError:
                pass
        return raw

    return _write_new_machine_token(token_path)


def load_or_create_scoped_token(token_path: Path) -> str:
    """Load/create a least-privilege machine token, rotating weak legacy values."""
    token_path = Path(token_path)
    prepare_private_state_dir(token_path.parent)
    if token_path.exists() or token_path.is_symlink():
        if token_path.is_symlink():
            raise ValueError(f"{token_path.name} must not be a symlink")
        try:
            raw = token_path.read_text(encoding="ascii").strip("\r\n")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{token_path.name} must contain ASCII text") from exc
        problem = machine_token_problem(raw)
        if problem == "weak":
            token = secrets.token_urlsafe(36)
            security.write_private_text(token_path, token + "\n", encoding="ascii")
            return token
        if problem:
            raise ValueError(f"{token_path.name} must contain printable ASCII without whitespace/control characters")
        return raw
    return _write_new_machine_token(token_path)


def _display_host(host: str) -> str:
    return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host


class ServerRuntime:
    """Programmable lifecycle handle for one bound standalone server instance."""

    def __init__(
        self,
        *,
        server: ThreadingHTTPServer,
        board: Board,
        gateway_url: str,
        state_dir: Path,
        pwd_path: Path | None,
        pwd_created: bool,
        workspace: Path,
        host: str,
        port: int,
        open_browser: bool = False,
        pid_file: str | Path | None = None,
        boot_id: str | None = None,
        started_at: float | None = None,
    ) -> None:
        self.server = server
        self.board = board
        self.gateway_url = gateway_url
        self.state_dir = Path(state_dir)
        self.pwd_path = pwd_path
        self.pwd_created = bool(pwd_created)
        self.workspace = Path(workspace)
        self.host = host
        self.port = int(port)
        self.open_browser = bool(open_browser)
        self.pid_path = Path(pid_file).expanduser().resolve() if pid_file else None
        self.boot_id = str(boot_id or f"{os.getpid()}-{int(time.time() * 1000)}-{secrets.token_hex(3)}")
        self.started_at = float(started_at if started_at is not None else time.time())
        self._state_lock = threading.RLock()
        self._closed = False
        self._serve_running = False
        self._serve_thread_ident: int | None = None
        self._browser_opened = False
        if __package__:
            from . import platform_compat
        else:
            from agent_board import platform_compat  # type: ignore
        self._instance_lock = platform_compat.FileLock(self.state_dir / "server.lock")
        if not self._instance_lock.acquire():
            raise OSError(f"another AllHarness instance is already using state_dir: {self.state_dir}")
        if self.pid_path is not None:
            self.pid_path.parent.mkdir(parents=True, exist_ok=True)
            security.write_private_text(self.pid_path, f"{os.getpid()}\n", encoding="ascii")

    def serve_forever(self) -> None:
        """Serve HTTP requests until shutdown() is called from another thread."""
        with self._state_lock:
            if self._closed:
                return
            self._serve_running = True
            self._serve_thread_ident = threading.get_ident()
        if self.open_browser and not self._browser_opened:
            self._browser_opened = True
            try:
                webbrowser.open(f"{self.gateway_url}/_board")
            except Exception as exc:
                logging.warning("could not open browser: %s", type(exc).__name__)
        try:
            self.server.serve_forever()
        finally:
            with self._state_lock:
                self._serve_running = False
                self._serve_thread_ident = None

    def _remove_pid_file(self) -> None:
        if self.pid_path is None:
            return
        try:
            if self.pid_path.read_text(encoding="ascii").strip() == str(os.getpid()):
                self.pid_path.unlink(missing_ok=True)
        except OSError:
            pass

    def shutdown(self) -> None:
        """Idempotently stop the HTTP server and release runtime-owned resources."""
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            serve_running = self._serve_running
            serve_thread_ident = self._serve_thread_ident

        if serve_running and serve_thread_ident != threading.get_ident():
            try:
                self.server.shutdown()
            except Exception as exc:
                logging.warning("server shutdown failed: %s", type(exc).__name__)

        for cleanup in (
            lambda: __import__("tools.agent_board.mcp_federation", fromlist=["shutdown_all"]).shutdown_all() if "tools.agent_board" in sys.modules else __import__("agent_board.mcp_federation", fromlist=["shutdown_all"]).shutdown_all(),
            lambda: (
                (__import__("tools.agent_board.collaboration", fromlist=["shutdown_manager"]).shutdown_manager(self.board, timeout=2.5) if "tools.agent_board" in sys.modules else __import__("agent_board.collaboration", fromlist=["shutdown_manager"]).shutdown_manager(self.board, timeout=2.5))
                if extensions.is_enabled("collaboration")
                else None
            ),
            self.server.server_close,
            lambda: pairing.remove_runtime_descriptor(self.state_dir, workspace=self.workspace),
            lambda: (
                (__import__("tools.agent_board.kb_curator", fromlist=["stop_scheduler"]).stop_scheduler(self.board) if "tools.agent_board" in sys.modules else __import__("agent_board.kb_curator", fromlist=["stop_scheduler"]).stop_scheduler(self.board))
                if extensions.is_enabled("kb")
                else None
            ),
            lambda: __import__("tools.agent_board.autonomy_engine", fromlist=["shutdown_manager"]).shutdown_manager(self.board) if "tools.agent_board" in sys.modules else __import__("agent_board.autonomy_engine", fromlist=["shutdown_manager"]).shutdown_manager(self.board),
            self.board.stop_watcher,
            self.board.close_db,
            self._remove_pid_file,
            self._instance_lock.release,
        ):
            try:
                cleanup()
            except ModuleNotFoundError:
                pass
            except Exception as exc:
                logging.warning("runtime cleanup failed: %s", type(exc).__name__)


def _standalone_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AllHarness Standalone Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--workspace", default=str(Path.cwd()), help="Workspace/repository coordinated by this instance")
    parser.add_argument(
        "--state-dir",
        default="",
        help="Private state directory (default: ALLHARNESS_STATE_DIR or ~/.allharness/state/<workspace-hash>)",
    )
    parser.add_argument("--key", default="", help="Override ALLHARNESS_KEY / FLOWOPS_MAINT_KEY")
    parser.add_argument("--profile", choices=("core", "full"), default="", help="Runtime profile: core (narrow collaboration core) or full (with optional extensions)")
    parser.add_argument("--extensions", default="", help="Comma-separated optional extensions to enable (e.g. kb,collaboration,research)")
    parser.add_argument("--open-browser", action="store_true", help="Open the Cockpit in the default browser once listening")
    parser.add_argument("--pid-file", default="", help="Write the process id to this file and remove it on clean shutdown")
    return parser


def create_runtime(argv: list[str] | None = None) -> ServerRuntime:
    """Create a bound, ready-to-serve standalone runtime without entering the serve loop."""
    parser = _standalone_parser()
    args = parser.parse_args(argv)
    try:
        from . import extensions
    except ImportError:
        from agent_board import extensions
    if args.profile or args.extensions:
        extensions.configure(
            profile=args.profile,
            extensions_csv=args.extensions if args.extensions else None,
        )

    try:
        workspace = Path(args.workspace).expanduser().resolve()
    except OSError as exc:
        parser.error(f"invalid --workspace: {exc}")
    if not workspace.is_dir():
        parser.error(f"invalid --workspace: not an existing directory: {workspace}")
    state_dir_arg = args.state_dir or (os.environ.get("ALLHARNESS_STATE_DIR") or "").strip()
    if state_dir_arg:
        try:
            state_dir = Path(state_dir_arg).expanduser().resolve()
        except OSError as exc:
            parser.error(f"invalid --state-dir: {exc}")
    else:
        state_dir = pairing.default_state_dir(workspace)

    try:
        bind_host = loopback_bind_host(args.host)
    except ValueError as exc:
        raise ValueError(f"refused bind host: {exc}") from exc
    try:
        token = load_or_create_admin_token(state_dir, args.key)
    except (ValueError, OSError) as exc:
        raise ValueError(f"administrator token unavailable: {exc}") from exc
    if not token:
        raise ValueError("no administrator token available; refusing to start")
    board_api.TOKEN = token
    board_api.SECURITY_LOG = state_dir / "security.log"
    try:
        from deploy_queue import api as deploy_api
        deploy_api.TOKEN = token
    except Exception:
        pass

    board = None
    srv = None
    managed_mgr = None
    try:
        board = Board(state_dir=state_dir, repo_root=workspace)
        try:
            from deploy_queue import managed as managed_mod
            managed_mgr = managed_mod.ManagedDeployManager(state_dir=state_dir / "deploy", board=board)
            managed_mgr.restore_proxies()
        except ModuleNotFoundError:
            pass
        except Exception as exc:
            logging.warning("managed deploy init failed: %s", type(exc).__name__)
        pwd_path, pwd_created = pairing.prepare_standalone_console_setup(state_dir, board)
        boot_id = f"{os.getpid()}-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
        started_at = time.time()
        srv = server_class_for_host(bind_host)(
            (bind_host, args.port),
            make_handler(board, managed=managed_mgr, boot_id=boot_id, started_at=started_at),
        )
        actual_port = int(srv.server_address[1])
        shown_host = _display_host(bind_host)
        gateway_url = f"http://{shown_host}:{actual_port}"
        board.gateway_url = gateway_url
        board.hub.gateway_url = gateway_url
        pairing.write_runtime_descriptor(
            state_dir,
            gateway_url=gateway_url,
            host=bind_host,
            port=actual_port,
            workspace=workspace,
        )
        try:
            try:
                from . import session_discovery
            except ImportError:
                from agent_board import session_discovery  # direct-script source-tree execution
            session_discovery.warm_sources_cache(board.storage, repo_root=str(board.repo_root))
        except Exception as exc:
            logging.warning("session discovery warm-up failed: %s", type(exc).__name__)
        try:
            board.hub.warm_cache_async()
        except Exception as exc:
            logging.warning("hub warm-up failed: %s", type(exc).__name__)
        try:
            board.start_watcher()
        except Exception as exc:
            logging.warning("board reap watcher start failed: %s", type(exc).__name__)
        if extensions.is_enabled("kb"):
            try:
                try:
                    from . import kb_curator
                except ImportError:
                    from agent_board import kb_curator
                kb_curator.manager(board).scheduler.start()
            except Exception as exc:
                logging.warning("kb scheduler start failed: %s", type(exc).__name__)
        if extensions.is_enabled("collaboration"):
            try:
                try:
                    from . import collaboration
                except ImportError:
                    from agent_board import collaboration
                collaboration.manager(board)
            except Exception as exc:
                logging.warning("collaboration recovery init failed: %s", type(exc).__name__)
        try:
            try:
                from . import autonomy_engine
            except ImportError:
                from agent_board import autonomy_engine
            autonomy_engine.reconcile_on_boot(board)
        except Exception as exc:
            logging.warning("autonomy engine reconcile failed: %s", type(exc).__name__)
        runtime = ServerRuntime(
            server=srv,
            board=board,
            gateway_url=gateway_url,
            state_dir=state_dir,
            pwd_path=pwd_path,
            pwd_created=pwd_created,
            workspace=workspace,
            host=bind_host,
            port=actual_port,
            open_browser=args.open_browser,
            pid_file=args.pid_file,
            boot_id=boot_id,
            started_at=started_at,
        )

        def _standalone_restart(**_kwargs) -> None:
            import subprocess
            if __package__:
                from . import platform_compat
            else:
                from agent_board import platform_compat  # type: ignore

            if platform_compat.detect_service_supervisor():
                # Under systemd/launchd, graceful shutdown lets the OS supervisor respawn cleanly.
                runtime.shutdown()
                return

            pid = os.getpid()
            argv_tail = list(sys.argv[1:]) if getattr(sys, "frozen", False) else list(sys.argv)
            cmd = [sys.executable, *argv_tail]
            helper_code = (
                "import os, subprocess, sys, time\n"
                "pid = int(sys.argv[1])\n"
                "cmd = sys.argv[2:]\n"
                "deadline = time.time() + 12.0\n"
                "while time.time() < deadline:\n"
                "    try:\n"
                "        if os.name == 'nt':\n"
                "            import ctypes\n"
                "            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)\n"
                "            if h:\n"
                "                code = ctypes.c_ulong(0)\n"
                "                ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))\n"
                "                ctypes.windll.kernel32.CloseHandle(h)\n"
                "                if ok and int(code.value) == 259:\n"
                "                    time.sleep(0.2); continue\n"
                "        else:\n"
                "            os.kill(pid, 0)\n"
                "            time.sleep(0.2); continue\n"
                "    except OSError:\n"
                "        pass\n"
                "    break\n"
                "time.sleep(0.2)\n"
                "kw = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}\n"
                "if os.name == 'nt':\n"
                "    kw['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)\n"
                "else:\n"
                "    kw['start_new_session'] = True\n"
                "subprocess.Popen(cmd, **kw)\n"
            )
            kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kw["creationflags"] = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            else:
                kw["start_new_session"] = True
            subprocess.Popen([sys.executable, "-c", helper_code, str(pid), *cmd], **kw)
            runtime.shutdown()

        gateway_control.register_controller(
            mode="standalone",
            restart_fn=_standalone_restart,
            boot_id=boot_id,
            started_at=started_at,
        )
        try:
            if __package__:
                from . import mcp_federation
            else:
                from agent_board import mcp_federation  # type: ignore
            mcp_federation.start_watchdog(board)
        except Exception:
            pass
        return runtime
    except Exception:
        if srv is not None:
            try:
                srv.server_close()
            except Exception:
                pass
        if board is not None:
            try:
                board.close_db()
            except Exception:
                pass
        try:
            pairing.remove_runtime_descriptor(state_dir, workspace=workspace)
        except Exception:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    try:
        runtime = create_runtime(argv)
    except (ValueError, OSError) as exc:
        print(f"[allharness] {exc}", file=sys.stderr, flush=True)
        return 2

    print(f"[allharness] listening on {runtime.gateway_url}/_board (workspace={runtime.workspace} state={runtime.state_dir})", flush=True)
    try:
        auth_record = runtime.board.storage.get_auth_record()
    except Exception:
        auth_record = {}
    if not str((auth_record or {}).get("operatorHash") or ""):
        print(f"[allharness] first launch: open {runtime.gateway_url}/_board to create the local access password", flush=True)
    import signal

    def _on_signal(_signum, _frame):
        threading.Thread(target=runtime.shutdown, daemon=True).start()

    for _sig_name in ("SIGTERM", "SIGINT", "SIGHUP"):
        _sig = getattr(signal, _sig_name, None)
        if _sig is not None:
            try:
                signal.signal(_sig, _on_signal)
            except (ValueError, OSError):
                pass
    try:
        if __package__:
            from . import gateway_turbo as _gw_turbo
        else:
            from agent_board import gateway_turbo as _gw_turbo  # type: ignore
        _gw_turbo.start_background_prewarm(runtime.board, board_page)
    except Exception:
        pass
    try:
        runtime.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
