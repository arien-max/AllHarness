#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone open-source HTTP/SSE server for AgentMux Cockpit (stdlib only).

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import api as board_api
    from . import page as board_page
    from . import pairing
    from . import security
    from .store import Board
else:  # direct source-tree script execution
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import api as board_api  # noqa: E402
    from agent_board import page as board_page  # noqa: E402
    from agent_board import pairing  # noqa: E402
    from agent_board import security  # noqa: E402
    from agent_board.store import Board  # noqa: E402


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


def make_handler(board: Board):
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

        def _handle(self) -> None:
            parsed = urlsplit(self.path)
            route = parsed.path.rstrip("/") or "/"
            if route == "/":
                self._send(302, {"Location": "/_board", "Content-Length": "0"}, b"")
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
                    err = json.dumps({"ok": False, "error": body_err}, ensure_ascii=False).encode()
                    self._send(body_status, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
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
                err = json.dumps({"ok": False, "error": body_err}, ensure_ascii=False).encode()
                self._send(body_status, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
                return
            is_local = security.direct_local_authority(self.client_address[0], self.headers)
            try:
                status, hdrs, payload = board_api.dispatch(self.command, self.path, self.headers, body, is_local, board)
            except Exception:
                logging.exception("unhandled exception in board_api.dispatch for %s %s", self.command, route)
                err = json.dumps({"ok": False, "error": "internal_server_error"}, ensure_ascii=False).encode()
                self._send(500, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))}, err)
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


def validate_admin_token(value: str, source: str = "token") -> str:
    """Validate an operator token without ever logging its value."""
    text = str(value or "")
    try:
        text.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{source} must be ASCII") from exc
    if not text or any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        raise ValueError(f"{source} must be non-empty printable ASCII without whitespace/control characters")
    return text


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
    for env_name in ("ALLHARNESS_KEY", "MESHBATON_KEY", "SCOPEBATON_KEY", "FLOWOPS_MAINT_KEY"):
        env_key = os.environ.get(env_name) or ""
        if env_key:
            return validate_admin_token(env_key, env_name)

    token_path = state_dir / "admin-token"
    if token_path.exists() or token_path.is_symlink():
        token = _read_existing_admin_token(token_path)
        if os.name == "posix":
            try:
                os.chmod(token_path, 0o600)
            except OSError:
                pass
        return token

    token = secrets.token_urlsafe(36)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(token_path, flags, 0o600)
    except FileExistsError:
        return _read_existing_admin_token(token_path)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(token + "\n")
    if os.name == "posix":
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
    return token


def _display_host(host: str) -> str:
    return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AllHarness Standalone Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--workspace", default=str(Path.cwd()), help="Workspace/repository coordinated by this instance")
    parser.add_argument("--state-dir", default="", help="Private state directory (default: ~/.scopebaton/state/<workspace-hash>)")
    parser.add_argument("--key", default="", help="Override ALLHARNESS_KEY / MESHBATON_KEY / SCOPEBATON_KEY")
    args = parser.parse_args(argv)

    try:
        workspace = Path(args.workspace).expanduser().resolve()
    except OSError as exc:
        parser.error(f"invalid --workspace: {exc}")
    if not workspace.is_dir():
        parser.error(f"invalid --workspace: not an existing directory: {workspace}")
    if args.state_dir:
        try:
            state_dir = Path(args.state_dir).expanduser().resolve()
        except OSError as exc:
            parser.error(f"invalid --state-dir: {exc}")
    else:
        state_dir = pairing.default_state_dir(workspace)

    try:
        bind_host = loopback_bind_host(args.host)
    except ValueError as exc:
        print(f"[meshbaton] refused bind host: {exc}", file=sys.stderr, flush=True)
        return 2
    try:
        token = load_or_create_admin_token(state_dir, args.key)
    except (ValueError, OSError) as exc:
        print(f"[meshbaton] administrator token unavailable: {exc}", file=sys.stderr, flush=True)
        return 2
    if not token:
        print("[meshbaton] no administrator token available; refusing to start", file=sys.stderr, flush=True)
        return 2
    try:
        state_lock = _acquire_state_dir_lock(state_dir)
    except (OSError, ValueError) as exc:
        print(f"[meshbaton] state directory is already locked by another running instance ({state_dir}): {exc}", file=sys.stderr, flush=True)
        return 2
    board_api.TOKEN = token
    board_api.SECURITY_LOG = state_dir / "security.log"

    board = Board(state_dir=state_dir, repo_root=workspace)
    pwd_path, pwd_created = pairing.bootstrap_standalone_console_password(state_dir, board)
    try:
        srv = server_class_for_host(bind_host)((bind_host, args.port), make_handler(board))
    except OSError as exc:
        print(f"[meshbaton] cannot bind {bind_host}:{args.port}: {exc} (port already in use? try --port 0)", file=sys.stderr, flush=True)
        board.close_db()
        _release_state_dir_lock(state_lock)
        return 2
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
    print(f"[all-harness] listening on {gateway_url}/_board (workspace={workspace} state={state_dir})", flush=True)
    if pwd_created and pwd_path is not None:
        print(f"[all-harness] browser unlock password initialized at {pwd_path} (CLI/MCP use {state_dir / 'admin-token'})", flush=True)

    def _graceful_signal(_signum, _frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            try:
                signal.signal(sig, _graceful_signal)
            except (ValueError, OSError):
                pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for cleanup in (
            lambda: pairing.remove_runtime_descriptor(state_dir, workspace=workspace),
            srv.server_close,
            board.close_db,
            lambda: _release_state_dir_lock(state_lock),
        ):
            try:
                cleanup()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
