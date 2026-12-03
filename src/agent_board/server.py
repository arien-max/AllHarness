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
import signal
import socket
import stat
import sys
import threading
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
    from agent_board import page as board_page  # noqa: E402
    from agent_board import pairing  # noqa: E402
    from agent_board import security  # noqa: E402
    from agent_board.store import Board  # noqa: E402
    try:
        from agent_board import mcp_http as board_mcp  # noqa: E402
    except Exception:
        board_mcp = None


MAX_BODY_BYTES = 8 * 1024 * 1024


def _read_request_body(handler: BaseHTTPRequestHandler) -> tuple[bytes | None, int, str]:
    """Read HTTP request body safely with bounds checking (400 / 413)."""
    raw_len = handler.headers.get("Content-Length")
    if not raw_len:
        return b"", 200, ""
    try:
        length = int(str(raw_len).strip())
    except ValueError:
        return None, 400, "invalid Content-Length"
    if length < 0:
        return None, 400, "negative Content-Length"
    if length > MAX_BODY_BYTES:
        return None, 413, f"request body too large (max {MAX_BODY_BYTES} bytes)"
    return (handler.rfile.read(length) if length else b""), 200, ""


def _maybe_gzip(payload: bytes, headers: dict, accept: str = "") -> tuple[bytes, dict]:
    ctype = headers.get("Content-Type") or ""
    if (
        payload
        and len(payload) > 4096
        and "gzip" in (accept or "").lower()
        and (ctype.startswith("application/json") or ctype.startswith("text/"))
    ):
        body = gzip.compress(payload, 6)
        out = dict(headers)
        out["Content-Encoding"] = "gzip"
        out["Content-Length"] = str(len(body))
        out.setdefault("Vary", "Accept-Encoding")
        return body, out
    return payload, headers


def make_handler(board: Board, managed=None):
    class StandaloneBoardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 65

        def log_message(self, *_):
            pass

        def _send(self, status: int, headers: dict, payload: bytes) -> None:
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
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
                    mgr.stream_sse(self.wfile, key)
                    return
                body, body_status, body_err = _read_request_body(self)
                if body is None:
                    self.close_connection = True
                    self._send_json(body_status, {"ok": False, "error": body_err})
                    return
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
                    payload, hdrs = _maybe_gzip(payload, hdrs, self.headers.get("Accept-Encoding") or "")
                self._send(status, hdrs, payload)
                return

            if self.command == "GET" and route == "/_board/api/events":
                query = parse_qs(parsed.query)
                direct = security.direct_local_authority(self.client_address[0], self.headers)
                if not board_api.can_read(self.headers, query, is_local=direct):
                    err = json.dumps({"ok": False, "error": "unauthorized"}, ensure_ascii=False).encode()
                    self._send(403, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
                    return
                since_raw = (self.headers.get("Last-Event-ID") or (query.get("sinceRev") or [""])[0] or "").strip()
                try:
                    since_rev = max(0, int(since_raw)) if since_raw else 0
                except (TypeError, ValueError):
                    since_rev = 0
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                board_api.stream_sse(self.wfile, board, since_rev=since_rev)
                return

            if self.command == "POST" and route in ("/_board/api/chat/compress/stream", "/_board/api/context/compress/stream"):
                query = parse_qs(parsed.query)
                is_local = security.direct_local_authority(self.client_address[0], self.headers)
                auth = board_api.auth_context(self.headers, is_local, True, query, board=board)
                if not is_local or auth.get("role") != "operator":
                    err = json.dumps({"ok": False, "error": "上下文压缩需要本机 operator 权限"}, ensure_ascii=False).encode()
                    self._send(403, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
                    return
                body, body_status, body_err = _read_request_body(self)
                if body is None:
                    self.close_connection = True
                    self._send_json(body_status, {"ok": False, "error": body_err})
                    return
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

            if self.command in ("GET", "HEAD") and route in ("/_board", "/_board/index.html"):
                direct = security.direct_local_authority(self.client_address[0], self.headers)
                ticket, _role = board_api.browser_ticket(self.headers, direct)
                if not ticket:
                    payload = board_page.render_locked()
                    hdrs = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                            "Pragma": "no-cache", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}
                    if board_api.cookie_session_value(self.headers):
                        hdrs["Set-Cookie"] = board_api.clear_session_cookie()
                else:
                    payload = board_page.render(ticket)
                    hdrs = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                            "Pragma": "no-cache", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                            "Set-Cookie": board_api.session_cookie(ticket)}
                payload, hdrs = _maybe_gzip(payload, hdrs, self.headers.get("Accept-Encoding") or "")
                hdrs.setdefault("Content-Length", str(len(payload)))
                self._send(200, hdrs, payload)
                return

            body, body_status, body_err = _read_request_body(self)
            if body is None:
                self.close_connection = True
                self._send_json(body_status, {"ok": False, "error": body_err})
                return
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
            if self.command != "HEAD":
                payload, hdrs = _maybe_gzip(payload, hdrs, self.headers.get("Accept-Encoding") or "")
            self._send(status, hdrs, payload)

        def do_GET(self): self._handle()
        def do_POST(self): self._handle()
        def do_PUT(self): self._handle()
        def do_PATCH(self): self._handle()
        def do_DELETE(self): self._handle()
        def do_HEAD(self): self._handle()
        def do_OPTIONS(self): self._handle()

    return StandaloneBoardHandler


class StandaloneServer(ThreadingHTTPServer):
    request_queue_size = 128
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False


def _acquire_state_dir_lock(state_dir: Path):
    """Acquire a non-blocking process-lifetime exclusive lock on `state_dir/instance.lock`."""
    prepare_private_state_dir(state_dir)
    lock_path = state_dir / "instance.lock"
    if lock_path.is_symlink():
        raise ValueError("instance.lock must not be a symlink")
    fh = open(lock_path, "a+b")
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            if lock_path.stat().st_size == 0:
                fh.write(b"0")
                fh.flush()
                fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n".encode("ascii"))
        fh.flush()
        return fh
    except OSError:
        fh.close()
        raise


def _release_state_dir_lock(fh) -> None:
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        fh.close()
    except OSError:
        pass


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
        "abc123", "admin", "password", "changeme", "change-me", "flowops", "allharness",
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
        instance_lock=None,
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
        self._instance_lock = instance_lock
        self._state_lock = threading.RLock()
        self._closed = False
        self._serve_running = False
        self._serve_thread_ident: int | None = None
        self._browser_opened = False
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
            self.server.server_close,
            lambda: pairing.remove_runtime_descriptor(self.state_dir, workspace=self.workspace),
            lambda: __import__("tools.agent_board.kb_curator", fromlist=["stop_scheduler"]).stop_scheduler(self.board) if "tools.agent_board" in sys.modules else __import__("agent_board.kb_curator", fromlist=["stop_scheduler"]).stop_scheduler(self.board),
            self.board.close_db,
            self._remove_pid_file,
            lambda: _release_state_dir_lock(self._instance_lock),
        ):
            try:
                cleanup()
            except Exception as exc:
                logging.warning("runtime cleanup failed: %s", type(exc).__name__)
        self._instance_lock = None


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
    parser.add_argument("--open-browser", action="store_true", help="Open the Cockpit in the default browser once listening")
    parser.add_argument("--pid-file", default="", help="Write the process id to this file and remove it on clean shutdown")
    return parser


def create_runtime(argv: list[str] | None = None) -> ServerRuntime:
    """Create a bound, ready-to-serve standalone runtime without entering the serve loop."""
    parser = _standalone_parser()
    args = parser.parse_args(argv)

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
    state_lock = _acquire_state_dir_lock(state_dir)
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
        except Exception as exc:
            logging.warning("managed deploy init failed: %s", type(exc).__name__)
        pwd_path, pwd_created = pairing.prepare_standalone_console_setup(state_dir, board)
        srv = server_class_for_host(bind_host)((bind_host, args.port), make_handler(board, managed=managed_mgr))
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
            try:
                from . import kb_curator
            except ImportError:
                from agent_board import kb_curator
            kb_curator.manager(board).scheduler.start()
        except Exception as exc:
            logging.warning("kb scheduler start failed: %s", type(exc).__name__)
        return ServerRuntime(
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
            instance_lock=state_lock,
        )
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
        _release_state_dir_lock(state_lock)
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

    def _graceful_signal(_signum, _frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            try:
                signal.signal(sig, _graceful_signal)
            except (ValueError, OSError):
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
